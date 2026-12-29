"""Opt-in PostgreSQL concurrency checks, in a new disposable schema only.

Set CLEARBOOK_TEST_POSTGRES_URL to an isolated test database. CI supplies its
own PostgreSQL service. This suite never truncates or modifies existing tables.
"""
import asyncio
import os
import unittest
import uuid
from datetime import datetime,timedelta,date
from types import SimpleNamespace
from unittest.mock import patch
from sqlalchemy import select,func,update
from sqlalchemy.schema import CreateSchema,DropSchema
from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
from app.core.database import Base
from app.models.accounting_work import AccountingJob
from app.models.client import Client
from app.models.document import Document
from app.models.voucher import Voucher
from app.services import accounting_jobs as jobs
from app.services.accounting_pipeline import set_review
from app.api.v1.accounting_review import review_queue

TEST_URL=os.environ.get('CLEARBOOK_TEST_POSTGRES_URL')

@unittest.skipUnless(TEST_URL,'Requires an explicitly configured isolated PostgreSQL test database')
class PostgreSQLQueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_independent_benchmark_read_only_capture(self):
        from app.models.audit_log import AuditLog
        from app.services.benchmark_provenance import extraction_digest, proposal_digest
        from scripts.benchmark_capture import capture
        from scripts.benchmark_schema import Scope
        scope = Scope(version=1,tenant="t",company="one",catalog="cold",dataset="blind",
                      sources=[dict(sha256="a"*64,layout="scan")])
        async with self.sessions() as db:
            for company,tenant in [("one","t"),("two","t"),("other","b")]:
                db.add(Client(id=company,tenant_id=tenant,name="Example"))
                await db.flush()
                d=Document(id=company,tenant_id=tenant,client_id=company,file_name="a.pdf",
                    status="extracted",content_hash="a"*64,document_type="purchase_invoice",
                    extracted_data={"document_type":"purchase_invoice","document_number":company})
                db.add(d)
                db.add(AuditLog(entity_type="document",entity_id=company,tenant_id=tenant,client_id=company,
                    action="extraction_complete",details={"extraction_digest_v1":extraction_digest(d),
                                                          "extraction_release":"test"}))
            await db.commit()
        async def read(stage):
            result=await capture(scope,stage,"test","test",self.sessions)
            self.assertEqual(len(result.documents),1)
            return result.documents[0]
        self.assertEqual((await read("first_pass")).fields["document_number"],"one")
        with self.assertRaises(ValueError):
            await capture(scope.model_copy(update={"tenant":"b"}),"current","test","test",self.sessions)
        async with self.sessions() as db:
            d=await db.get(Document,"one")
            d.extracted_data={**d.extracted_data,"document_number":"changed"}
            v=Voucher(id="v",tenant_id="t",client_id="one",document_id="one",voucher_type="Purchase",
                      currency="CAD",voucher_date=date(2025,5,1),amount=42,
                      ledger_entries=[dict(ledger_name=name,amount=42,is_debit=side)
                                      for name,side in [("Supplies",True),("Payable",False)]])
            db.add(v)
            db.add(AuditLog(entity_type="voucher",entity_id="v",tenant_id="t",client_id="one",
                action="created_from_document",details={"proposal_digest_v1":proposal_digest(v),
                                                        "proposal_release":"test"}))
            await db.commit()
        self.assertEqual((await read("first_pass")).exclusions,["no_original_proof"])
        current=await read("current")
        self.assertEqual(current.fields["document_number"],"changed")
        self.assertEqual(len(current.original),1)
        self.assertFalse(current.verified)
        async with self.sessions() as db:
            v=await db.get(Voucher,"v")
            v.currency="USD"
            await db.commit()
        self.assertEqual((await read("current")).unproven_proposals,1)

    async def asyncSetUp(self):
        self.schema='clearbook_queue_test_'+uuid.uuid4().hex
        self.engine=create_async_engine(TEST_URL,execution_options={'schema_translate_map':{None:self.schema}})
        async with self.engine.begin() as connection:
            await connection.execute(CreateSchema(self.schema))
            await connection.run_sync(Base.metadata.create_all)
        self.sessions=async_sessionmaker(self.engine,expire_on_commit=False)
        self.patch_sessions=patch.object(jobs,'AsyncSessionLocal',self.sessions); self.patch_sessions.start()
        self.patch_engine=patch.object(jobs,'engine',self.engine); self.patch_engine.start()

    async def asyncTearDown(self):
        self.patch_sessions.stop(); self.patch_engine.stop()
        # The schema name is generated here, never read from configuration.
        assert self.schema.startswith('clearbook_queue_test_') and len(self.schema)==53
        async with self.engine.begin() as connection:
            await connection.execute(DropSchema(self.schema,cascade=True))
        await self.engine.dispose()

    async def test_reconnecting_tally_keeps_entries_ready(self):
        from app.api.v1 import tally_ws
        from app.core.tally_tunnel import tunnel_manager
        from app.models.accounting_work import AccountingReview
        from app.services.decision_jobs import reconnected
        catalog=dict(company='Company',company_guid='g',connector_id='pc',ledger_groups={'rent':'Indirect Expenses'})
        async with self.sessions() as db:
            client=Client(id='c',tenant_id='t',name='Company',connector_id='pc',tally_company='Company',
                          tally_setup=dict(company='Company',company_guid='g',catalog=catalog))
            doc=Document(id='d',tenant_id='t',client_id='c',file_name='rent.pdf',status='voucher_created',
                         extracted_data={'document_type':'purchase_invoice'})
            voucher=Voucher(id='v',tenant_id='t',client_id='c',document_id='d',voucher_type='Purchase',status='draft',
                            voucher_date=date(2026,5,4),amount=3150,ledger_entries=[])
            db.add_all([client,doc,voucher]); await db.commit()
            await set_review(db,doc,'ready_for_review',[],voucher,client)
        user=SimpleNamespace(role='ca_admin',tenant_id='t',id='u',email='u@example.com')
        async def queue():
            async with self.sessions() as db:
                page=await review_queue('c',0,50,db,user,'all')
                return page['items'][0]['state'],page['counts']
        self.assertEqual(await queue(),('ready_for_review',{'ready_for_review':1,'all':1}))
        with patch.object(tally_ws,'AsyncSessionLocal',self.sessions), \
                patch.object(tunnel_manager,'company_open',return_value=True):
            for status in ('checking','connected','offline','connected'):
                await tally_ws._set_connector_status('pc',status)
                await reconnected(self.sessions,'t','pc')
        async with self.sessions() as db:
            client=await db.get(Client,'c')
            self.assertEqual(client.tally_connector_status,'connected')
            self.assertTrue(client.tally_setup['refresh_requested'])
            # A catalog read reloads the row, then adds what Tally now holds.
            await db.refresh(client,with_for_update=True)
            client.tally_setup={'company':'Company','company_guid':'g','checked_at':'2',
                'catalog':{**catalog,'ledger_groups':{'rent':'Indirect Expenses','owner':'Capital Account'}}}
            client.tally_last_sync=datetime.utcnow()
            await db.commit()
        self.assertEqual(await queue(),('ready_for_review',{'ready_for_review':1,'all':1}))
        async with self.sessions() as db:
            client=await db.get(Client,'c')
            client.tally_setup={**client.tally_setup,'catalog':{**catalog,'ledger_groups':{}}}
            await db.commit()
        self.assertEqual((await queue())[0],'needs_attention')

    async def test_trial_http_access(self):
        from app.core.database import get_db
        from app.core.config import settings
        from app.main import app
        from app.models.subscription import Subscription
        from app.services import signup
        from httpx import ASGITransport, AsyncClient
        from app.services import turnstile
        from unittest.mock import AsyncMock
        async def sessions():
            async with self.sessions() as db:
                yield db
                await db.commit()
        app.dependency_overrides[get_db]=sessions
        self.addCleanup(app.dependency_overrides.pop,get_db)
        self.enterContext(patch.object(signup,"enabled"))
        self.enterContext(patch.object(signup,"email_ready",return_value=True))
        self.enterContext(patch.object(settings,"SIGNUP_TURNSTILE_SECRET","test-only"))
        self.enterContext(patch.object(settings,"SIGNUP_HOSTNAME","www.jaxforfin.com"))
        self.enterContext(patch.object(signup,"throttle",new=AsyncMock()))
        self.enterContext(patch.object(signup,"send_email",new=AsyncMock()))
        self.enterContext(patch.object(signup.secrets,"randbelow",return_value=12345))
        captcha=self.enterContext(patch.object(turnstile.httpx,"AsyncClient"))
        captcha.return_value.__aenter__.return_value.post=AsyncMock()
        captcha.return_value.__aenter__.return_value.post.return_value=SimpleNamespace(
            raise_for_status=lambda:None,json=lambda:dict(success=True,hostname=settings.SIGNUP_HOSTNAME,action="signup"))
        async with AsyncClient(transport=ASGITransport(app=app),base_url="http://test/api/v1/") as http:
            email="team@example.org"
            start=await http.post("auth/trial",json=dict(email=email,captcha="fake"))
            self.assertEqual(start.status_code,200,start.text)
            profile=dict(email=email,code="012345",firm="Test Company",country="India",name="Test Owner",
                         mobile="+919876543210",accepted=True,terms_version="2",password="Example password 123")
            response=await http.post("auth/trial/verify",json=profile)
            self.assertEqual(response.status_code,201)
            token=response.json()
            self.assertEqual(token["role"],"ca_admin")
            http.headers["Authorization"]="Bearer "+token["access_token"]
            self.assertEqual((await http.get("subscription")).json()["documents"],25)
            self.assertEqual((await http.get("admin/subscriptions")).status_code,403)
            self.assertEqual((await http.post("clients/",json={"name":"Company"})).status_code,201)
            self.assertEqual((await http.post("clients/",json={"name":"Another"})).status_code,402)
            async with self.sessions() as db:
                sub=await db.get(Subscription,token["tenant_id"])
                sub.end=datetime.utcnow()-timedelta(minutes=1)
                await db.commit()
            login=await http.post("auth/login",json=dict(email=email,password=profile["password"]))
            self.assertEqual(login.status_code,200)
            self.assertEqual((await http.get("clients/")).status_code,200)
            self.assertEqual((await http.get("documents/")).status_code,200)
            self.assertEqual((await http.get("vouchers/")).status_code,200)
            self.assertEqual((await http.get("reports/stock")).status_code,402)
            self.assertEqual((await http.post("subscription/upgrade")).status_code,200)

    async def test_verified_firm_access_and_reporting(self):
        from app.models.subscription import Challenge, Notice, Subscription
        from app.models.user import User
        from app.services import signup
        from app.services.trial_notices import schedule
        from app.api.v1.subscriptions import firms, current
        from app.services.subscriptions import guard_request
        email = "owner@example.org"
        async with self.sessions() as db:
            db.add(Challenge(email=email, digest=signup.digest(email+":012345"),issued=datetime.utcnow()))
            await db.commit()
            with patch.object(signup, "enabled"):
                owner = await signup.finish(db, signup.Finish(email=email, code="012345", firm="Example",
                    name="Tenant Owner", mobile="+971500000000", country="UAE", password="valid PASSWORD123", accepted=True,terms_version="2"))
            sub = await db.get(Subscription, owner.tenant_id)
            sub.end = datetime.utcnow()+timedelta(hours=12)
            await db.commit()
            await schedule(db,datetime.utcnow())
            await schedule(db,datetime.utcnow())
            self.assertEqual((await db.execute(select(Notice.kind))).scalars().all(),["final day"])
            self.assertEqual((await firms(0,db,SimpleNamespace()))["metrics"]["active"],1)
            req=SimpleNamespace(method="GET",url=SimpleNamespace(path="/api/v1/subscription"))
            await guard_request(req,owner,db)
            self.assertEqual((await current(db,owner))["documents"],25)
            self.assertEqual((await db.execute(select(User.id))).scalar_one(),owner.id)

    async def test_simultaneous_trial_capacity(self):
        from app.models.subscription import Subscription
        from app.models.tenant import Tenant
        from app.services.subscriptions import meter, summary
        from fastapi import HTTPException
        async with self.sessions() as db:
            db.add(Tenant(id="firm", name="Test", slug="test"))
            await db.flush()
            db.add(Subscription(tenant_id="firm", owner_id="owner", country="UAE",
                start=datetime.utcnow(), end=datetime.utcnow()+timedelta(days=7),
                firm_key="test", terms_version="2", documents=2, pages=2))
            await db.commit()
        async def reserve(i):
            async with self.sessions() as db:
                try:
                    await meter(db, "firm", str(i), data=b"file", ext="csv")
                    await db.commit()
                    return 1
                except HTTPException as exc:
                    self.assertEqual(exc.status_code, 402)
                    return 0
        results=await asyncio.gather(*(reserve(i) for i in range(8)))
        self.assertEqual(sum(results),2)
        async with self.sessions() as db:
            sub=await db.get(Subscription,"firm")
            self.assertEqual((await summary(db, sub))["pending"],2)

    async def test_parallel_overage_completions(self):
        from app.models.subscription import Subscription, Bill
        from app.models.tenant import Tenant
        from app.services.subscriptions import meter
        now = datetime.utcnow()
        async with self.sessions() as db:
            db.add(Tenant(id="paid", name="Paid", slug="paid"))
            await db.flush()
            db.add(Subscription(tenant_id="paid", owner_id="owner", country="India", plan="pro",
                start=now, end=now+timedelta(days=365), annual_cents=450000,
                firm_key="paid", terms_version="2", documents=2, clients=12))
            await db.flush()
            for i in range(6):
                await meter(db, "paid", str(i), data=b"x", ext="csv")
            await db.commit()

        async def complete(i):
            async with self.sessions() as db:
                await meter(db, "paid", str(i), event="used")
                await db.commit()

        await asyncio.gather(*(complete(i) for i in [0, 1, 2, 3, 4, 5, 5]))
        async with self.sessions() as db:
            line = (await db.execute(select(Bill))).scalar_one()
            self.assertEqual((line.quantity, line.unit_cents), (4, 9))

    async def enqueue(self,key,action='prepare',client_id='company'):
        async with self.sessions() as db:
            job=await jobs.enqueue(db,tenant_id='tenant',client_id=client_id,actor_id='actor',
                action=action,target_id=key,request_key=key)
            await db.commit(); return job

    async def test_concurrent_claims_own_distinct_jobs(self):
        await self.enqueue('first',client_id='company-one'); await self.enqueue('second',client_id='company-two')
        first,second=await asyncio.gather(jobs.claim_job(),jobs.claim_job())
        self.assertNotEqual(first.id,second.id)
        self.assertNotEqual(first.lease_token,second.lease_token)
        self.assertEqual([first.attempts,second.attempts],[1,1])

    async def test_claim_skips_other_work_for_a_company_with_a_live_lease(self):
        await self.enqueue('first'); await self.enqueue('second')
        first=await jobs.claim_job()
        self.assertIsNone(await jobs.claim_job())
        await jobs.finish(first,'done',{})
        self.assertIsNotNone(await jobs.claim_job())

    async def test_duplicate_arrivals_coalesce_under_concurrent_transactions(self):
        async def submit(key):
            async with self.sessions() as db:
                job=await jobs.enqueue(db,tenant_id='tenant',client_id='company',actor_id='actor',
                    action='prepare',target_id='one-source',request_key=key)
                await db.commit(); return job.id
        ids=await asyncio.gather(*(submit(f'event-{i}') for i in range(5)))
        self.assertEqual(len(set(ids)),1)
        async with self.sessions() as db:
            self.assertEqual((await db.execute(select(func.count()).select_from(AccountingJob))).scalar_one(),1)

    async def test_expired_lease_recovers_and_stale_completion_is_fenced(self):
        await self.enqueue('interrupted')
        stale=await jobs.claim_job()
        async with self.sessions() as db:
            await db.execute(update(AccountingJob).where(AccountingJob.id==stale.id)
                .values(lease_until=datetime.utcnow()-timedelta(seconds=1)))
            await db.commit()
        fresh=await jobs.claim_job()
        self.assertEqual(stale.id,fresh.id); self.assertNotEqual(stale.lease_token,fresh.lease_token)
        await jobs.finish(stale,'done',{'stale':True})
        async with self.sessions() as db:
            row=await db.get(AccountingJob,stale.id)
            self.assertEqual(row.state,'running'); self.assertEqual(row.lease_token,fresh.lease_token)
        await jobs.finish(fresh,'done',{'recovered':True})
        async with self.sessions() as db:
            self.assertEqual((await db.get(AccountingJob,fresh.id)).result,{'recovered':True})

    async def test_company_lock_survives_helper_commits(self):
        entered=asyncio.Event(); release=asyncio.Event()
        async def execute(job):
            async with self.sessions() as db: await db.commit()
            entered.set(); await release.wait(); return {'state':'done'}
        job=SimpleNamespace(tenant_id='tenant',client_id='company',target_id='source',action='prepare')
        with patch.object(jobs,'execute_job',new=execute):
            first=asyncio.create_task(jobs.run_owned_job(job))
            try:
                await asyncio.wait_for(entered.wait(),5)
                second=await asyncio.wait_for(jobs.run_owned_job(job),5)
                self.assertEqual(second['state'],'retry')
            finally:
                release.set(); await first

    async def test_review_category_query_runs_against_postgres(self):
        async with self.sessions() as db:
            client=Client(id='company',tenant_id='tenant',name='Company',tally_company='Company',
                tally_setup={'company_guid':'guid'},tally_inventory_mappings={})
            doc=Document(id='source',client_id='company',tenant_id='tenant',file_name='source.pdf',
                status='voucher_created',confidence_score=.95,extracted_data={})
            voucher=Voucher(id='voucher',tenant_id='tenant',client_id='company',document_id='source',
                voucher_type='Journal',voucher_date=date(2026,5,20),amount=100,tax_amount=0,status='draft')
            db.add(client); await db.flush(); db.add(doc); await db.flush(); db.add(voucher); await db.commit()
            await set_review(db,doc,'ready_for_review',voucher=voucher,client=client)
            user=SimpleNamespace(role='ca_admin',tenant_id='tenant')
            result=await review_queue('company',0,50,db,user,state='ready_for_review')
            self.assertEqual(result['total'],1); self.assertEqual(result['counts']['ready_for_review'],1)
            self.assertEqual(result['items'][0]['document_id'],'source')


    async def test_extraction_can_complete_while_company_discovery_waits(self):
        discovery = await self.enqueue('discovery', action='master_discovery')
        claimed = await jobs.claim_job()
        self.assertEqual(claimed.id, discovery.id)
        extraction = await self.enqueue('extraction', action='extract')
        current = await jobs.claim_job()
        self.assertEqual(current.id, extraction.id)
        await self.enqueue('preparation', action='prepare')
        self.assertIsNone(await jobs.claim_job())
        await jobs.finish(current, 'done', {})
        self.assertIsNone(await jobs.claim_job())
        await jobs.finish(claimed, 'done', {})
        self.assertEqual((await jobs.claim_job()).action, 'prepare')

    async def test_discovery_lock_does_not_block_extraction_company_lock(self):
        entered = asyncio.Event()
        release = asyncio.Event()
        async def execute(job):
            if job.action == 'master_discovery':
                entered.set()
                await release.wait()
            return {'state': 'done'}
        discovery = SimpleNamespace(tenant_id='tenant', client_id='company', target_id='company', action='master_discovery')
        extraction = SimpleNamespace(tenant_id='tenant', client_id='company', target_id='source', action='extract')
        with patch.object(jobs, 'execute_job', new=execute):
            first = asyncio.create_task(jobs.run_owned_job(discovery))
            try:
                await asyncio.wait_for(entered.wait(), 5)
                result = await asyncio.wait_for(jobs.run_owned_job(extraction), 5)
                self.assertEqual(result['state'], 'done')
            finally:
                release.set()
                await first

    async def test_last_mile_authority_and_reconnect(self):
        from app.services import posting_controls as pc, tally_queue as queue
        from app.models.user import User
        from app.models.audit_log import AuditLog
        from fastapi import HTTPException
        from unittest.mock import AsyncMock
        from xml.etree.ElementTree import fromstring
        entries = [dict(ledger_name="A", amount=7, is_debit=True),
                   dict(ledger_name="B", amount=7, is_debit=False)]
        async with self.sessions() as db:
            user = User(id="actor", tenant_id="t", email="admin@example.test", role="ca_admin",
                        hashed_password="unused")
            parent = Client(id="r", tenant_id="t", name="root")
            client = Client(id="c", tenant_id="t", name="local", parent_client_id="r",
                            connector_id="pc", tally_company="Test", tally_setup={"company_guid":"g"})
            from app.models.tenant import Tenant
            db.add_all([parent, client, user, Tenant(id="t",name="Test",slug="local-test")])
            await db.flush()
            v = Voucher(id="v", tenant_id="t", client_id="c", voucher_date=date(2025,2,3),
                        voucher_type="Journal", currency="NZD", amount=7, ledger_entries=entries,
                        approved_entries=entries, approved_by=user.email, approved_at=datetime.utcnow(),
                        status="queued_for_tally")
            db.add(v)
            await db.flush()
            v.posting_authority = await pc.snapshot(db,v,client,user.id)
            parent.period_locked_until=v.voucher_date
            await db.commit()
        with patch.object(queue, "AsyncSessionLocal", self.sessions), patch.object(
                queue.tunnel_manager, "is_connected", return_value=True), patch.object(
                queue.tunnel_manager, "tally_alive", return_value=True), patch.object(
                queue.tunnel_manager, "company_open", return_value=True), patch(
                "app.api.v1.vouchers._post_to_tally_sync", new=AsyncMock()) as send:
            await queue.retry_queued_for_connector("pc")
            send.assert_not_awaited()
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(AuditLog.action)), "tally_queue_blocked")
            parent=await db.get(Client,"r")
            parent.period_locked_until=None
            v=await db.get(Voucher,"v")
            v.status="posting_to_tally"
            v.tally_post_attempt_id="attempt"
            await db.commit()
        node=fromstring('<VOUCHER REMOTEID="v"><GUID>v</GUID><DATE>20250203</DATE></VOUCHER>')
        with patch.object(pc, "AsyncSessionLocal", self.sessions), pc.intent("voucher","v","actor","attempt"):
            from app.core import tally_routing as routing
            from types import SimpleNamespace
            body = ('<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>'
                    '<BODY><SVCURRENTCOMPANY>Test</SVCURRENTCOMPANY><TALLYMESSAGE>'
                    '<VOUCHER ACTION="Create" REMOTEID="v"><GUID>v</GUID><DATE>20250203</DATE>'
                    '</VOUCHER></TALLYMESSAGE></BODY></ENVELOPE>')
            identity = '<ENVELOPE><COMPANY NAME="Test"><GUID>g</GUID></COMPANY></ENVELOPE>'
            ack = '<RESPONSE><CREATED>1</CREATED></RESPONSE>'
            for request in (body, body.replace(">v<", ">other<"), body.replace("20250203","20250204")):
                with patch.object(routing,"_dispatch",AsyncMock(side_effect=[identity,ack])) as send:
                    call = routing._import_scoped(client, request, SimpleNamespace(id="pc"), "pc")
                    if request == body:
                        self.assertEqual(await call,ack)
                        self.assertEqual(send.await_count,2)
                    else:
                        with self.assertRaises(HTTPException):
                            await call
                        self.assertEqual(send.await_count,1)
            async with pc.dispatch_fence(client,node):
                async with self.sessions() as second:
                    from sqlalchemy.exc import DBAPIError
                    with self.assertRaises(DBAPIError):
                        await second.execute(select(Client).where(Client.id=="r").with_for_update(nowait=True))
            async with self.sessions() as db:
                v=await db.get(Voucher,"v")
                v.amount=8
                await db.commit()
            with self.assertRaisesRegex(HTTPException,"changed"):
                async with pc.dispatch_fence(client,node):
                    self.fail("stale write")
            async with self.sessions() as db:
                v=await db.get(Voucher,"v")
                v.amount=7
                user=await db.get(User,"actor")
                user.is_active=False
                await db.commit()
            with self.assertRaises(HTTPException) as denied:
                async with pc.dispatch_fence(client,node):
                    self.fail("revoked approver")
            self.assertEqual(denied.exception.status_code,403)
            async with self.sessions() as db:
                (await db.get(User,"actor")).is_active=True
                (await db.get(Tenant,"t")).is_active=False
                await db.commit()
            with self.assertRaisesRegex(HTTPException,"firm"):
                async with pc.dispatch_fence(client,node):
                    self.fail("inactive firm")
