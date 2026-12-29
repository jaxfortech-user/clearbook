import asyncio
import importlib
import os
import unittest
import uuid
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import HTTPException, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from app.core.database import Base
from app.models.client import Client
from app.models.document import Document
from app.models.voucher import Voucher
from app.models.vendor_default import VendorDefault
from app.models.audit_log import AuditLog
from app.models.accounting_work import DocumentRelationship
from app.models.bank_reconciliation import BankTransaction, BankReconciliation
from app.services import continuous_validation as worker
from app.services.continuous_checks import assess,journal

URL=os.getenv("CLEARBOOK_TEST_POSTGRES_URL")


def invoice(i="one",**kwargs):
    data=dict(document_type="purchase_invoice",document_number="R1",document_date="2026-01-01",
              buyer_trn="100000000000001",vendor_name="Example",currency="AED",total_amount="105",
              subtotal="100",vat_amount="5",line_items=[dict(description="Example",quantity=2,
                  unit="pcs",unit_price=50,amount=100,vat_rate=5)])
    data.update(kwargs)
    return Document(id=i,tenant_id="t",client_id="c",file_name=i+".pdf",status="extracted",
                    document_type=data["document_type"],extracted_data=data)


def company():
    return Client(id="c",tenant_id="t",name="Example company",trn="100000000000001",tally_company="Example")


def codes(report):
    return {e["code"] for e in report["findings"]}


class Rules(unittest.TestCase):
    def test_malformed_rows_and_master_mismatch(self):
        from app.models.party import Party
        party=Party(tenant_id="t",client_id="c",name="Example",trn="100000000000003")
        docs=[invoice(line_items=1),invoice("other",vendor_trn="100000000000005")]
        result=assess(company(),docs,[],[],[],[],[],parties=[party])
        self.assertEqual(result["checks"]["extracted"],1)
        self.assertTrue({"party_trn","invalid_source"}<=codes(result))

    def test_payment_split_cannot_be_used_twice(self):
        from app.services.review_controls import _relationship_fingerprint as fp
        a,b=invoice(),invoice("b",document_number="R2")
        p=invoice("p",document_type="payment_voucher",document_number="P",settlement_allocations=[
            dict(reference="R1",amount=105)])
        links=[DocumentRelationship(tenant_id="t",client_id="c",kind="settlement_invoice",state="confirmed",
               source_document_id="p",related_document_id=d.id,source_fingerprint=fp(p),
               related_fingerprint=fp(d),source_locator="settlement_allocations.0") for d in [a,b]]
        self.assertIn("duplicate_allocation",codes(assess(company(),[a,b,p],[],links,[],[],[])))

    def test_isolation_and_arithmetic(self):
        d=invoice(total_amount=20,buyer_trn="other",vat_amount=7)
        r=assess(company(),[d,invoice("other")],[],[],[],[],[])
        self.assertTrue({"duplicate_reference","header_total_mismatch","line_vat","company_trn"}<=codes(r))
        d.tenant_id="wrong"
        with self.assertRaises(ValueError):
            assess(company(),[d],[],[],[],[],[])

    def test_posting_and_bank(self):
        entries=[dict(ledger_name="Bank",is_debit=False,amount=105),dict(ledger_name="Goods",is_debit=True,amount=105)]
        for bad in [[],entries[:1],entries+[entries[0]],[dict(entries[0],amount="NaN"),entries[1]],
                    [dict(entries[0],is_debit="false"),entries[1]]]:
            with self.assertRaises(ValueError):
                journal(bad)
        v=Voucher(id="v",tenant_id="t",client_id="c",approved_entries=entries,amount=105,
                  status="synced_to_tally",tally_company="Example",tally_verified_at=datetime.utcnow())
        b=BankReconciliation(id="b",tenant_id="t",client_id="c",bank_account="Bank",
                             opening_balance=200,statement_balance=95)
        t=BankTransaction(tenant_id="t",reconciliation_id="b",is_matched=True,
            suggested_voucher_id="v",credit=0,debit=Decimal(105),amount=-105,reference="t1",transaction_date=date.today())
        def report():
            return assess(company(),[],[v],[],[],[b],[t])
        self.assertIn("unverified_posting",codes(report()))
        self.assertNotIn("bank_matches",report()["checks"])
        v.tally_verification={"verified":True,"checks":["unknown"]}
        self.assertIn("unverified_posting",codes(report()))
        v.tally_verification={"verified":True}
        self.assertEqual(report()["checks"]["bank_matches"],1)
        duplicate=assess(company(),[],[v],[],[],[b],[t,t])
        self.assertIn("reused_bank_leg",codes(duplicate))
        self.assertNotIn("bank_matches",duplicate["checks"])
        t.debit=106
        t.amount=-106
        self.assertTrue({"bank_voucher_mismatch","statement_difference"}<=codes(report()))

    def test_confirmed_links_and_stale_evidence(self):
        from app.services.review_controls import _relationship_fingerprint as fp
        d=invoice()
        notes=[invoice(i,document_type="receipt_note",document_number=i,related_invoice_number="R1") for i in ("a","b")]
        links=[DocumentRelationship(tenant_id="t",client_id="c",kind="receipt_note_invoice",state="confirmed",
              source_document_id=n.id,related_document_id=d.id,source_fingerprint=fp(n),
              related_fingerprint=fp(d),source_locator="") for n in notes]
        def report():
            return assess(company(),[d,*notes],[],links,[],[],[])
        self.assertIn("capacity_exceeded",codes(report()))
        notes[1].extracted_data["vendor_name"]="changed"
        self.assertIn("changed_source",codes(report()))
        self.assertNotIn("capacity_exceeded",codes(report()))


