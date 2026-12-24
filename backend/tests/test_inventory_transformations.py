"""Stock transformation boundaries and native readback checks."""
import copy,unittest
from datetime import date
from xml.etree import ElementTree as ET
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock,MagicMock,patch
from pydantic import ValidationError
from fastapi import HTTPException
from app.services.inventory_transformations import TransformationPlan,build_xml,verify_node,require_editable_source,process

def plan():
 return TransformationPlan.model_validate(dict(kind='assemble',reference='WO-1',day='2026-05-02',basis_evidence='Reviewed work order and valuation',
 inputs=[dict(name='Component',unit='Nos',quantity=2,value='6.60',godown='Main Location')],
 outputs=[dict(name='Kit',unit='Nos',quantity=1,value='6.60',godown='Main Location')]))

class InventoryTransformTests(unittest.IsolatedAsyncioTestCase):
 def test_native_readback_requires_both_consumption_and_output(self):
  p=plan();node=ET.fromstring(build_xml('Company','operation-id',p)).find('.//VOUCHER')
  self.assertTrue(verify_node(node,'operation-id',p))
  for tag,value in [('ACTUALQTY','3 Nos'),('AMOUNT','7.60'),('ISDEEMEDPOSITIVE','Yes')]:
   bad=copy.deepcopy(node);bad.find('INVENTORYENTRIESOUT.LIST/'+tag).text=value
   self.assertFalse(verify_node(bad,'operation-id',p))
  bad=copy.deepcopy(node);bad.remove(bad.find('INVENTORYENTRIESOUT.LIST'))
  self.assertFalse(verify_node(bad,'operation-id',p))
  self.assertFalse(verify_node(node,'other-identity',p))
 def test_value_and_unit_conversion_are_explicit(self):
  p=plan().model_dump(mode='json');p['outputs'][0]['value']='7'
  with self.assertRaises(ValidationError):TransformationPlan.model_validate(p)
  p=plan().model_dump(mode='json');r=p['inputs'][0]
  r.update(source_quantity='1',source_unit='Box',units_per_source_unit='2',conversion_evidence='One box contains two units')
  self.assertEqual(TransformationPlan.model_validate(p).inputs[0].quantity,2)
  r['units_per_source_unit']='3'
  with self.assertRaises(ValidationError):TransformationPlan.model_validate(p)
 def test_transfers_preserve_items_and_expired_lots_are_blocked(self):
  p=plan().model_dump(mode='json');p['kind']='transfer'
  with self.assertRaises(ValidationError):TransformationPlan.model_validate(p)
  p=plan().model_dump(mode='json');p['inputs'][0]['expires_on']='2026-04-30'
  with self.assertRaises(ValidationError):TransformationPlan.model_validate(p)
 async def test_approved_and_verified_operations_protect_source(self):
  db=AsyncMock();row=NS(payload={'kind':'inventory_transformation','document_id':'doc'})
  db.execute.return_value=MagicMock();db.execute.return_value.scalars.return_value.all.return_value=[row]
  with self.assertRaises(HTTPException) as caught:await require_editable_source(db,NS(id='doc',tenant_id='t',client_id='c'))
  self.assertEqual(caught.exception.status_code,409)
 async def test_verified_retry_reads_native_without_creating_again(self):
  from app.services.inventory_transformations import fingerprint
  from contextlib import asynccontextmanager
  p=plan();payload=dict(kind='inventory_transformation',actor_id='a',document_id='doc',source_hash='source',plan=p.model_dump(mode='json'))
  operation=NS(id='op',client_id='c',company_guid='guid',payload=payload,state='verified',request_key=fingerprint(payload))
  work=NS(target_id='op',tenant_id='t',client_id='c',approved_fingerprint=operation.request_key)
  client=NS(id='c',tenant_id='t',is_active=True,tally_setup={'company_guid':'guid'},tally_company='Company')
  doc=NS(id='doc',tenant_id='t',client_id='c')
  db=AsyncMock();db.execute.return_value=MagicMock();db.execute.return_value.scalar_one_or_none.return_value=operation;db.get.side_effect=[client,doc]
  @asynccontextmanager
  async def lock(*args):yield
  node=ET.fromstring(build_xml('Company','op',p)).find('.//VOUCHER')
  with patch('app.services.inventory_transformations.TallyGateway') as gw,patch('app.services.inventory_transformations.source_hash',return_value='source'),patch('app.services.inventory_transformations.company_post_lock',lock),patch('app.services.audit_service.log',new=AsyncMock()),patch('app.services.accounting_pipeline.verify_company_identity',new=AsyncMock()):
   gw.return_value.find=AsyncMock(return_value=node);gw.return_value.write=AsyncMock()
   result=await process(db,work,NS(id='a',role='ca_admin',email='a@example.test',tenant_id='t'))
   self.assertTrue(result['verified']);gw.return_value.find.assert_awaited_once();gw.return_value.write.assert_not_awaited()
 async def test_changed_approval_is_rejected_before_native_access(self):
  operation=NS(payload=dict(kind='inventory_transformation',actor_id='a'),request_key='wrong',state='approved')
  work=NS(target_id='op',tenant_id='t',client_id='c',approved_fingerprint='wrong')
  db=AsyncMock();db.execute.return_value=MagicMock();db.execute.return_value.scalar_one_or_none.return_value=operation
  with patch('app.services.inventory_transformations.TallyGateway') as gw:
   with self.assertRaises(HTTPException):await process(db,work,NS(id='a',role='ca_admin',tenant_id='t'))
   gw.assert_not_called()
if __name__=='__main__':unittest.main()

