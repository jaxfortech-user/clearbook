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
        job=SimpleNamespace(tenant_id='tenant',client_id='company',target_id='source')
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