@unittest.skipUnless(URL,"Requires disposable PostgreSQL")
class Pipeline(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.schema="auto_"+uuid.uuid4().hex
        self.engine=create_async_engine(URL,connect_args={"server_settings":{"search_path":self.schema}})
        self.factory=async_sessionmaker(self.engine,expire_on_commit=False)
        async with self.engine.begin() as conn:
            await conn.execute(text("CREATE SCHEMA "+self.schema))
            await conn.run_sync(Base.metadata.create_all)
        async with self.factory.begin() as db:
            db.add(company())
            db.add(invoice(total_amount=23))
        def install(conn):
            module=importlib.import_module("migrations.versions.043_continuous_validation")
            with patch.object(module,"op",Operations(MigrationContext.configure(conn))):
                module.upgrade()
            module=importlib.import_module("migrations.versions.045_decision_history")
            with patch.object(module,"op",Operations(MigrationContext.configure(conn))):
                module.upgrade()
        async with self.engine.begin() as conn:
            await conn.run_sync(install)

    async def asyncTearDown(self):
        async with self.engine.begin() as conn:
            await conn.execute(text("DROP SCHEMA "+self.schema+" CASCADE"))
        await self.engine.dispose()

    async def read(self,tid="t"):
        async with self.factory() as db:
            return await worker.dashboard("c",Response(),0,db,SimpleNamespace(tenant_id=tid,role="ca_staff"))

    async def test_statement_job_and_approved_batch_are_company_bound(self):
        from test_dependency_closure import setup,bank_data
        from app.models.user import User
        from app.models.accounting_work import AccountingJob
        from app.models.tally_setup_job import TallySetupJob
        from app.services.decision_jobs import execute
        from sqlalchemy import select
        async with self.factory.begin() as db:
            c=await db.get(Client,"c")
            setup(c)
            db.add(User(id="staff",tenant_id="t",role="ca_staff",email="employee@example.invalid",hashed_password="unused"))
            db.add(AccountingJob(tenant_id="t",client_id="c",actor_id="staff",target_id="one",
                request_key="prior",action="extract",state="done"))
            doc=await db.get(Document,"one")
            doc.document_type="bank_statement"
            doc.content_hash="d"*64
            doc.extracted_data=bank_data()
            for key,guid in (("child","guid"),("wrong","old"),("batch","guid")):
                db.add(TallySetupJob(id=key,client_id="c",tenant_id="t",company_guid=guid,request_key=key,
                    state="verified" if key!="batch" else "pending",
                    payload={} if key!="batch" else dict(kind="automatic_setup",company="Example",children=["child","wrong"])))
        await worker.process_one(self.factory)
        report=await self.read()
        self.assertEqual(report["connection"]["batch"]["verified"],1)
        self.assertTrue(report["setup_plan"]["statements"]["one"]["queued"])
        with patch("app.api.v1.company_setup.live_bank_accounts",return_value=["Trading Bank"]):
            async with self.factory() as db:
                job=await db.scalar(select(AccountingJob).filter_by(action="statement_draft"))
                user=await db.get(User,"staff")
                result=await execute(db,job,user)
                self.assertEqual(result["transactions"],2)
                await worker.process_one(self.factory)
                self.assertEqual((await execute(db,job,user))["state"],"done")
                self.assertEqual(await db.scalar(text("select count(*) from bank_transactions where not is_matched")),2)

    async def test_bank_draft_scoped_verified_and_single_use(self):
        from test_setup_closure import statement
        from app.services.master_catalog import build_setup,attach_chart
        from xml.etree.ElementTree import fromstring
        async with self.factory.begin() as db:
            client=await db.get(Client,"c")
            cat=dict(company="Example",company_guid="guid",synced_at=datetime.utcnow().isoformat(),
                     stock_items=[],stock_groups=["Primary"],units=[],unit_precision={},godowns=[])
            attach_chart(cat,{"trade account 7":fromstring('<LEDGER NAME="Trade account 7"><PARENT>Bank Accounts</PARENT></LEDGER>')})
            client.tally_setup=build_setup(client,cat)
            doc=await db.get(Document,"one")
            doc.document_type="bank_statement"
            doc.content_hash="b"*64
            doc.extracted_data=statement()
        await worker.process_one(self.factory)
        view=await self.read()
        token=view["setup_plan"]["statements"]["one"]["token"]
        user=SimpleNamespace(id="user",tenant_id="t",role="ca_staff",is_active=True)
        async def save(token):
            async with self.factory() as db:
                return await worker.create_statement_draft("c","one",token,db,user)
        with patch("app.api.v1.company_setup.live_bank_accounts",return_value=["Trade account 7"]):
            with self.assertRaises(HTTPException):
                await save("obsolete")
            user.tenant_id="other"
            with self.assertRaises(HTTPException):
                await save(token)
            user.tenant_id="t"
            attempts=await asyncio.gather(save(token),save(token),return_exceptions=True)
            self.assertEqual(sum(isinstance(r,dict) for r in attempts),1,attempts)
            self.assertEqual(sum(isinstance(r,HTTPException) and r.status_code==409 for r in attempts),1,attempts)
        async with self.factory() as db:
            self.assertEqual(await db.scalar(text("SELECT count(*) FROM bank_transactions WHERE NOT is_matched")),2)
        await worker.process_one(self.factory)
        self.assertFalse((await self.read())["setup_plan"]["statements"])

    async def test_reconnect_requeues_once_for_authorized_open_company(self):
        from app.models.user import User
        from app.models.accounting_work import AccountingJob
        from app.services.decision_jobs import execute,reconnected
        from app.services import accounting_jobs
        from app.services.master_catalog import build_setup,attach_chart
        from app.core.tally_tunnel import tunnel_manager
        from sqlalchemy import select
        from xml.etree.ElementTree import fromstring
        async with self.factory.begin() as db:
            client=await db.get(Client,"c")
            client.connector_id="pc"
            cat=dict(company="Example",company_guid="guid",synced_at=datetime.utcnow().isoformat(),
                     stock_items=[],stock_groups=["Primary"],units=[],unit_precision={},godowns=[])
            attach_chart(cat,{"cash":fromstring('<LEDGER NAME="Cash"><PARENT>Cash-in-Hand</PARENT></LEDGER>')})
            client.tally_setup=build_setup(client,cat)
            db.add(User(id="staff",tenant_id="t",role="ca_staff",email="staff@example.invalid",hashed_password="unused"))
            db.add(AccountingJob(tenant_id="t",client_id="c",actor_id="staff",target_id="one",
                request_key="past",action="prepare",state="done"))
        await worker.process_one(self.factory)
        self.assertTrue((await self.read())["master_health"]["complete"])
        async with self.factory() as db:
            self.assertEqual(await db.scalar(text("SELECT count(*) FROM accounting_jobs WHERE action='master_discovery'")),1)
        with patch.object(tunnel_manager,"company_open",return_value=False):
            await reconnected(self.factory,"t","pc")
        with patch.object(tunnel_manager,"company_open",return_value=True):
            await reconnected(self.factory,"another","pc")
            self.assertFalse(await worker.process_one(self.factory))
            await reconnected(self.factory,"t","pc")
            await reconnected(self.factory,"t","pc")
            await worker.process_one(self.factory)
            await reconnected(self.factory,"t","pc")
        async with self.factory.begin() as db:
            job=(await db.scalars(select(AccountingJob).filter_by(action="catalog_read"))).one()
            result=await execute(db,job,await db.get(User,"staff"))
            self.assertEqual(result["wait_reason"],"connection")
            job.state="running"
            job.lease_token="lease"
            job.attempts=1
        with patch.object(accounting_jobs,"AsyncSessionLocal",self.factory):
            await accounting_jobs.finish(job,"retry",result,120)
        with patch.object(tunnel_manager,"company_open",return_value=True):
            await reconnected(self.factory,"t","pc")
        async with self.factory.begin() as db:
            current=await db.get(AccountingJob,job.id)
            self.assertEqual(current.attempts,0)
            self.assertLessEqual(current.available_at,datetime.utcnow())
        await worker.due_checks(self.factory)
        report=await self.read()
        self.assertEqual(report["connection"]["refresh"]["wait"],"connection")
        self.assertFalse(report["master_health"]["complete"])

    async def test_decision_history_retry_and_company_isolation(self):
        from app.models.user import User
        from app.models.accounting_work import AccountingJob
        from app.services.decision_jobs import execute
        from sqlalchemy import select
        async with self.factory.begin() as db:
            db.add(User(id="staff",tenant_id="t",role="ca_staff",email="staff@example.invalid",hashed_password="unused"))
            db.add(AccountingJob(tenant_id="t",client_id="c",actor_id="staff",target_id="one",
                request_key="first",action="prepare",state="needs_attention"))
            doc=await db.get(Document,"one")
            doc.extracted_data=invoice().extracted_data
        await worker.process_one(self.factory)
        report=await self.read()
        self.assertEqual(report["state"],"checked")
        self.assertNotIn("decision_graph",report)
        async with self.factory.begin() as db:
            job=await db.scalar(select(AccountingJob).filter_by(action="decision_prepare"))
            self.assertIsNotNone(job)
            self.assertEqual(await db.scalar(text("select count(*) from accounting_decision_history")),1)
            with self.assertRaises(HTTPException):
                await execute(db,job,SimpleNamespace(role="ca_staff",tenant_id="other",is_active=True))
            await db.execute(text("insert into validation_changes(tenant_id,client_id) values ('t','c')"))
            wait=await execute(db,job,await db.get(User,"staff"))
            self.assertEqual(wait["wait_reason"],"validation")
        await worker.process_one(self.factory)
        async with self.factory.begin() as db:
            self.assertEqual(await db.scalar(text("select count(*) from accounting_decision_history")),1)
            self.assertEqual(await db.scalar(text("select count(*) from accounting_jobs where action='decision_prepare'")),1)
            doc=await db.get(Document,"one")
            doc.extracted_data=dict(doc.extracted_data,document_number="R2")
        await worker.process_one(self.factory)
        async with self.factory.begin() as db:
            self.assertEqual(await db.scalar(text("select count(*) from accounting_decision_history")),2)
            staff=await db.get(User,"staff")
            self.assertIn("superseded",(await execute(db,job,staff))["message"])
            self.assertFalse(await db.scalar(select(Voucher.id)))

    async def test_decision_draft_from_transfer_only_once(self):
        from app.models.user import User
        from app.models.accounting_work import AccountingJob
        from app.services.decision_jobs import execute
        from sqlalchemy import select
        async with self.factory.begin() as db:
            db.add(User(id="staff",tenant_id="t",role="ca_staff",email="staff@example.invalid",hashed_password="unused"))
            db.add(AccountingJob(tenant_id="t",client_id="c",actor_id="staff",target_id="one",
                request_key="first",action="prepare",state="needs_attention"))
            doc=await db.get(Document,"one")
            doc.document_type="contra_voucher"
            doc.confidence_score=0.99
            doc.extracted_data=dict(document_type="contra_voucher",document_number="MOV-384",
                document_date="2026-05-01",total_amount=180,currency="AED",source_text_method="pdf_text",
                source_text="CASH WITHDRAWAL CONTRA VOUCHER\nReference: MOV-384\nFrom: Local Bank\nTo: Petty Cash\nAmount: AED 180.00")
        for i in range(5):
            if not await worker.process_one(self.factory):
                break
            async with self.factory() as db:
                job=await db.scalar(select(AccountingJob).filter_by(action="decision_prepare",state="queued")
                                    .order_by(AccountingJob.created_at.desc()).limit(1))
                if job:
                    key=job.id
                    result=await execute(db,job,await db.get(User,"staff"))
                    (await db.get(AccountingJob,key)).state=result["state"]
                    await db.commit()
        async with self.factory() as db:
            vouchers=(await db.scalars(select(Voucher))).all()
            self.assertEqual(len(vouchers),1)
            self.assertEqual((vouchers[0].status,vouchers[0].voucher_type),("draft","Contra"))
            self.assertEqual({e["ledger_name"] for e in vouchers[0].ledger_entries},{"Local Bank","Petty Cash"})
            self.assertIsNone(vouchers[0].tally_verified_at)
        self.assertFalse(await worker.process_one(self.factory))

    async def test_backfill_correct_archive_and_isolate(self):
        self.assertEqual((await self.read())["state"],"pending")
        await worker.process_one(self.factory)
        self.assertIn("header_total_mismatch",codes(await self.read()))
        with self.assertRaises(HTTPException):
            await self.read("other")
        async with self.factory.begin() as db:
            doc=await db.get(Document,"one")
            doc.extracted_data=invoice().extracted_data
        self.assertEqual((await self.read())["state"],"pending")
        await asyncio.gather(worker.process_one(self.factory),worker.process_one(self.factory))
        self.assertNotIn("header_total_mismatch",codes(await self.read()))
        async with self.factory.begin() as db:
            (await db.get(Document,"one")).status="archived"
        await worker.process_one(self.factory)
        self.assertEqual((await self.read())["documents"],0)
        async with self.factory.begin() as db:
            db.add(Client(id="new",tenant_id="t",name="New"))
        self.assertTrue(await worker.process_one(self.factory))

    async def test_linked_stock_voucher_is_checked_with_its_saved_notes(self):
        from test_dependency_closure import setup
        async with self.factory.begin() as db:
            c=await db.get(Client,"c")
            setup(c)
            catalog={**c.tally_setup["catalog"],"stock_items":[dict(name="Reel",unit="Pcs",batchwise=True)],
                     "units":["Pcs"],"unit_precision":{"Pcs":0},"stock_groups":["Primary"],"godowns":["Main","Other"]}
            c.tally_setup={**c.tally_setup,"catalog":catalog}
            db.add(Voucher(id="v",tenant_id="t",client_id="c",document_id="one",voucher_type="Purchase",status="draft",
                voucher_date=date(2026,1,1),party_name="Example",amount=100,currency="AED",created_by="x",
                stock_items=[dict(name="Reel",quantity=2,unit_price=50,per="Pcs",amount=100)],
                receipt_notes=[dict(receipt_note_no="N",allocations=[dict(stock_line_index=0,quantity="2",godown="Main")])],
                ledger_entries=[dict(ledger_name="Purchase Account",amount=100,is_debit=True),
                                dict(ledger_name="Example",amount=100,is_debit=False)]))
        await worker.process_one(self.factory)
        report=await self.read()
        self.assertEqual(report["state"],"checked")
        self.assertEqual(report["checks"].get("stock_matches"),1)

    async def test_failure_and_recovery(self):
        with patch.object(worker,"assess",side_effect=ValueError("internal")):
            await worker.process_one(self.factory)
        self.assertEqual((await self.read())["state"],"retrying")
        async with self.factory.begin() as db:
            await db.execute(text("UPDATE company_validation SET retry_at=NULL"))
        await worker.process_one(self.factory)
        self.assertEqual((await self.read())["state"],"checked")

    async def test_suggestions_persist_once_and_preserve_reviewer(self):
        from sqlalchemy import select
        async with self.factory.begin() as db:
            payment=invoice("pay",document_type="payment_voucher",document_number="P1",
                            total_amount=23,settles_invoice_number="R1")
            db.add(payment)
        self.assertTrue(await worker.process_one(self.factory))
        self.assertEqual((await self.read())["state"],"checked")
        self.assertFalse(await worker.process_one(self.factory))
        async with self.factory.begin() as db:
            row=(await db.scalars(select(DocumentRelationship))).one()
            self.assertEqual(row.state,"suggested")
            row.state="rejected"
            row.reviewed_by="human"
            row.reviewed_at=datetime.utcnow()
        await worker.process_one(self.factory)
        async with self.factory.begin() as db:
            self.assertEqual((await db.scalars(select(DocumentRelationship))).one().state,"rejected")
            doc=await db.get(Document,"pay")
            doc.extracted_data={**doc.extracted_data,"total_amount":24}
        await worker.process_one(self.factory)
        async with self.factory() as db:
            row=(await db.scalars(select(DocumentRelationship))).one()
            self.assertEqual((row.state,row.reviewed_by),("stale","human"))
        self.assertFalse(await worker.process_one(self.factory))

    async def test_concurrent_edit_during_scan_never_publishes_a_stale_pass(self):
        original=worker.collect
        async def edit(db,client):
            rows=await original(db,client)
            async with self.factory.begin() as writer:
                (await writer.get(Document,"one")).extracted_data=invoice().extracted_data
            return rows
        with patch.object(worker,"collect",edit):
            await worker.process_one(self.factory)
        self.assertEqual((await self.read())["state"],"pending")
        await worker.process_one(self.factory)
        self.assertNotIn("header_total_mismatch",codes(await self.read()))

    async def test_rolled_back_edits_never_queue_work(self):
        await worker.process_one(self.factory)
        async with self.factory() as db:
            (await db.get(Document,"one")).status="archived"
            await db.flush()
            await db.rollback()
        self.assertFalse(await worker.process_one(self.factory))
        self.assertEqual((await self.read())["documents"],1)

    async def test_policy_upgrade_requeues_existing_snapshot_exactly_once(self):
        await worker.process_one(self.factory)
        async with self.factory.begin() as db:
            await db.execute(text("UPDATE company_validation SET result=result #- '{policy_discovery,discovery_version}'"))
        await worker.queue_legacy_reports(self.factory)
        await worker.queue_legacy_reports(self.factory)
        async with self.factory() as db:
            self.assertEqual(await db.scalar(text("SELECT count(*) FROM validation_changes")),1)
        self.assertTrue(await worker.process_one(self.factory))
        async with self.factory() as db:
            version = await db.scalar(text("SELECT result->'policy_discovery'->>'discovery_version' FROM company_validation"))
            self.assertEqual(version,"16")
        await worker.queue_legacy_reports(self.factory)
        self.assertFalse(await worker.process_one(self.factory))

    async def test_upgrade_recovers_reports_consumed_by_previous_worker(self):
        await worker.process_one(self.factory)
        async with self.factory.begin() as db:
            await db.execute(text("UPDATE company_validation SET result=result-'resolution_version'"))
        self.assertEqual((await self.read())["state"],"pending")
        await worker.queue_legacy_reports(self.factory)
        await worker.queue_legacy_reports(self.factory)
        async with self.factory() as db:
            self.assertEqual(await db.scalar(text("SELECT count(*) FROM validation_changes")),1)
        await worker.process_one(self.factory)
        await worker.queue_legacy_reports(self.factory)
        self.assertFalse(await worker.process_one(self.factory))
        self.assertEqual((await self.read())["state"],"checked")

    async def test_release_refresh_preserves_existing_vouchers(self):
        async with self.factory.begin() as db:
            db.add(Voucher(id="retained",tenant_id="t",client_id="c",voucher_type="Journal",
                voucher_date=date.today(),amount=7,currency="EUR",approved_by="reviewer"))
        await worker.process_one(self.factory)
        def migrate(conn):
            module=importlib.import_module("migrations.versions.044_resolution_refresh")
            with patch.object(module,"op",Operations(MigrationContext.configure(conn))):
                module.upgrade()
                module.downgrade()
                module.upgrade()
        async with self.engine.begin() as conn:
            await conn.run_sync(migrate)
        self.assertEqual((await self.read())["state"],"pending")
        await worker.process_one(self.factory)
        async with self.factory() as db:
            v=await db.get(Voucher,"retained")
            self.assertEqual((v.currency,v.amount,v.approved_by),("EUR",7,"reviewer"))
        self.assertEqual((await self.read())["state"],"checked")
