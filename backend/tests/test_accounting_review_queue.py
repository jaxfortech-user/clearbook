"""Real ORM workflow tests; external AI/storage/Tally calls are isolated.

SQLite exercises persistence and transaction rollback. PostgreSQL lock syntax
is checked separately here; applied PostgreSQL concurrency is a release gate.
"""
import io
import asyncio
import unittest
from contextlib import asynccontextmanager
from datetime import date,datetime,timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from decimal import Decimal
from sqlalchemy import create_engine,select
from sqlalchemy.orm import Session
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.dialects.postgresql import JSONB,dialect
from sqlalchemy.exc import IntegrityError
from fastapi import HTTPException,BackgroundTasks,UploadFile
from app.core.database import Base
from app.models.client import Client
from app.models.document import Document
from app.models.voucher import Voucher
from app.models.user import User
from app.models.accounting_work import AccountingJob,AccountingReview
from app.services import accounting_jobs as jobs
from app.services.accounting_pipeline import proposal_fingerprint,source_fingerprint,set_review,issue_state,validate_proposal
from app.api.v1.accounting_review import (approve_reviewed_item,ReviewedItem,review_queue,
    prepare_company,recover_posting,confirm_source_review,SourceReview,public_state,withdraw_approval,rebuild_draft)
from app.api.v1.documents import upload_document,correct_document_fields

@compiles(JSONB,'sqlite')
def sqlite_jsonb(element,compiler,**kwargs): return 'JSON'

class Adapter:
    def __init__(self,session): self.session=session; self.bind=session.bind
    async def execute(self,*args,**kwargs): return self.session.execute(*args,**kwargs)
    async def commit(self): self.session.commit()
    async def rollback(self): self.session.rollback()
    async def flush(self): self.session.flush()
    async def refresh(self,obj,**kwargs): self.session.refresh(obj,**kwargs)
    def add(self,obj): self.session.add(obj)
    @asynccontextmanager
    async def begin_nested(self):
        with self.session.begin_nested(): yield

class AccountingQueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_autopilot_asks_a_company_question_once(self):
        from app.api.v1.accounting_review import autopilot
        for i in range(14):
            doc = Document(id=f"tax-{i}", tenant_id=self.client.tenant_id, client_id=self.client.id,
                file_name=f"tax-{i}.pdf", s3_key=f"tax/{i}", file_type="pdf", status="extracted",
                uploaded_by=self.user.email)
            self.db.add(doc)
            await set_review(self.db, doc, "needs_attention", [
                {"message":"Verify company tax registration before preparing this document."}])
        await self.db.commit()
        snapshot = await autopilot(self.client.id, self.db, self.user)
        task, = [t for t in snapshot["tasks"] if t["code"]=="company_policy"]
        self.assertEqual(len(task["documents"]), 14)
        self.assertEqual(task["title"], "Is this company registered for VAT?")
        self.assertEqual(task["category"], "tally_setup")

    async def test_autopilot_groups_ledger_dependencies_and_versions_questions(self):
        from app.api.v1.accounting_review import autopilot, review_message, ReviewMessage, review_history
        from app.models.audit_log import AuditLog
        for i in range(53):
            doc = Document(id=f"other-{i}", tenant_id=self.client.tenant_id, client_id=self.client.id,
                file_name="same.pdf", s3_key=f"other/{i}", file_type="pdf", status="extracted",
                uploaded_by=self.user.email)
            self.db.add(doc)
            await set_review(self.db, doc, "needs_attention", [
                {"message":"Ledger 'Operating Bank' is missing. Review its company master setup"},
                {"message":"vendor_trn: Check TRN"}])
        await self.db.commit()
        async def load():
            return await autopilot(self.client.id, self.db, self.user)
        snapshot = await load()
        self.assertEqual(snapshot["counts"]["all"], 54)
        self.assertEqual(len(snapshot["tasks"]), 54)
        task = next(t for t in snapshot["tasks"] if t["code"]=="ledger_missing")
        self.assertEqual(len(task["documents"]), 53)
        self.assertGreaterEqual(task["documents"][-1]["position"], 52)
        self.assertFalse(self.session.query(AuditLog).count())
        async def send(reply=None):
            return await review_message(self.client.id, ReviewMessage(task=task["id"],version=task["version"],
                text="Verify this account", reply_to=reply), self.db, self.user)
        self.user.role = "ca_staff"
        await send()
        # An unchanged preparation must not discard an unanswered question.
        await set_review(self.db, doc, "needs_attention", [
            {"message":"Ledger 'Operating Bank' is missing. Review its company master setup"},
            {"message":"vendor_trn: Check TRN"}])
        await self.db.commit()
        thread = next(t["thread"] for t in (await load())["tasks"] if t.get("thread"))
        with self.assertRaises(HTTPException) as forbidden:
            await send(thread["id"])
        self.assertEqual(forbidden.exception.status_code, 403)
        with self.assertRaises(HTTPException) as duplicate:
            await send()
        self.assertEqual(duplicate.exception.status_code, 409)
        self.user.role = "ca_admin"
        await send(thread["id"])
        history = await review_history(self.client.id, 0, self.db, self.user)
        self.assertEqual([e["action"] for e in history["events"]], ["review_answered","review_requested"])
        self.assertEqual((await load())["counts"]["needs_attention"], 53)
        self.assertEqual(self.v.status, "draft")
        doc.status = "archived"
        await self.db.commit()
        with self.assertRaises(HTTPException) as stale:
            await send()
        self.assertEqual(stale.exception.status_code,409)
        self.assertFalse(any(t.get("thread") for t in (await load())["tasks"]))
        self.user.tenant_id = "other"
        with self.assertRaises(HTTPException) as denied:
            await load()
        self.assertEqual(denied.exception.status_code,404)

    async def test_recovery_refresh_preserves_reviewed_sources_and_existing_vouchers(self):
        from app.services.accounting_jobs import recover_pending_source
        from app.models.audit_log import AuditLog
        self.client.trn = "123456789012345"
        self.doc.status = "needs_review"
        self.doc.extracted_data = dict(document_type="receipt", vendor_name="Other Inc", buyer_name="Company A",
            vendor_trn="987654321098765", buyer_trn="1234567890123455", source_text_method="pdf_text",
            source_text="Other Inc\nTRN: 987654321098765\nCompany A\nTRN: 123456789012345",
            trn_review=[{"field": "buyer_trn"}])
        self.session.commit()
        await recover_pending_source(self.db, self.doc, self.user)
        self.assertTrue(self.doc.extracted_data["trn_review"])
        self.review.voucher_id = None
        self.review.source_reviewed_by = "accountant"
        self.session.delete(self.v)
        self.session.commit()
        await recover_pending_source(self.db, self.doc, self.user)
        self.assertTrue(self.doc.extracted_data["trn_review"])
        self.review.source_reviewed_by = None
        self.session.commit()
        await recover_pending_source(self.db, self.doc, self.user)
        await recover_pending_source(self.db, self.doc, self.user)
        self.assertEqual(self.doc.extracted_data["buyer_trn"], self.client.trn)
        self.assertEqual(self.session.query(AuditLog).filter_by(action="source_recovered").count(), 1)
        # Numbers put right by another check must not leave the old warning behind.
        right = {**self.doc.extracted_data, "trn_review": [{"field": "vendor_trn"}, {"field": "buyer_trn"}]}
        self.doc.extracted_data = right
        self.session.commit()
        await recover_pending_source(self.db, self.doc, self.user)
        self.session.refresh(self.doc)
        self.assertEqual(self.doc.extracted_data, {**right, "trn_review": []})

    async def test_scoped_refresh_is_dry_by_default_and_idempotent(self):
        from scripts import refresh_documents as batch
        @asynccontextmanager
        async def session():
            yield self.db
        @asynccontextmanager
        async def begin():
            with self.session.begin_nested():
                yield
        self.db.begin = begin
        self.doc.content_hash = "a" * 64
        self.doc.extracted_data = {"source_text": "Test document"}
        self.session.commit()
        args = SimpleNamespace(client=self.client.id, actor=self.user.email, count=1,
                               apply=False, status=False, classify=False)
        with patch.object(batch, "AsyncSessionLocal", session):
            with self.assertRaises(ValueError):
                await batch.run(args, ["b"*64])
            await batch.run(args, [self.doc.content_hash])
            self.assertEqual(self.session.query(AccountingJob).count(), 0)
            args.apply = True
            self.v.status = "approved"
            with self.assertRaises(ValueError):
                await batch.run(args, [self.doc.content_hash])
            self.v.status = "draft"
            await batch.run(args, [self.doc.content_hash])
            await batch.run(args, [self.doc.content_hash])
            self.assertCountEqual([j.action for j in self.session.query(AccountingJob)],
                                  ["prepare", "master_discovery"])
            self.assertEqual(self.v.status, "draft")

    async def test_discovery_coalesces_uploads_and_follows_running_work(self):
        from app.services.master_workflow import schedule_discovery
        async def schedule():
            await schedule_discovery(self.db, self.client.id, self.client.tenant_id, self.user.id)
            await self.db.commit()
        await schedule()
        await schedule()
        task = self.session.execute(select(AccountingJob).where(AccountingJob.action == "master_discovery")).scalar_one()
        task.state = "running"
        await self.db.commit()
        await schedule()
        self.assertTrue(task.rerun_requested)

    async def test_unified_setup_resume_and_voucher_continuation(self):
        from app.api.v1 import company_setup as api
        from app.services import master_workflow as flow, ledger_import
        from app.models.tally_setup_job import TallySetupJob
        from xml.etree import ElementTree as ET
        nodes = {"cash": ET.fromstring('<LEDGER NAME="Cash"><PARENT>Cash-in-Hand</PARENT></LEDGER>')}
        catalog = dict(company_guid="guid-a", company="Company A", units=["Pcs"], unit_precision={"Pcs": 0},
            stock_items=[dict(name="Box", unit="Pcs", parent="Primary", batchwise=False)], stock_groups=["Primary"])
        with patch.object(ledger_import, "live", AsyncMock(return_value=nodes)), patch.object(
                ledger_import.TallyGateway, "inventory_masters", AsyncMock(return_value=catalog)):
            result = await api.generate_masters(self.client.id, self.db, self.user)
            body = api.GeneratedSelection(unified=True, generation_key=result["generation_key"], parties=[],
                items=[dict(name="Box", parent_group="Primary", unit="Pcs", decimal_places=0)],
                ledger_csv="Ledger name,Group,Opening AED,Bill-wise\nCash,Cash-in-Hand,0,No")
            preview = await api.generated_import(self.client.id, body, self.db, self.user)
            self.assertFalse(self.session.query(TallySetupJob).count())
            body.review_key = preview["review_key"]
            response = await api.generated_import(self.client.id, body, self.db, self.user)
            task = self.session.get(AccountingJob, response["id"])
            batch = self.session.get(TallySetupJob, task.target_id)
            first, second = [self.session.get(TallySetupJob, pk) for pk in batch.payload["children"]]
            self.assertEqual(ledger_import.fingerprint(first.payload), first.request_key)
            stamp = self.doc.updated_at
            self.doc.updated_at = stamp + timedelta(seconds=1)
            await self.db.commit()
            with self.assertRaises(HTTPException) as error:
                await flow.process(self.db, task, self.user)
            self.assertIn("Source documents changed", error.exception.detail)
            self.doc.updated_at = stamp
            await self.db.commit()
            with self.assertRaises(HTTPException):
                await api.resume_setup(self.client.id, first.id, self.db, self.user)
            with patch.object(flow.master_import, "advance_import", AsyncMock(return_value={
                    "state": "needs_attention", "progress": {"error": "Offline"}})):
                self.assertEqual((await flow.process(self.db, task, self.user))["state"], "needs_attention")
            self.assertFalse(self.session.query(AccountingJob).filter_by(action="prepare").count())
            task.state = "needs_attention"
            await self.db.commit()
            await flow.retry(self.db, self.client, self.user, task.id)
            @asynccontextmanager
            async def unlocked(*args):
                yield
            with patch.object(ledger_import, "company_post_lock", unlocked), patch(
                    "app.services.company_setup.company_post_lock", unlocked), patch(
                    "app.services.company_setup.refresh_company", AsyncMock(return_value=catalog)):
                self.assertEqual((await flow.process(self.db, task, self.user))["state"], "queued")
                self.assertEqual(first.state, "verified")
                self.assertEqual((await flow.process(self.db, task, self.user))["state"], "queued")
                self.assertEqual(second.state, "verified")
            self.assertEqual((await flow.process(self.db, task, self.user))["state"], "done")
            self.assertEqual(batch.state, "verified")
            await flow.process(self.db, task, self.user)
            self.assertEqual(self.session.query(AccountingJob).filter_by(action="prepare").count(), 1)
            self.assertFalse(self.session.query(AccountingJob).filter_by(action="post").count())

    async def asyncSetUp(self):
        self.engine=create_engine('sqlite:///:memory:')
        Base.metadata.create_all(self.engine)
        self.session=Session(self.engine,expire_on_commit=False); self.db=Adapter(self.session)
        self.identity_patch=patch('app.services.accounting_pipeline.verify_company_identity',new=AsyncMock())
        self.identity_patch.start()
        self.addCleanup(self.identity_patch.stop)
        self.native_duplicate_patch=patch('app.services.native_duplicates.find_native_duplicates',new=AsyncMock(return_value=[]))
        self.native_duplicate_patch.start(); self.addCleanup(self.native_duplicate_patch.stop)
        self.user=User(id='actor',tenant_id='tenant-a',email='ca@example.test',hashed_password='unused',role='ca_admin',is_active=True)
        from app.models.tenant import Tenant
        self.session.add(Tenant(id='tenant-a',name='Test firm',slug='tenant-a'))
        self.client=Client(id='company-a',tenant_id='tenant-a',name='Company A',tally_company='Company A',
            tally_setup={'company_guid':'guid-a'},tally_inventory_mappings={})
        self.doc=Document(id='source',tenant_id='tenant-a',client_id='company-a',file_name='journal.pdf',
            s3_key='stored/source',file_type='pdf',status='voucher_created',document_type='journal_voucher',
            confidence_score=.95,extracted_data={'document_type':'journal_voucher','document_date':'2026-05-20'},
            declared_side='journal_voucher',uploaded_by=self.user.email)
        self.v=Voucher(id='proposal',tenant_id='tenant-a',client_id='company-a',document_id='source',
            voucher_type='Journal',voucher_date=date(2026,5,20),party_name='Company A',amount=100.0,tax_amount=0,
            currency='AED',ledger_entries=[{'ledger_name':'Expense','is_debit':True,'amount':100},
            {'ledger_name':'Accrual','is_debit':False,'amount':100}],status='draft',created_by=self.user.email,
            invoice_subtype='as_voucher',stock_items=[],logistics_mode='references_only',delivery_notes=[],receipt_notes=[])
        self.session.add_all([self.user,self.client,self.doc,self.v]); self.session.commit()
        await set_review(self.db,self.doc,'ready_for_review',voucher=self.v,client=self.client)
        self.review=self.session.get(AccountingReview,self.doc.id)
        self.item=ReviewedItem(document_id=self.doc.id,fingerprint=self.review.fingerprint)

    async def asyncTearDown(self): self.session.close(); self.engine.dispose()

    async def test_refresh_rebuilds_unreviewed_links_but_never_restores_reviewed_decisions(self):
        from app.api.v1.accounting_review import refresh_batch_analysis
        from app.models.accounting_work import DocumentRelationship
        from app.services.audit_service import log
        self.doc.declared_side = None
        self.doc.document_type = "purchase_invoice"
        self.doc.extracted_data = dict(document_type="purchase_invoice",document_number="B-12",
            vendor_name="Example Ltd",total_amount=90,currency="EUR")
        payment=Document(id="pay",tenant_id=self.user.tenant_id,client_id=self.client.id,file_name="payment.pdf",
            s3_key="payment",file_type="pdf",status="extracted",document_type="payment_voucher",
            uploaded_by=self.user.email,extracted_data=dict(document_type="payment_voucher",total_amount=90,
                currency="EUR",vendor_name="Example Ltd",settles_invoice_number="B-12"))
        self.session.add(payment)
        self.session.commit()
        async def refresh():
            result=await refresh_batch_analysis(self.client.id,self.db,self.user)
            return result["settlement_chains"][0]
        self.assertEqual((await refresh())["remaining"],"0.00")
        row=self.session.query(DocumentRelationship).one()
        old=row.source_fingerprint
        payment.extracted_data={**payment.extracted_data,"source_recovery":{"date":"printed"}}
        self.assertEqual((await refresh())["remaining"],"0.00")
        self.assertNotEqual(row.source_fingerprint,old)
        row.state="stale"
        self.assertEqual((await refresh())["remaining"],"0.00")
        await log(self.db,"document_relationship",row.id,"relationship_reject",
                  tenant_id=self.user.tenant_id,client_id=self.client.id)
        row.state="stale"
        self.assertEqual((await refresh())["remaining"],"90.00")
        row.state="confirmed"
        payment.extracted_data={**payment.extracted_data,"document_date":"2026-03-20"}
        self.assertEqual((await refresh())["remaining"],"90.00")
        self.assertEqual(row.state,"stale")
        self.assertEqual((await refresh())["remaining"],"90.00")

    async def stale_purchase(self):
        from app.models.audit_log import AuditLog
        self.client.trn='100000000000001'
        self.doc.declared_side='supplier_invoice'
        self.doc.document_type='purchase_invoice'
        self.doc.extracted_data=dict(document_type='purchase_invoice',document_date='2026-05-20',
            invoice_subtype='item_invoice',vendor_name='Supplier LLC',buyer_name='Company A',
            source_text='Supplier / issuer\nSupplier LLC\nTRN: 100000000000002\nBuyer / bill to\nCompany A\nTRN: 100000000000001',
            document_number='INV1',total_amount=100,subtotal=100,vat_amount=0,
            line_items=[dict(description='Office Equipment',unit='Job',quantity=1,amount=100)])
        self.v.voucher_type='Purchase'
        self.v.invoice_subtype='item_invoice'
        self.v.party_name='Supplier LLC'
        self.v.bill_ref='INV1'
        self.db.add(AuditLog(entity_type='voucher',entity_id=self.v.id,action='created_from_document',
                             client_id=self.client.id,tenant_id=self.client.tenant_id))
        await set_review(self.db,self.doc,'needs_attention',[{'message':'Missing stock'}],self.v)

    async def test_setup_retries_blocked_draft_once_and_deduplicates_job_message(self):
        from app.api.v1 import company_setup as api
        await self.stale_purchase()
        with patch.object(api,'refresh_company',AsyncMock(return_value={})), patch.object(api,'requirements',AsyncMock(return_value=[])):
            for _ in range(2):
                await api.refresh_setup(self.client.id,self.db,self.user)
        job=self.session.query(AccountingJob).one()
        self.assertEqual((job.action,job.target_id),('prepare',self.doc.id))
        job.state='needs_attention'
        job.result={'message':'Missing stock'}
        await self.db.commit()
        queue=await review_queue(self.client.id,0,50,self.db,self.user)
        self.assertEqual(queue['items'][0]['issues'],[{'message':'Missing stock','category':'inventory_decision',
            'code':'missing_stock','fields':['line_items']}])

    async def test_nonstock_refresh_is_atomic_and_idempotent(self):
        from app.services.accounting_pipeline import prepare_document
        from xml.etree import ElementTree as ET
        await self.stale_purchase()
        with patch('app.services.expense_selection.TallyGateway') as gateway, patch(
                'app.services.accounting_pipeline.validate_proposal',new=AsyncMock()) as validate:
            gateway.return_value.object=AsyncMock(return_value=ET.fromstring('<COMPANY><GUID>guid-a</GUID></COMPANY>'))
            gateway.return_value.collection=AsyncMock(return_value=[
                ET.fromstring('<LEDGER NAME="Office Equipment"><PARENT>Fixed Assets</PARENT></LEDGER>')])
            validate.side_effect=HTTPException(422,'Validation failed')
            with self.assertRaises(HTTPException) as error:
                await prepare_document(self.db,self.doc,self.user)
            self.assertEqual(error.exception.detail,'Validation failed')
            self.assertEqual(self.session.query(Voucher).one().status,'draft')
            validate.side_effect=None
            for _ in range(2):
                await prepare_document(self.db,self.doc,self.user)
            self.assertEqual(self.session.query(Voucher).count(),2)
            self.assertEqual(self.v.status,'rejected')
            fresh=self.session.query(Voucher).filter_by(status='draft').one()
            self.assertEqual(fresh.invoice_subtype,'accounting_invoice')
            self.assertEqual(fresh.ledger_entries[0]['ledger_name'],'Office Equipment')
            self.assertEqual(self.review.voucher_id,fresh.id)

    async def test_manual_or_posted_drafts_are_never_reclassified(self):
        from app.services.accounting_pipeline import _refresh_nonstock_draft
        from app.models.audit_log import AuditLog
        await self.stale_purchase()
        for row,key,value in [(self.doc,'corrections',{'total_amount':100}),
                              (self.review,'reviewed_by','ca'),(self.v,'status','approved'),
                              (self.v,'tally_voucher_id','123'),(self.v,'status','pending_approval')]:
            old=getattr(row,key)
            setattr(row,key,value)
            await self.db.flush()
            self.assertIsNone(await _refresh_nonstock_draft(self.db,self.doc,self.v,self.client,self.user))
            setattr(row,key,old)
        self.db.add(AuditLog(entity_type='voucher',entity_id=self.v.id,action='entries_updated',
                             client_id=self.client.id,tenant_id=None))
        await self.db.flush()
        self.assertIsNone(await _refresh_nonstock_draft(self.db,self.doc,self.v,self.client,self.user))

    @asynccontextmanager
    async def factory(self):
        with Session(self.engine,expire_on_commit=False) as session:
            try: yield Adapter(session)
            except BaseException: session.rollback(); raise

    async def approve(self):
        with patch('app.api.v1.accounting_review.validate_proposal',new=AsyncMock()):
            return await approve_reviewed_item(self.db,self.user,self.client.id,self.item)

    async def assert_http(self,status,awaitable):
        with self.assertRaises(HTTPException) as raised: await awaitable
        self.assertEqual(raised.exception.status_code,status)

    async def test_fingerprint_survives_reload_and_tracks_source_and_company(self):
        initial=self.item.fingerprint
        self.session.expire_all()
        self.assertIsInstance(self.v.amount,Decimal)
        self.assertEqual(initial,proposal_fingerprint(self.doc,self.v,self.client))
        self.client.tally_setup={'company_guid':'changed'}
        self.assertNotEqual(initial,proposal_fingerprint(self.doc,self.v,self.client))
        self.client.tally_setup={'company_guid':'guid-a'}
        self.doc.corrections={'document_date':'2026-05-21'}
        self.assertNotEqual(initial,proposal_fingerprint(self.doc,self.v,self.client))

    async def test_approval_and_post_intent_are_persisted_and_retry_is_idempotent(self):
        result=await self.approve()
        self.assertEqual(self.v.status,'approved')
        self.assertEqual(self.v.approved_entries,self.v.ledger_entries)
        self.assertEqual(self.review.state,'posting')
        again=await self.approve()
        self.assertEqual(result['job_id'],again['job_id'])
        self.assertEqual(len(self.session.execute(select(AccountingJob)).scalars().all()),1)
        queue=await review_queue(self.client.id,0,50,self.db,self.user)
        self.assertEqual(queue['items'][0]['state'],'posting')

    async def test_changed_proposal_is_not_approved(self):
        self.v.narration='Changed after selection'; self.session.commit()
        await self.assert_http(409,self.approve())
        self.assertEqual(self.v.status,'draft')
        self.assertFalse(self.session.execute(select(AccountingJob)).first())

    async def test_correction_preserves_metadata_and_checks_discounts(self):
        row = dict(description="Product", discount_amount=None, model_extra="original")
        self.doc.extracted_data = {**self.doc.extracted_data, "line_items":[row]}
        self.session.commit()
        for change in [dict(discount_amount=-1), dict(discount_amount="NaN"), dict(model_extra="bad"), dict(injected=True)]:
            await self.assert_http(422, correct_document_fields(self.doc.id,
                {"fields":{"line_items":[{**row, **change}]}}, self.db, self.user))
        await correct_document_fields(self.doc.id, {"fields":{"line_items":[{**row, "discount_amount":"2.5"}]}},
                                      self.db,self.user)
        self.assertEqual(self.doc.extracted_data["line_items"], [{**row,"discount_amount":2.5}])

    async def test_source_correction_retires_draft_and_fixes_number_and_date_aliases(self):
        await correct_document_fields(self.doc.id,{'expected_updated_at':self.doc.updated_at.isoformat(),
            'fields':{'invoice_number':'REVIEWED-2','invoice_date':'2026-05-21',
                'line_items':[{'description':'Corrected source line','quantity':'1','amount':'100','vat_rate':'0'}]}},self.db,self.user)
        self.assertEqual(self.v.status,'rejected'); self.assertEqual(self.v.amount,100)
        self.assertEqual(self.doc.status,'reviewed')
        self.assertEqual(self.doc.extracted_data['document_number'],'REVIEWED-2')
        self.assertEqual(self.doc.extracted_data['document_date'],'2026-05-21')
        self.assertEqual(self.doc.extracted_data['line_items'][0]['quantity'],1)
        self.assertTrue(self.session.execute(select(AccountingJob).where(AccountingJob.action=='prepare')).first())

    async def test_posted_uncertain_and_approved_source_corrections_are_blocked(self):
        for status in ('approved','verification_failed','synced_to_tally'):
            self.v.status=status; self.session.commit()
            await self.assert_http(409,correct_document_fields(self.doc.id,{'fields':{'invoice_number':'X'}},self.db,self.user))

    async def test_withdrawal_cancels_unposted_work_but_cannot_touch_started_posting(self):
        approved=await self.approve()
        await withdraw_approval(self.client.id,self.v.id,self.db,self.user)
        self.assertEqual(self.v.status,'draft'); self.assertIsNone(self.v.approved_entries)
        self.assertEqual(self.session.get(AccountingJob,approved['job_id']).state,'cancelled')
        self.v.status='posting_to_tally'; self.session.commit()
        await self.assert_http(409,withdraw_approval(self.client.id,self.v.id,self.db,self.user))

    async def test_rebuild_retires_only_unposted_proposals(self):
        await rebuild_draft(self.client.id,self.doc.id,self.db,self.user)
        self.assertEqual(self.v.status,'rejected'); self.assertEqual(self.doc.status,'reviewed')
        self.v.status='synced_to_tally'; self.doc.status='voucher_created'; self.session.commit()
        await self.assert_http(409,rebuild_draft(self.client.id,self.doc.id,self.db,self.user))

    async def test_live_check_committing_a_concurrent_change_cannot_approve_old_snapshot(self):
        async def changed(*args,**kwargs):
            self.v.amount=150; await self.db.commit()
        with patch('app.api.v1.accounting_review.validate_proposal',new=changed):
            await self.assert_http(409,approve_reviewed_item(self.db,self.user,self.client.id,self.item))
        self.assertFalse(self.session.execute(select(AccountingJob)).first())

    async def test_failed_approval_rolls_back_post_intent_and_state(self):
        with patch('app.api.v1.accounting_review.validate_proposal',new=AsyncMock()),patch(
            'app.api.v1.vouchers.approve_voucher',new=AsyncMock(side_effect=HTTPException(422,'blocked'))):
            await self.assert_http(422,approve_reviewed_item(self.db,self.user,self.client.id,self.item))
        await self.db.rollback()
        self.assertEqual(self.session.get(Voucher,'proposal').status,'draft')
        self.assertEqual(self.session.get(AccountingReview,'source').state,'ready_for_review')
        self.assertFalse(self.session.execute(select(AccountingJob)).first())

    async def test_staff_and_foreign_company_cannot_approve(self):
        self.user.role='ca_staff'
        await self.assert_http(403,self.approve())
        self.user.role='ca_admin'; self.user.tenant_id='another-tenant'
        await self.assert_http(404,self.approve())

    async def test_unchanged_live_checks_remain_valid_after_16_minutes(self):
        self.review.updated_at=datetime.utcnow()-timedelta(minutes=16); self.session.commit()
        result=await self.approve()
        self.assertEqual(result['status'],'queued')
        self.assertEqual(self.v.status,'approved')
        self.assertEqual(self.review.state,'posting')

    async def test_upload_duplicate_returns_original_and_one_durable_extraction(self):
        with patch('app.api.v1.documents._upload_to_s3') as storage:
            async def upload(company):
                return await upload_document(BackgroundTasks(),company,
                    UploadFile(filename='new.pdf',file=io.BytesIO(b'%PDF-test-source')),None,self.db,self.user)
            first=await upload(self.client.id); second=await upload(self.client.id)
        self.assertEqual(first['id'],second['id']); self.assertTrue(second['duplicate'])
        self.assertEqual(storage.call_count,1)
        work=self.session.execute(select(AccountingJob).where(AccountingJob.target_id==first['id'])).scalars().all()
        self.assertEqual([j.action for j in work],['extract'])
        self.assertEqual(work[0].actor_id,self.user.id)

    async def test_office_file_is_retained_without_sending_it_as_a_jpeg(self):
        from app.api.v1.documents import _run_extraction
        self.session.delete(self.v); self.session.delete(self.review)
        self.doc.status='uploaded'; self.doc.file_type='csv'; self.doc.extracted_data=None; self.session.commit()
        with patch('app.api.v1.documents.AsyncSessionLocal',self.factory),patch(
            'app.api.v1.documents.extract_document') as vision,patch(
            'app.api.v1.documents._download_from_s3_to_temp') as download:
            await _run_extraction(self.doc.id)
        self.session.expire_all()
        self.assertEqual(self.doc.document_type,'supporting_file')
        self.assertEqual(self.doc.s3_key,'stored/source')
        vision.assert_not_called(); download.assert_not_called()

    async def test_scan_uses_ocr_evidence_to_resolve_company_direction(self):
        from app.api.v1.documents import _run_extraction
        import importlib
        with patch('boto3.client'):
            ocr_module=importlib.import_module('app.services.textract_service')
        self.session.delete(self.v); self.session.delete(self.review)
        self.doc.status='uploaded'; self.doc.file_type='png'; self.doc.extracted_data=None
        self.client.trn='100000000000001'; self.session.commit()
        source='Supplier / issuer\nSupplier LLC\nTRN: 100000000000002\nBuyer / bill to\nCompany A\nTRN: 100000000000001'
        model={'document_type':'sales_invoice','document_number':'INV-1','overall_confidence':.95,
            'document_date':'2026-05-20','vendor_name':'Company A','vendor_trn':'100000000000001',
            'buyer_name':'Supplier LLC','buyer_trn':'100000000000002'}
        with patch('app.api.v1.documents.AsyncSessionLocal',self.factory),patch(
            'app.api.v1.documents._download_from_s3_to_temp',return_value='isolated-nonexistent.png'),patch(
            'app.api.v1.documents.extract_document',return_value=model),patch(
            'app.api.v1.documents.extract_text',return_value=''),patch.object(
            ocr_module,'extract_text_from_s3',return_value={'raw_text':source,'avg_confidence':97,
                'coverage':{'complete':True,'total_pages':1}}):
            await _run_extraction(self.doc.id)
        self.session.expire_all()
        self.assertEqual(self.doc.document_type,'purchase_invoice')
        self.assertEqual(self.doc.extracted_data['verified_declared_side'],'supplier_invoice')
        self.assertEqual(self.doc.extracted_data['source_text_method'],'textract')
        self.assertEqual(self.doc.extracted_data['vendor_name'],'Supplier LLC')

    async def test_archived_source_is_not_resurrected_by_an_extraction_retry(self):
        from app.api.v1.documents import _run_extraction
        self.doc.status='archived'; self.session.commit()
        with patch('app.api.v1.documents.AsyncSessionLocal',self.factory),patch(
            'app.api.v1.documents.extract_document') as vision:
            await _run_extraction(self.doc.id)
        self.session.expire_all(); self.assertEqual(self.doc.status,'archived'); vision.assert_not_called()

    async def test_upload_through_verified_posting_with_real_persisted_transitions(self):
        self.session.delete(self.v); self.session.delete(self.review); self.session.delete(self.doc)
        self.client.trn='100000000000001'; self.session.commit()
        extracted={'document_type':'purchase_invoice','document_number':'SUP-1','document_date':'2026-05-20',
            'total_amount':105,'subtotal':100,'vat_amount':5,'currency':'AED','overall_confidence':.95,
            'invoice_subtype':'accounting_invoice','expense_type':'service','vendor_name':'Supplier LLC',
            'vendor_trn':'100000000000002','line_items':[{'description':'Courier service','quantity':1,
                'unit':'Service','unit_price':100,'amount':100,'vat_rate':5}]}
        source='Supplier / issuer\nSupplier LLC\nTRN: 100000000000002\nBuyer / bill to\nCompany A\nTRN: 100000000000001'
        with patch('app.api.v1.documents._upload_to_s3'):
            uploaded=await upload_document(BackgroundTasks(),self.client.id,
                UploadFile(filename='service.pdf',file=io.BytesIO(b'%PDF-service-invoice')),None,self.db,self.user)
        import tempfile
        import fitz
        source += "\nSUP-1 2026-05-20 AED\nCourier service 1 100 100\nVAT 5 Total 105"
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as handle:
            path = handle.name
        with fitz.open() as pdf:
            pdf.new_page().insert_text((40, 40), source)
            pdf.save(path)
        async def choose_expense(db,client,data): return {**data,'default_expense_ledger':'Courier Charges'}
        async def compare_batch():
            task = await jobs.claim_job()
            self.assertEqual(task.action, "batch_analysis")
            result = await jobs.execute_job(task)
            self.assertEqual(result["state"], "done")
            self.assertGreaterEqual(result["documents"], 1)
            await jobs.finish(task, result["state"], result)
        async def discover():
            from xml.etree import ElementTree as ET
            from app.services import ledger_import
            task = await jobs.claim_job()
            self.assertEqual(task.action, "master_discovery")
            nodes = {"cash": ET.fromstring('<LEDGER NAME="Cash"><PARENT>Cash-in-Hand</PARENT></LEDGER>')}
            catalog = dict(company_guid="guid-a", company="Company A", stock_items=[], units=[],
                           unit_precision={}, stock_groups=["Primary"])
            with patch.object(ledger_import, "live", AsyncMock(return_value=nodes)), patch.object(
                    ledger_import.TallyGateway, "inventory_masters", AsyncMock(return_value=catalog)):
                result = await jobs.execute_job(task)
                self.assertEqual(result["state"], "done")
                self.assertIn("1 parties", result["message"])
                await jobs.finish(task, result["state"], result)
        with patch.object(jobs,'AsyncSessionLocal',self.factory),patch(
            'app.api.v1.documents.AsyncSessionLocal',self.factory),patch(
            'app.api.v1.documents._download_from_s3_to_temp',return_value=path),patch(
            'app.api.v1.documents.extract_document',return_value=extracted),patch(
            'app.services.expense_selection.select_service_expense',new=choose_expense),patch(
            'app.services.company_setup.accounting_issues',new=AsyncMock(return_value=[])):
            extract_job=await jobs.claim_job(); self.assertEqual(extract_job.action,'extract')
            outcome=await jobs.execute_job(extract_job); await jobs.finish(extract_job,outcome['state'],outcome)
            await discover()
            prepare_job=await jobs.claim_job(); self.assertEqual(prepare_job.action,'prepare')
            outcome=await jobs.execute_job(prepare_job); await jobs.finish(prepare_job,outcome['state'],outcome)
            await compare_batch()
            self.session.expire_all()
            queue=await review_queue(self.client.id,0,50,self.db,self.user)
            row=queue['items'][0]; self.assertEqual(row['state'],'ready_for_review',row['issues'])
            self.assertEqual(row['voucher']['type'],'Purchase')
            self.assertEqual(row['voucher']['party'],'Supplier LLC')
            prior_id=row['voucher']['id']
            fresh_source=self.session.get(Document,uploaded['id'])
            await correct_document_fields(fresh_source.id,{'expected_updated_at':fresh_source.updated_at.isoformat(),
                'fields':{'invoice_number':'SUP-2'}},self.db,self.user)
            await discover()
            revision_job=await jobs.claim_job(); self.assertEqual(revision_job.action,'prepare')
            outcome=await jobs.execute_job(revision_job); await jobs.finish(revision_job,outcome['state'],outcome)
            await compare_batch()
            self.session.expire_all()
            queue=await review_queue(self.client.id,0,50,self.db,self.user)
            row=queue['items'][0]
            self.assertEqual(row['state'],'needs_attention')
            self.assertIn('field review', row['issues'][0]['message'])
            await confirm_source_review(self.client.id,uploaded['id'],
                SourceReview(reviewed=True,fingerprint=source_fingerprint(fresh_source)),self.db,self.user)
            check=await jobs.claim_job()
            outcome=await jobs.execute_job(check); await jobs.finish(check,outcome['state'],outcome)
            await compare_batch()
            self.session.expire_all()
            row=(await review_queue(self.client.id,0,50,self.db,self.user))['items'][0]
            self.assertEqual(row['state'],'ready_for_review',row['issues'])
            self.assertNotEqual(row['voucher']['id'],prior_id)
            self.assertEqual(self.session.get(Voucher,prior_id).status,'rejected')
            self.assertEqual(row['voucher']['reference'],'SUP-2')
            reviewed=ReviewedItem(document_id=uploaded['id'],fingerprint=row['fingerprint'])
            await approve_reviewed_item(self.db,self.user,self.client.id,reviewed)
            with patch('app.services.invoice_party_setup.ensure_invoice_party',new=AsyncMock(return_value=None)),patch(
                'app.services.voucher_ledger_setup.ensure_approved_invoice_ledgers',new=AsyncMock()),patch(
                'app.api.v1.vouchers._post_to_tally_sync',new=AsyncMock(return_value={'success':True,'tally_voucher_id':'77'})),patch(
                'app.api.v1.vouchers._verify_tally_voucher',new=AsyncMock(return_value={'verified':True,'checks':{'native_readback':True}})):
                post_job=await jobs.claim_job(); self.assertEqual(post_job.action,'post')
                outcome=await jobs.execute_job(post_job); await jobs.finish(post_job,outcome['state'],outcome)
            self.assertTrue(outcome['verified'])
        self.session.expire_all()
        queue=await review_queue(self.client.id,0,50,self.db,self.user)
        self.assertEqual(queue['items'][0]['state'],'posted')
        voucher=self.session.get(Voucher,row['voucher']['id'])
        self.assertEqual(voucher.tally_voucher_id,'77'); self.assertIsNotNone(voucher.tally_verified_at)

    async def test_approved_snapshot_blocks_changes_but_allows_unrelated_learned_mappings(self):
        approved=await self.approve()
        job=self.session.get(AccountingJob,approved['job_id'])
        self.client.tally_inventory_mappings={'guid-a':{'units':{'pcs':'Pcs'}}}; self.session.commit()
        with patch.object(jobs,'AsyncSessionLocal',self.factory),patch(
            'app.api.v1.vouchers.post_voucher_to_tally',new=AsyncMock(return_value={'verified':True})) as send:
            await jobs.execute_job(job); send.assert_awaited_once()
            send.reset_mock()
            self.v.narration='An unreviewed replacement'; self.session.commit()
            await self.assert_http(409,jobs.execute_job(job)); send.assert_not_awaited()

    async def test_explicit_post_rejection_is_attention_instead_of_false_posting_status(self):
        self.v.status='approved'
        failed=SimpleNamespace(action='post',state='needs_attention',result={'message':'Rejected by Tally'})
        self.assertEqual(public_state(self.doc,self.v,self.review,[failed]),'needs_attention')

    async def test_same_bytes_are_scoped_to_company_and_database_rejects_duplicate(self):
        self.doc.content_hash='f'*64; self.session.commit()
        other=Document(id='other',tenant_id='tenant-a',client_id='company-b',file_name='copy.pdf',content_hash='f'*64)
        self.session.add(other); self.session.commit()
        duplicate=Document(tenant_id='tenant-a',client_id='company-a',file_name='same.pdf',content_hash='f'*64)
        self.session.add(duplicate)
        with self.assertRaises(IntegrityError): self.session.commit()
        self.session.rollback()

    async def test_document_duplicates_use_exact_party_kind_and_source_reference(self):
        from app.api.v1.vouchers import check_duplicate_invoice
        self.v.voucher_type='Purchase'; self.v.party_name='Supplier A'; self.v.bill_ref='INV-10'
        self.v.narration='Purchase invoice INV-10 from Supplier A'
        self.doc.extracted_data={'document_number':'INV-10'}; self.session.commit()
        async def duplicate(ref,party='Supplier A',kind='Purchase'):
            return await check_duplicate_invoice(self.db,self.client.id,ref,party_name=party,voucher_type=kind,tenant_id='tenant-a')
        self.assertIsNone(await duplicate('INV-1'))
        self.assertIsNone(await duplicate('INV-10','Supplier B'))
        self.assertIsNone(await duplicate('INV-10',kind='Sales'))
        self.assertEqual(await duplicate('inv-10'),self.v.id)
        self.v.voucher_type='Payment'; self.doc.extracted_data={'document_number':'PAY-1','invoice_number':'INV-10'}
        self.session.commit()
        self.assertEqual(await duplicate('PAY-1',kind='Payment'),self.v.id)
        self.assertIsNone(await duplicate('INV-10',kind='Payment'))

    async def test_foreign_company_queue_is_hidden(self):
        outsider=SimpleNamespace(role='ca_staff',tenant_id='other-tenant')
        await self.assert_http(404,review_queue(self.client.id,0,50,self.db,outsider))

    async def test_categories_filter_across_pages_and_counts_cover_the_company(self):
        for index in range(55):
            doc=Document(id=f'support-{index:02}',tenant_id='tenant-a',client_id=self.client.id,
                file_name=f'note-{index}.pdf',status='extracted',document_type='delivery_note')
            review=AccountingReview(document_id=doc.id,tenant_id='tenant-a',client_id=self.client.id,
                state='supporting_document',issues=[])
            self.session.add_all([doc,review])
        self.session.commit()
        first=await review_queue(self.client.id,0,10,self.db,self.user,state='supporting_document')
        last=await review_queue(self.client.id,50,10,self.db,self.user,state='supporting_document')
        ready=await review_queue(self.client.id,0,10,self.db,self.user,state='ready_for_review')
        self.assertEqual(first['total'],55); self.assertEqual(len(first['items']),10)
        self.assertEqual(len(last['items']),5); self.assertEqual(first['counts']['all'],56)
        self.assertEqual(ready['total'],1); self.assertEqual(ready['items'][0]['document_id'],'source')

    async def test_memory_requires_scoped_verified_approval_and_respects_exclusion(self):
        from types import SimpleNamespace
        from datetime import datetime
        from app.services.document_memory import history
        from app.api.v1.documents import set_learning, LearningPreference
        query=SimpleNamespace(id='new',tenant_id=self.doc.tenant_id,client_id=self.doc.client_id)
        self.assertFalse(await history(self.db,query))
        self.v.status="posted_to_tally"
        self.v.approved_at=self.v.tally_verified_at=datetime.utcnow()
        await self.db.commit()
        self.assertEqual(len(await history(self.db,query)),1)
        for allowed in [False,True]:
            await set_learning(self.doc.id,LearningPreference(allowed=allowed),self.db,self.user)
            self.assertEqual(bool(await history(self.db,query)),allowed)
        query.client_id="other"
        self.assertFalse(await history(self.db,query))
        query.client_id=self.doc.client_id
        query.tenant_id="other"
        self.assertFalse(await history(self.db,query))

    async def test_low_confidence_review_is_bound_to_current_source(self):
        self.doc.confidence_score=.7; self.session.commit()
        await self.assert_http(422,validate_proposal(self.db,self.doc,self.v,self.client,live=False))
        await confirm_source_review(self.client.id,self.doc.id,
            SourceReview(reviewed=True,fingerprint=source_fingerprint(self.doc)),self.db,self.user)
        await validate_proposal(self.db,self.doc,self.v,self.client,live=False)
        self.doc.corrections={'amount':200}; self.session.commit()
        await self.assert_http(422,validate_proposal(self.db,self.doc,self.v,self.client,live=False))

    async def test_low_confidence_supporting_note_needs_its_own_version_bound_field_review(self):
        from app.services.accounting_pipeline import verify_supporting_quality
        note=Document(id='uncertain-note',tenant_id='tenant-a',client_id=self.client.id,file_name='receipt.pdf',
            document_type='receipt_note',status='extracted',confidence_score=.5,
            extracted_data={'document_type':'receipt_note','document_number':'RN-1'})
        self.session.add(note); self.v.receipt_notes=[{'receipt_note_no':'RN-1'}]; self.session.commit()
        await self.assert_http(422,verify_supporting_quality(self.db,self.doc,self.v))
        await confirm_source_review(self.client.id,note.id,SourceReview(reviewed=True,fingerprint=source_fingerprint(note)),self.db,self.user)
        await verify_supporting_quality(self.db,self.doc,self.v)
        note.extracted_data={**note.extracted_data,'line_items':[{'description':'Changed quantity','quantity':3}]}
        self.session.commit()
        await self.assert_http(422,verify_supporting_quality(self.db,self.doc,self.v))

    async def test_nonfinite_or_missing_direction_rows_are_blocked(self):
        self.v.ledger_entries=[{'ledger_name':'Expense','amount':'NaN','is_debit':True}]
        await self.assert_http(422,validate_proposal(self.db,self.doc,self.v,self.client,live=False))
        self.v.ledger_entries=[{'ledger_name':'Expense','amount':100}]
        await self.assert_http(422,validate_proposal(self.db,self.doc,self.v,self.client,live=False))

    async def test_recovery_is_a_durable_intent_without_tally_writes(self):
        self.v.status='verification_failed'; self.session.commit()
        first=await recover_posting(self.client.id,self.v.id,self.db,self.user)
        again=await recover_posting(self.client.id,self.v.id,self.db,self.user)
        self.assertEqual(first['job_id'],again['job_id'])
        self.assertEqual(self.v.status,'verification_failed')

    async def test_lease_recovery_and_stale_owner_fencing(self):
        job=await jobs.enqueue(self.db,tenant_id='tenant-a',client_id=self.client.id,actor_id=self.user.id,
            action='prepare',target_id=self.doc.id,request_key='lease-test')
        job.state='running'; job.lease_token='old'; job.lease_until=datetime.utcnow()-timedelta(seconds=1)
        self.session.commit()
        stale=SimpleNamespace(id=job.id,lease_token='old')
        with patch.object(jobs,'AsyncSessionLocal',self.factory):
            claimed=await jobs.claim_job()
            self.assertNotEqual(claimed.lease_token,'old')
            await jobs.finish(stale,'done',{'wrong':True})
            self.session.expire_all()
            self.assertEqual(self.session.get(AccountingJob,job.id).state,'running')
            await jobs.finish(claimed,'done',{'recovered':True})
        self.session.expire_all()
        self.assertEqual(self.session.get(AccountingJob,job.id).result,{'recovered':True})

    async def test_arrivals_coalesce_and_a_running_preparation_gets_one_followup(self):
        for event in range(8):
            await jobs.enqueue_company_preparation(self.db,self.client.id,self.client.tenant_id,self.user.id,str(event))
        self.session.commit()
        work=self.session.execute(select(AccountingJob)).scalars().all()
        self.assertEqual(len(work),1)
        with patch.object(jobs,'AsyncSessionLocal',self.factory):
            claimed=await jobs.claim_job()
            await jobs.enqueue_company_preparation(self.db,self.client.id,self.client.tenant_id,self.user.id,'late-evidence')
            self.session.commit()
            await jobs.finish(claimed,'done',{})
        self.session.expire_all()
        work=self.session.execute(select(AccountingJob)).scalars().all()
        self.assertEqual(len(work),1); self.assertEqual(work[0].state,'queued')

    async def test_late_delivery_and_receipt_notes_move_invoices_from_waiting_to_ready(self):
        for purchase in (False,True):
            with self.subTest(purchase=purchase):
                self.v.status='draft'; self.v.voucher_type='Purchase' if purchase else 'Sales'
                self.v.invoice_subtype='item_invoice'; self.v.logistics_mode='references_only'
                self.v.amount=20; self.v.tax_amount=0
                self.v.stock_items=[{'name':'Valve','quantity':'2','unit_price':'10','per':'pcs','amount':'20','ledger_name':'Goods'}]
                self.v.receipt_notes=[]; self.v.delivery_notes=[]
                self.doc.extracted_data={'document_type':'purchase_invoice' if purchase else 'sales_invoice',
                    'document_number':'INV-1','document_date':'2026-05-20',
                    'receipt_notes' if purchase else 'delivery_notes':[
                        {'receipt_note_no' if purchase else 'delivery_note_no':'NOTE-1'}]}
                self.session.commit()
                job=SimpleNamespace(actor_id=self.user.id,tenant_id=self.client.tenant_id,client_id=self.client.id,
                    action='prepare',target_id=self.doc.id,id='prepare-test')
                catalog={'company_guid':'guid-a','stock_items':[{'name':'Valve','unit':'pcs','batchwise':False}],
                    'godowns':['Warehouse'],'batches':{'Valve':[]}}
                with patch.object(jobs,'AsyncSessionLocal',self.factory),patch(
                    'app.services.accounting_pipeline.validate_proposal',new=AsyncMock()),patch(
                    'app.services.linked_tally.TallyGateway.inventory_masters',new=AsyncMock(return_value=catalog)):
                    result=await jobs.execute_job(job)
                    self.session.expire_all()
                    self.assertEqual(result['state'],'needs_attention')
                    self.assertEqual(self.session.get(AccountingReview,'source').state,'waiting_for_documents')
                    note=Document(id='receipt' if purchase else 'delivery',tenant_id=self.client.tenant_id,client_id=self.client.id,
                        file_name='note.pdf',status='extracted',document_type='receipt_note' if purchase else 'delivery_note',
                        extracted_data={'document_type':'receipt_note' if purchase else 'delivery_note','document_number':'NOTE-1',
                            'document_date':'2026-05-19','related_invoice_number':'INV-1',
                            'line_items':[{'description':'Valve','unit':'pcs','quantity':2,'godown':''}]})
                    self.session.add(note); self.session.commit()
                    await jobs.execute_job(job)
                self.session.expire_all()
                ready=self.session.get(AccountingReview,'source')
                self.assertEqual(ready.state,'ready_for_review')
                voucher=self.session.get(Voucher,'proposal')
                notes=voucher.receipt_notes if purchase else voucher.delivery_notes
                self.assertEqual(notes[0]['allocations'][0]['quantity'],'2')
                self.assertEqual(notes[0]['allocations'][0]['godown'],'Warehouse')
                self.assertEqual(voucher.logistics_mode,'linked_notes')
                saved_notes=notes.copy()
                from app.services.accounting_pipeline import verify_supporting_snapshot
                with patch('app.services.linked_tally.TallyGateway.inventory_masters',new=AsyncMock(return_value=catalog)):
                    await verify_supporting_snapshot(self.db,self.doc,voucher,self.client)
                    catalog['godowns'].append('Second')
                    await self.assert_http(409,verify_supporting_snapshot(self.db,self.doc,voucher,self.client))
                    catalog['godowns'].pop()
                    note.extracted_data={**note.extracted_data,'document_date':'2026-05-20'}; self.session.commit()
                    await self.assert_http(409,verify_supporting_snapshot(self.db,self.doc,voucher,self.client))
                self.assertEqual(voucher.receipt_notes if purchase else voucher.delivery_notes,saved_notes)
                self.session.delete(note); self.session.commit()

    async def post_job(self,status='approved'):
        self.v.status=status; self.session.commit()
        job=await jobs.enqueue(self.db,tenant_id='tenant-a',client_id=self.client.id,actor_id=self.user.id,
            action='post',target_id=self.v.id,request_key='post-test')
        self.session.commit(); return job

    async def stock_batch(self):
        from app.services.accounting_pipeline import _prepare_review
        from app.api.v1.accounting_review import BatchApproval
        scope=dict(tenant_id=self.client.tenant_id,client_id=self.client.id)
        sale_doc=Document(id='sale',file_name='sale.pdf',s3_key='sale',file_type='pdf',status='voucher_created',
            document_type='sales_invoice',extracted_data={},uploaded_by=self.user.email,**scope)
        sale=Voucher(id='outgoing',document_id=sale_doc.id,voucher_date=date(2026,5,22),party_name='Buyer',
            amount=100,tax_amount=0,currency='AED',status='draft',created_by=self.user.email,**scope)
        self.session.add_all([sale_doc,sale])
        for v,kind in [(self.v,'Purchase'),(sale,'Sales')]:
            purchase=kind=='Purchase'
            v.voucher_type=kind
            v.bill_ref=kind+'-1'
            v.invoice_subtype='item_invoice'
            v.logistics_mode='linked_notes'
            v.stock_items=[dict(name='Box',quantity='10',per='Pcs',unit_price='10',amount='100',ledger_name='Goods')]
            v.ledger_entries=[dict(ledger_name='Goods',amount=100,is_debit=purchase),
                              dict(ledger_name=v.party_name,amount=100,is_debit=not purchase)]
            note={'receipt_note_no' if purchase else 'delivery_note_no':kind+'-note',
                  'date':v.voucher_date.isoformat(),'allocations':[dict(stock_line_index=0,quantity='10',godown='East')]}
            v.receipt_notes=[note] if purchase else []
            v.delivery_notes=[] if purchase else [note]
        await self.db.commit()
        async def checked(db,doc,v,client,stock_snapshot):
            if v.voucher_type=='Sales':
                stock_snapshot.append(dict(day='20260522',key=['Box','East','Primary Batch','Pcs'],quantity='10',available='0'))
        with patch('app.services.accounting_pipeline.validate_proposal',new=checked):
            self.review.state='preparing'
            blocked=await _prepare_review(self.db,sale_doc,sale,self.client,self.user)
            self.assertEqual(blocked.state,'needs_attention')
            purchase=await _prepare_review(self.db,self.doc,self.v,self.client,self.user)
            self.assertEqual(self.session.query(AccountingJob).filter_by(action='prepare').one().target_id,sale_doc.id)
            self.session.query(AccountingJob).filter_by(action='prepare').one().state='done'
            waiting=await _prepare_review(self.db,sale_doc,sale,self.client,self.user)
        self.assertEqual(waiting.state,'awaiting_purchase')
        self.assertEqual(waiting.issues[0]['purchase_documents'],[self.doc.id])
        return BatchApproval(reviewed=True,items=[ReviewedItem(document_id=r.document_id,fingerprint=r.fingerprint)
                                                 for r in (waiting,purchase)])

    async def test_printed_invoice_links_an_untouched_payment_or_blocks_it(self):
        from app.models.audit_log import AuditLog
        from app.services.accounting_pipeline import refresh_settlement, check_settlement_link
        async def refresh(): await refresh_settlement(self.db,self.doc,self.v,self.client,self.user)
        async def guard(): await check_settlement_link(self.db,self.doc,self.v,self.client)
        def reset(line,kind='Payment'):
            self.session.query(AuditLog).delete()
            self.v.voucher_type=kind; self.v.party_name='Atlas Motor Parts LLC'; self.v.bill_ref=None; self.v.status='draft'
            self.v.ledger_entries=[dict(ledger_name='Atlas Motor Parts LLC',is_debit=kind=='Payment',amount=1000,bill_ref=''),
                                   dict(ledger_name='Bank',is_debit=kind!='Payment',amount=1000)]
            self.doc.declared_side='our_payment_voucher' if kind=='Payment' else 'our_receipt_voucher'
            self.doc.corrections=None; self.review.reviewed_by=None
            self.doc.extracted_data=dict(document_type='payment_voucher' if kind=='Payment' else 'receipt',document_number='HP-PV-001',
                vendor_name='Atlas Motor Parts LLC',buyer_name='Atlas Motor Parts LLC',source_text='Reference HP-PV-001\n'+line)
            self.db.add(AuditLog(entity_type='voucher',entity_id=self.v.id,action='created_from_document',
                client_id=self.client.id,tenant_id=self.client.tenant_id))
            self.session.commit()
        for kind in ('Payment','Receipt'):
            reset('Related invoice AP-PI-001',kind)
            with self.assertRaises(HTTPException) as caught: await guard()
            self.assertIn('names AP-PI-001 but is not linked',caught.exception.detail)
            await refresh(); await guard()
            self.assertEqual((self.v.bill_ref,self.v.ledger_entries[0]['bill_ref']),('AP-PI-001','AP-PI-001'))
            self.assertNotIn('bill_ref',self.v.ledger_entries[1])
            await refresh()
            self.assertEqual(self.session.query(AuditLog).filter_by(action='settlement_linked').count(),1)
        # Reviewed or edited drafts and two printed invoices are never linked by the machine, and stay blocked.
        reset('Related invoice AP-PI-001'); self.review.reviewed_by='reviewer'; self.session.commit()
        await refresh(); self.assertIsNone(self.v.bill_ref)
        reset('Related invoice AP-PI-001'); self.db.add(AuditLog(entity_type='voucher',entity_id=self.v.id,action='entries_updated',
            client_id=self.client.id,tenant_id=self.client.tenant_id)); self.session.commit()
        await refresh(); self.assertIsNone(self.v.bill_ref)
        reset('Related invoice AP-PI-001\nRelated invoice AP-PI-003'); await refresh(); self.assertIsNone(self.v.bill_ref)
        with self.assertRaises(HTTPException): await guard()
        # Unknown wording still blocks when the page prints one of this party's own invoices.
        reset('Clearing of AP-PI-001 balance'); await guard()
        self.session.add(Voucher(id='bill',tenant_id='tenant-a',client_id='company-a',voucher_type='Purchase',bill_ref='AP-PI-001',
            voucher_date=date(2026,5,2),party_name='Atlas Motor Parts LLC',amount=1953,currency='AED',status='draft',created_by='x'))
        self.session.commit()
        with self.assertRaises(HTTPException): await guard()
        # A genuine advance, and a person's decision to leave it unlinked, are allowed.
        reset('Advance for June supplies'); await refresh(); await guard()
        reset('Related invoice AP-PI-001'); self.doc.corrections={'settles_invoice_number':None}; self.session.commit()
        await refresh(); await guard(); self.assertIsNone(self.v.bill_ref)

    async def test_settlement_party_and_refund_follow_the_source(self):
        from datetime import datetime
        from app.api.v1.documents import settlement_party
        from app.models.audit_log import AuditLog
        from app.services.accounting_pipeline import refresh_settlement
        async def refresh(): await refresh_settlement(self.db,self.doc,self.v,self.client,self.user)
        def reset(kind,party='Company A'):
            self.v.voucher_type=kind; self.v.party_name=party; self.v.bill_ref='CN-1'; self.v.status='draft'
            self.v.ledger_entries=[dict(ledger_name='Buyer',is_debit=kind=='Payment',amount=68.25,bill_ref='CN-1'),
                                   dict(ledger_name='Bank',is_debit=kind!='Payment',amount=68.25)]
            self.doc.declared_side='our_payment_voucher' if kind=='Payment' else 'our_receipt_voucher'
            # The issuer of our own voucher is us; extraction can put either name in either slot.
            self.doc.extracted_data=dict(vendor_name='Company A',vendor_address='Ours',buyer_name='Buyer',buyer_address='Theirs')
            self.session.commit()
        for kind in ('Payment','Receipt'):
            reset(kind)
            self.assertEqual(settlement_party(self.doc,self.client),('Buyer','Theirs'))
            await refresh()
            self.assertEqual((self.v.party_name,self.v.party_address,self.v.bill_ref),('Buyer','Theirs','CN-1'))
            await refresh()
        self.assertEqual(self.session.query(AuditLog).filter_by(action='settlement_party_corrected').count(),2)
        # A party a person chose, disagreeing rows and submitted entries are never rewritten.
        reset('Payment','Someone Else'); await refresh(); self.assertEqual(self.v.party_name,'Someone Else')
        reset('Payment'); self.v.ledger_entries=[{**self.v.ledger_entries[0],'ledger_name':'Third'},self.v.ledger_entries[1]]
        await refresh(); self.assertEqual(self.v.party_name,'Company A')
        reset('Payment'); self.v.status='pending_approval'; await refresh(); self.assertEqual(self.v.party_name,'Company A')
        for kind,credit_kind in (('Payment','Credit Note'),('Receipt','Debit Note')):
            reset(kind)
            credit=Voucher(id='credit-'+kind,tenant_id='tenant-a',client_id='company-a',voucher_type=credit_kind,bill_ref='CN-1',
                reference_invoice='INV-1',voucher_date=date(2026,5,18),party_name='Buyer',amount=68.25,currency='AED',
                status='draft',created_by='x')
            self.session.add(credit); self.session.commit()
            with self.assertRaises(HTTPException) as caught: await refresh()
            self.assertIn('Waiting for CN-1',caught.exception.detail)
            self.assertEqual((self.v.party_name,self.v.bill_ref),('Buyer','CN-1'))
            credit.status='posted_to_tally'; credit.tally_verified_at=datetime(2026,5,19); self.session.commit()
            await refresh()
            self.assertEqual((self.v.bill_ref,self.v.ledger_entries[0]['bill_ref']),('INV-1','INV-1'))
            self.assertNotIn('bill_ref',self.v.ledger_entries[1])
            await refresh(); self.assertEqual(self.v.bill_ref,'INV-1')
            self.session.delete(credit); self.session.commit()

    async def test_direct_sale_names_only_its_own_unposted_purchases(self):
        from app.services.accounting_pipeline import purchases_to_post
        self.v.voucher_type='Sales'; self.v.stock_items=[dict(name='Reel')]
        def buy(pk,**change):
            self.session.add(Voucher(**{**dict(id=pk,tenant_id='tenant-a',client_id='company-a',voucher_type='Purchase',
                bill_ref=pk,voucher_date=date(2026,5,18),party_name='S',amount=1,currency='AED',status='draft',
                created_by='x',stock_items=[dict(name='reel')]),**change}))
        buy('PI-1'); buy('late',voucher_date=date(2026,6,1)); buy('other',stock_items=[dict(name='Kit')])
        buy('foreign',client_id='company-b'); buy('gone',status='rejected')
        self.session.commit()
        self.assertEqual(await purchases_to_post(self.db,self.v),['PI-1'])

    async def test_return_waits_for_its_own_original_to_be_verified(self):
        from datetime import datetime
        from app.services.accounting_pipeline import check_return_original
        sale=Voucher(id='sold',tenant_id='tenant-a',client_id='company-a',voucher_type='Sales',bill_ref='SI-1',
            voucher_date=date(2026,5,18),party_name='Buyer',amount=50,currency='AED',status='draft',created_by='x')
        self.session.add(sale)
        self.v.voucher_type='Credit Note'; self.v.party_name='Buyer'; self.v.reference_invoice='si-1'
        self.session.commit()
        for status in ('draft','approved','posted_to_tally'):
            sale.status=status; self.session.commit()
            with self.assertRaises(HTTPException) as caught:
                await check_return_original(self.db,self.v)
            self.assertIn('Waiting for SI-1',caught.exception.detail)
            self.assertEqual(issue_state(caught.exception.detail),'waiting_for_documents')
            self.assertEqual(caught.exception.review_issues[0]['code'],'posting_dependency')
        sale.tally_verified_at=datetime(2026,5,19); self.session.commit()
        await check_return_original(self.db,self.v)
        # Another company's or party's invoice never explains this wait.
        sale.tally_verified_at=None
        for field,value in (('client_id','company-b'),('tenant_id','tenant-b'),('party_name','Other'),('status','rejected')):
            old=getattr(sale,field); setattr(sale,field,value); self.session.commit()
            await check_return_original(self.db,self.v)
            setattr(sale,field,old)
        self.session.commit()
        self.v.voucher_type='Purchase'
        await check_return_original(self.db,self.v)

    async def test_stock_approval_waits_for_verified_receipts_and_replays_safely(self):
        from app.api.v1.accounting_review import approve_batch
        body=await self.stock_batch()
        with patch('app.api.v1.accounting_review.validate_proposal',new=AsyncMock()):
            result=await approve_batch(self.client.id,body,self.db,self.user)
            await approve_batch(self.client.id,body,self.db,self.user)
        self.assertEqual([r['document_id'] for r in result['results']],['source','sale'])
        self.assertEqual(self.session.query(AccountingJob).filter_by(action='post').count(),2)
        purchase,delivery=[self.session.get(AccountingJob,r['job_id']) for r in result['results']]
        self.assertEqual(self.session.get(Voucher,'outgoing').purchase_jobs,[purchase.id])
        with patch.object(jobs,'AsyncSessionLocal',self.factory),patch(
            'app.services.accounting_pipeline.validate_proposal',new=AsyncMock()),patch(
            'app.services.accounting_pipeline.verify_supporting_snapshot',new=AsyncMock()),patch(
            'app.api.v1.vouchers.post_voucher_to_tally',new=AsyncMock(return_value={'verified':True})) as send:
            self.assertEqual((await jobs.execute_job(delivery))['state'],'retry')
            purchase.state='needs_attention'
            await self.db.commit()
            await self.assert_http(409,jobs.execute_job(delivery))
            purchase.state='done'
            self.v.status='posted_to_tally'
            await self.db.commit()
            await self.assert_http(409,jobs.execute_job(delivery))
            send.assert_not_awaited()
            self.v.tally_verified_at=datetime.utcnow()
            self.v.tally_verification={'verified':True,'checks':{'stock_moved_once':True,'all_native_notes_verified':True}}
            self.v.tally_linked_posting={'verified':True,'company_guid':'other'}
            await self.db.commit()
            await self.assert_http(409,jobs.execute_job(delivery))
            self.v.tally_linked_posting={'verified':True,'company_guid':'guid-a'}
            purchase.state='cancelled'
            await self.db.commit()
            await self.assert_http(409,jobs.execute_job(delivery))
            purchase.state='done'
            await self.db.commit()
            self.assertEqual((await jobs.execute_job(delivery))['state'],'done')
            send.assert_awaited_once()

    async def test_stock_group_rejects_missing_purchase_and_stale_sale_atomically(self):
        from app.api.v1.accounting_review import approve_batch
        body=await self.stock_batch()
        purchase=body.items.pop()
        await self.assert_http(409,approve_batch(self.client.id,body,self.db,self.user))
        body.items.append(purchase)
        body.items[0].fingerprint='0'*64
        with patch('app.api.v1.accounting_review.validate_proposal',new=AsyncMock()):
            await self.assert_http(409,approve_batch(self.client.id,body,self.db,self.user))
        await self.db.rollback()
        self.assertEqual(self.session.query(AccountingJob).filter_by(action='post').count(),0)
        self.assertEqual(self.v.status,'draft')

    async def test_stock_projection_is_cumulative_and_date_location_batch_and_unit_specific(self):
        from app.services.stock_sequence import purchase_dependencies
        await self.stock_batch()
        line=dict(day='20260522',key=['Box','East','Primary Batch','Pcs'],quantity='6',available='1')
        for change in [dict(day='20260519'),dict(key=['Box','West','Primary Batch','Pcs']),
                       dict(key=['Box','East','Lot A','Pcs']),dict(key=['Box','East','Primary Batch','Pack'])]:
            with self.assertRaises(HTTPException):
                purchase_dependencies([self.v],{'sale':[{**line,**change}]})
        with self.assertRaises(HTTPException):
            purchase_dependencies([self.v],{'a':[line],'b':[line]})
        self.assertEqual(purchase_dependencies([self.v],{'a':[line],'b':[{**line,'quantity':'5'}]}),
                         {'a':{self.v.id},'b':{self.v.id}})

    async def test_offline_posting_waits_without_sending(self):
        self.client.connector_id='offline-connector'; self.session.commit()
        job=await self.post_job()
        with patch.object(jobs,'AsyncSessionLocal',self.factory),patch(
            'app.core.tally_tunnel.tunnel_manager.is_connected',return_value=False),patch(
            'app.api.v1.vouchers.post_voucher_to_tally',new=AsyncMock()) as send:
            result=await jobs.execute_job(job)
        self.assertEqual(result['state'],'retry'); send.assert_not_awaited()

    async def test_uncertain_posting_uses_existing_recovery_and_not_new_creation(self):
        self.v.tally_voucher_id='17'; self.session.commit()
        job=await self.post_job('verification_failed')
        with patch.object(jobs,'AsyncSessionLocal',self.factory),patch(
            'app.api.v1.vouchers.post_voucher_to_tally',new=AsyncMock(return_value={'verified':True})) as send:
            result=await jobs.execute_job(job)
        self.assertTrue(send.await_args.args[4]); self.assertEqual(result['state'],'done')
        self.assertTrue(result['verified'])

    async def test_missing_native_identity_recovers_only_a_unique_full_readback(self):
        job=await self.post_job('verification_failed')
        matches=[{'master_id':'17','date':'20260520','ours':False}]
        with patch.object(jobs,'AsyncSessionLocal',self.factory),patch(
            'app.services.native_duplicates.find_native_duplicates',new=AsyncMock(return_value=matches)),patch(
            'app.api.v1.vouchers._verify_tally_voucher',new=AsyncMock(return_value={'verified':True})),patch(
            'app.api.v1.vouchers.post_voucher_to_tally',new=AsyncMock(return_value={'verified':True})) as recover:
            result=await jobs.execute_job(job)
        self.assertEqual(result['state'],'done')
        self.assertTrue(recover.await_args.args[4])
        self.session.expire_all(); self.assertEqual(self.v.tally_voucher_id,'17')

    async def test_ambiguous_native_identity_never_reaches_an_import(self):
        job=await self.post_job('verification_failed')
        for matches,proof in (([],True),([{'master_id':'17','date':'20260520'}],False),
            ([{'master_id':'17','date':'20260520'},{'master_id':'18','date':'20260520'}],True)):
            with self.subTest(matches=matches,proof=proof),patch.object(jobs,'AsyncSessionLocal',self.factory),patch(
                'app.services.native_duplicates.find_native_duplicates',new=AsyncMock(return_value=matches)),patch(
                'app.api.v1.vouchers._verify_tally_voucher',new=AsyncMock(return_value={'verified':proof})),patch(
                'app.api.v1.vouchers.post_voucher_to_tally',new=AsyncMock()) as send:
                await self.assert_http(409,jobs.execute_job(job)); send.assert_not_awaited()

    async def test_worker_rechecks_role_and_account_activation(self):
        job=await self.post_job()
        self.user.is_active=False; self.session.commit()
        with patch.object(jobs,'AsyncSessionLocal',self.factory):
            await self.assert_http(403,jobs.execute_job(job))
        self.user.is_active=True; self.user.role='ca_staff'; self.session.commit()
        with patch.object(jobs,'AsyncSessionLocal',self.factory):
            await self.assert_http(403,jobs.execute_job(job))

    async def test_interrupted_recent_attempt_waits_for_safe_recovery(self):
        job=await self.post_job('posting_to_tally')
        self.v.tally_post_started_at=datetime.utcnow(); self.session.commit()
        with patch.object(jobs,'AsyncSessionLocal',self.factory),patch(
            'app.api.v1.vouchers.post_voucher_to_tally',new=AsyncMock()) as send:
            result=await jobs.execute_job(job)
        self.assertEqual(result['state'],'retry'); send.assert_not_awaited()

    async def test_worker_shutdown_cancels_operation_and_leaves_lease_for_restart(self):
        started=asyncio.Event(); stopped=asyncio.Event()
        async def running(job):
            started.set()
            try: await asyncio.Event().wait()
            finally: stopped.set()
        job=SimpleNamespace(id='interrupted',action='post')
        with patch.object(jobs,'claim_job',new=AsyncMock(return_value=job)),patch.object(
            jobs,'run_owned_job',new=running),patch.object(jobs,'finish',new=AsyncMock()) as finish:
            task=asyncio.create_task(jobs.work_once()); await asyncio.wait_for(started.wait(),2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError): await task
        self.assertTrue(stopped.is_set()); finish.assert_not_awaited()

    async def test_temporary_extraction_errors_retry_but_stop_after_five_attempts(self):
        self.doc.status='uploaded'; self.session.commit()
        job=SimpleNamespace(id='extraction',action='extract',target_id=self.doc.id,tenant_id=self.doc.tenant_id,
            client_id=self.client.id,actor_id=self.user.id,attempts=1)
        async def provider_unavailable(doc_id):
            async with self.factory() as db:
                doc=(await db.execute(select(Document).where(Document.id==doc_id))).scalar_one()
                doc.status='failed'; doc.extracted_data={'error_type':'RateLimitError'}; await db.commit()
        with patch.object(jobs,'AsyncSessionLocal',self.factory),patch(
            'app.api.v1.documents._run_extraction',new=provider_unavailable):
            await self.assert_http(503,jobs.execute_job(job))
            job.attempts=5
            await self.assert_http(422,jobs.execute_job(job))

    async def test_withdraw_and_reapprove_during_preflight_cannot_send_an_old_revision(self):
        from app.api.v1.vouchers import post_voucher_to_tally
        await self.approve()
        async def changed_revision(*args,**kwargs):
            async with self.factory() as db:
                row=(await db.execute(select(Voucher).where(Voucher.id==self.v.id))).scalar_one()
                row.updated_at=datetime.utcnow()+timedelta(seconds=1)
                row.status='approved'; await db.commit()
        with patch('app.services.invoice_party_setup.ensure_invoice_party',new=changed_revision),patch(
            'app.services.voucher_ledger_setup.ensure_approved_invoice_ledgers',new=AsyncMock()),patch(
            'app.api.v1.vouchers._post_to_tally_sync',new=AsyncMock()) as send:
            await self.assert_http(409,post_voucher_to_tally(self.v.id,self.client.tally_company,'localhost',9000,False,self.db,self.user))
        send.assert_not_awaited()

    async def test_existing_posted_status_without_readback_is_not_success(self):
        self.v.status='synced_to_tally'; self.v.tally_verified_at=None
        self.review.state='posted'
        self.assertEqual(public_state(self.doc,self.v,self.review,[]),'needs_attention')
        self.v.tally_verified_at=datetime.utcnow()
        self.assertEqual(public_state(self.doc,self.v,self.review,[]),'posted')

    async def test_prepare_recovers_legacy_processing_but_does_not_duplicate_active_extraction(self):
        self.doc.status='processing'; self.session.commit()
        await prepare_company(self.client.id,self.db,self.user)
        await prepare_company(self.client.id,self.db,self.user)
        work=self.session.execute(select(AccountingJob).where(AccountingJob.action=='extract')).scalars().all()
        self.assertEqual(len(work),1)

    def test_postgres_claim_uses_skip_locked_and_waiting_has_explicit_evidence_reason(self):
        sql=str(jobs.claim_statement(datetime.utcnow()).compile(dialect=dialect()))
        self.assertIn('FOR UPDATE SKIP LOCKED',sql)
        self.assertEqual(issue_state('Source delivery notes are missing for DN1'),'waiting_for_documents')
        self.assertEqual(issue_state('Ledger has a conflicting group'),'needs_attention')


    async def test_extraction_is_claimable_while_tally_discovery_is_running(self):
        now = datetime.utcnow()
        discovery = AccountingJob(id="discovery", tenant_id=self.user.tenant_id,
            client_id=self.client.id, actor_id=self.user.id, action="master_discovery",
            target_id=self.client.id, request_key="discover-new", state="running",
            attempts=1, lease_until=now + timedelta(minutes=10), available_at=now)
        extraction = AccountingJob(id="extraction", tenant_id=self.user.tenant_id,
            client_id=self.client.id, actor_id=self.user.id, action="extract",
            target_id=self.doc.id, request_key="extract-new", state="queued",
            attempts=0, available_at=now)
        preparation = AccountingJob(id="preparation", tenant_id=self.user.tenant_id,
            client_id=self.client.id, actor_id=self.user.id, action="prepare",
            target_id=self.doc.id, request_key="prepare-new", state="queued",
            attempts=0, available_at=now)
        self.session.add_all([discovery, extraction, preparation]); self.session.commit()
        claimed = (await self.db.execute(jobs.claim_statement(now))).scalar_one_or_none()
        self.assertEqual(claimed.id, extraction.id)
        extraction.state = "running"; extraction.lease_until = now + timedelta(minutes=10)
        self.session.commit()
        self.assertIsNone((await self.db.execute(jobs.claim_statement(now))).scalar_one_or_none())
        discovery.state = "done"; self.session.commit()
        self.assertIsNone((await self.db.execute(jobs.claim_statement(now))).scalar_one_or_none())
        extraction.state = "done"; self.session.commit()
        self.assertEqual((await self.db.execute(jobs.claim_statement(now))).scalar_one().id, preparation.id)


    async def test_missing_stock_draft_rebuild_is_atomic_idempotent_and_review_safe(self):
        from app.services.accounting_pipeline import _refresh_missing_stock_draft
        from app.models.audit_log import AuditLog
        from app.services.ai_extraction_service import suggest_voucher_entries
        self.doc.declared_side = 'our_sales_invoice'
        self.doc.extracted_data = dict(document_type='sales_invoice', invoice_subtype='item_invoice',
            vendor_name='Company A', buyer_name='External Customer', subtotal=300, total_amount=315,
            vat_amount=15, vat_rate=5, line_items=[
                dict(description='Repair kit', unit='Set', quantity=1, unit_price=100, amount=100),
                dict(description='Installation labour', unit='Job', quantity=1, unit_price=200, amount=200)])
        self.v.voucher_type = 'Sales'; self.v.invoice_subtype = 'item_invoice'
        self.v.amount = 315; self.v.party_name = 'External Customer'; self.v.bill_ref = 'INV1'
        self.db.add(AuditLog(entity_type='voucher', entity_id=self.v.id, action='created_from_document',
            client_id=self.client.id, tenant_id=self.client.tenant_id))
        self.session.commit()
        async def rebuild(doc_id, db, user):
            suggested = suggest_voucher_entries(self.doc.extracted_data, 'Company A')
            replacement = Voucher(id='replacement-' + str(create.await_count), document_id=self.doc.id, tenant_id=self.client.tenant_id,
                client_id=self.client.id, voucher_type='Sales', invoice_subtype='item_invoice',
                stock_items=suggested['stock_items'], ledger_entries=suggested['entries'],
                amount=315, party_name=self.v.party_name, bill_ref=self.v.bill_ref, status='draft',
                voucher_date=self.v.voucher_date)
            db.add(replacement); await db.flush()
            return {'voucher_id': replacement.id}
        with patch('app.api.v1.documents.prepare_document_voucher', new=AsyncMock(side_effect=rebuild)) as create, patch(
                'app.services.accounting_pipeline.validate_proposal', new=AsyncMock()) as validate:
            # Every protected state leaves the original untouched.
            for obj, field, value in [(self.review, 'reviewed_by', 'reviewer'), (self.v, 'status', 'pending_approval'),
                                     (self.v, 'tally_voucher_id', 'posted'), (self.doc, 'corrections', {'subtotal': 300})]:
                old = getattr(obj, field); setattr(obj, field, value); self.session.commit()
                self.assertIsNone(await _refresh_missing_stock_draft(self.db, self.doc, self.v, self.client, self.user))
                setattr(obj, field, old); self.session.commit()
            create.assert_not_awaited()
            validate.side_effect = HTTPException(422, 'Missing stock master')
            with self.assertRaises(HTTPException):
                await _refresh_missing_stock_draft(self.db, self.doc, self.v, self.client, self.user)
            self.assertEqual(self.session.get(Voucher, 'proposal').status, 'draft')
            self.assertEqual(self.session.query(Voucher).filter(Voucher.id != 'proposal').count(), 0)
            validate.side_effect = None
            replacement = await _refresh_missing_stock_draft(self.db, self.doc, self.v, self.client, self.user)
            self.assertEqual(self.v.status, 'rejected')
            self.assertEqual(len(replacement.stock_items), 1)
            self.assertIsNone(await _refresh_missing_stock_draft(self.db, self.doc, replacement, self.client, self.user))
            self.assertEqual(self.session.query(Voucher).filter_by(status='draft').count(), 1)


    async def test_service_income_rebuild_keeps_amounts_and_protects_reviewed_drafts(self):
        from app.services.accounting_pipeline import _refresh_service_income_draft as refresh
        from app.models.audit_log import AuditLog
        from app.services.ai_extraction_service import suggest_voucher_entries
        self.client.tally_setup = dict(company_guid='g', catalog=dict(company_guid='g', company=self.client.tally_company,
            ledger_names=['Cash'], ledger_groups={'cash': 'Cash-in-Hand'}))
        self.doc.declared_side = 'our_sales_invoice'
        self.doc.extracted_data = data = dict(document_type='sales_invoice', invoice_subtype='item_invoice',
            vendor_name='Company A', buyer_name='External Customer', subtotal=300, total_amount=315,
            vat_amount=15, vat_rate=5, line_items=[
                dict(description='Repair kit', unit='Set', quantity=1, unit_price=100, amount=100),
                dict(description='Installation labour', unit='Job', quantity=1, unit_price=200, amount=200)])
        old = suggest_voucher_entries(data, 'Company A')
        self.v.voucher_type = 'Sales'; self.v.invoice_subtype = 'item_invoice'; self.v.amount = 315; self.v.tax_amount = 15
        self.v.party_name = 'External Customer'; self.v.bill_ref = 'INV1'
        self.v.stock_items = old['stock_items']; self.v.ledger_entries = old['entries']
        self.v.delivery_notes = [dict(delivery_note_no='DN-1')]
        self.db.add(AuditLog(entity_type='voucher', entity_id=self.v.id, action='created_from_document',
            client_id=self.client.id, tenant_id=self.client.tenant_id))
        self.session.commit()
        total = [315]
        async def rebuild(doc_id, db, user):
            new = suggest_voucher_entries({**data, 'service_income_ledger': 'Service Revenue'}, 'Company A')
            row = Voucher(id='split-' + str(create.await_count), document_id=self.doc.id, tenant_id=self.client.tenant_id,
                client_id=self.client.id, voucher_type='Sales', invoice_subtype='item_invoice', stock_items=new['stock_items'],
                ledger_entries=new['entries'], amount=total[0], tax_amount=15, party_name=self.v.party_name,
                bill_ref=self.v.bill_ref, status='draft', voucher_date=self.v.voucher_date)
            db.add(row); await db.flush()
            return {'voucher_id': row.id}
        with patch('app.api.v1.documents.prepare_document_voucher', new=AsyncMock(side_effect=rebuild)) as create:
            for obj, field, value in [(self.review, 'reviewed_by', 'reviewer'), (self.v, 'status', 'pending_approval'),
                                     (self.v, 'approved_entries', old['entries']), (self.v, 'tally_voucher_id', 'posted'),
                                     (self.doc, 'corrections', {'subtotal': 300})]:
                before = getattr(obj, field); setattr(obj, field, value); self.session.commit()
                self.assertIsNone(await refresh(self.db, self.doc, self.v, self.client, self.user), field)
                setattr(obj, field, before); self.session.commit()
            create.assert_not_awaited()
            total[0] = 999
            with self.assertRaises(HTTPException):
                await refresh(self.db, self.doc, self.v, self.client, self.user)
            self.assertEqual(self.session.get(Voucher, 'proposal').status, 'draft')
            total[0] = 315
            replacement = await refresh(self.db, self.doc, self.v, self.client, self.user)
            self.assertEqual(self.v.status, 'rejected')
            self.assertEqual({e['ledger_name']: e['amount'] for e in replacement.ledger_entries if not e['is_debit']},
                             {'Sales Account': 100, 'Service Revenue': 200, 'Output VAT 5%': 15})
            self.assertIsNone(await refresh(self.db, self.doc, replacement, self.client, self.user))

    async def test_mixed_discounted_invoice_passes_real_source_validation_and_approval(self):
        from app.services.ai_extraction_service import suggest_voucher_entries
        from app.services.accounting_pipeline import validate_proposal
        from app.api.v1.vouchers import record_voucher_approval, VoucherApproveRequest
        self.client.trn = '100000000000001'
        self.doc.declared_side = 'our_sales_invoice'
        self.doc.extracted_data = dict(document_type='sales_invoice', document_number='MIX-1',
            document_date='2026-05-20', invoice_subtype='item_invoice', expense_type='service',
            source_text='Company A\nTRN: 100000000000001\nBill to: External Customer\nTRN: 100000000000002',
            vendor_name='Company A', buyer_name='External Customer', subtotal=350, total_amount=367.5,
            vat_amount=17.5, vat_rate=5, line_items=[
                dict(description='Parts', quantity=1, unit='Set', unit_price=160, discount_amount=10, amount=150),
                dict(description='Installation labour', quantity=1, unit='Job', unit_price=200, amount=200)])
        proposal = suggest_voucher_entries(self.doc.extracted_data, 'Company A')
        self.v.voucher_type = 'Sales'; self.v.invoice_subtype = 'item_invoice'
        self.v.stock_items = proposal['stock_items']; self.v.ledger_entries = proposal['entries']
        self.v.amount = 367.5; self.v.tax_amount = 17.5; self.v.party_name = 'External Customer'
        self.v.bill_ref = 'MIX-1'; self.v.status = 'pending_approval'
        await self.db.flush()
        await validate_proposal(self.db, self.doc, self.v, self.client, live=False)
        result = await record_voucher_approval(self.v.id, VoucherApproveRequest(), self.db, self.user)
        self.assertEqual(result['status'], 'approved')
        self.assertEqual(len(self.v.stock_items), 1)
        self.assertEqual(self.v.approved_entries, proposal['entries'])
        self.assertIsNotNone(self.v.approved_at)
