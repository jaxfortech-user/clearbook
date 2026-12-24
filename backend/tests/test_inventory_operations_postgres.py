"""Real database approval/idempotency/isolation; no native writes in this suite."""
import os,uuid,unittest
from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock,patch
from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
from sqlalchemy.schema import CreateSchema,DropSchema
from sqlalchemy import select
from fastapi import HTTPException
from app.core.database import Base
from app.models.client import Client
from app.models.document import Document
from app.models.tally_setup_job import TallySetupJob
from app.api.v1.inventory_operations import review_operation,withdraw_operation,InventoryReview
from tests.test_inventory_transformations import plan

@unittest.skipUnless(os.environ.get('CLEARBOOK_TEST_POSTGRES_URL'),'Isolated PostgreSQL required')
class InventoryApprovalTests(unittest.IsolatedAsyncioTestCase):
 async def asyncSetUp(self):
  self.schema='inventory_acceptance_'+uuid.uuid4().hex
  self.engine=create_async_engine(os.environ['CLEARBOOK_TEST_POSTGRES_URL'],execution_options={'schema_translate_map':{None:self.schema}})
  async with self.engine.begin() as conn:
   await conn.execute(CreateSchema(self.schema));await conn.run_sync(Base.metadata.create_all)
  self.sessions=async_sessionmaker(self.engine,expire_on_commit=False);self.db=self.sessions()
  self.user=NS(id='actor',email='actor@example.test',tenant_id='tenant',role='ca_admin')
  self.client=Client(id='company',tenant_id='tenant',name='Any Company LLC',trn='100000000000001',tally_company='Any Company LLC',tally_setup={'company_guid':'guid'})
  self.doc=Document(id='source',tenant_id='tenant',client_id='company',file_name='work.pdf',status='reviewed',file_type='pdf',updated_at=datetime(2026,5,2),extracted_data={'source_text':'TRN: 100000000000001\nComponent\nKit','manufacturing_inputs':[]})
  self.db.add_all([self.client,self.doc]);await self.db.commit()
  self.preflight=self.enterContext(patch('app.api.v1.inventory_operations.preflight',new=AsyncMock()))
 async def asyncTearDown(self):
  await self.db.close()
  async with self.engine.begin() as conn:await conn.execute(DropSchema(self.schema,cascade=True))
  await self.engine.dispose()
 async def test_preview_approve_replay_and_withdraw_without_duplicate_operation(self):
  request=InventoryReview(expected_updated_at=self.doc.updated_at,plan=plan())
  preview=await review_operation('company','source',request,self.db,self.user)
  self.assertIn('review_key',preview)
  request.review_key=preview['review_key'];request.reviewed=True
  approved=await review_operation('company','source',request,self.db,self.user)
  operation=await self.db.get(TallySetupJob,approved['operation_id'])
  operation.state='verified';await self.db.commit();self.preflight.reset_mock()
  replay=await review_operation('company','source',request,self.db,self.user)
  self.assertEqual(replay['operation_id'],operation.id);self.preflight.assert_not_awaited()
  with self.assertRaises(HTTPException):await withdraw_operation('company',operation.id,self.db,self.user)
 async def test_cross_tenant_and_staff_cannot_review_and_stale_source_is_rejected(self):
  request=InventoryReview(expected_updated_at=self.doc.updated_at,plan=plan())
  for user,code in [(NS(role='ca_staff',tenant_id='tenant'),403),(NS(role='ca_admin',tenant_id='other'),404)]:
   with self.assertRaises(HTTPException) as caught:await review_operation('company','source',request,self.db,user)
   self.assertEqual(caught.exception.status_code,code)
  request.expected_updated_at=datetime(2026,5,1)
  with self.assertRaises(HTTPException) as caught:await review_operation('company','source',request,self.db,self.user)
  self.assertEqual(caught.exception.status_code,409);self.preflight.assert_not_awaited()
 async def test_unstarted_approval_can_be_withdrawn_and_reviewed_again(self):
  request=InventoryReview(expected_updated_at=self.doc.updated_at,plan=plan())
  preview=await review_operation('company','source',request,self.db,self.user);request.review_key=preview['review_key'];request.reviewed=True
  approved=await review_operation('company','source',request,self.db,self.user)
  await withdraw_operation('company',approved['operation_id'],self.db,self.user)
  reapproved=await review_operation('company','source',request,self.db,self.user)
  self.assertEqual(reapproved['operation_id'],approved['operation_id'])
  self.assertNotEqual(reapproved['job_id'],approved['job_id'])
