"""Opening read-back must fetch native subcollection methods, not XML list tags."""
import copy
import unittest
from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree as ET

from app.services.opening_plan import execute


class OpeningReadbackTests(unittest.IsolatedAsyncioTestCase):
    async def run_plan(self, accepted=False, conflicting=False, stock_timeout=False):
        party=ET.fromstring('<LEDGER NAME="Customer"><PARENT>Sundry Debtors</PARENT><OPENINGBALANCE>-100</OPENINGBALANCE><BILLALLOCATIONS.LIST><NAME>APR-1</NAME><BILLDATE>20260424</BILLDATE><OPENINGBALANCE>-100</OPENINGBALANCE></BILLALLOCATIONS.LIST></LEDGER>')
        capital=ET.fromstring('<LEDGER NAME="Capital"><PARENT>Capital Account</PARENT><OPENINGBALANCE>140</OPENINGBALANCE></LEDGER>')
        stock=ET.fromstring('<STOCKITEM NAME="Pipe"><OPENINGBALANCE>10 Metre</OPENINGBALANCE><OPENINGVALUE>40</OPENINGVALUE><BATCHALLOCATIONS.LIST><GODOWNNAME>Main Warehouse</GODOWNNAME><BATCHNAME>Primary Batch</BATCHNAME><OPENINGBALANCE>10 Metre</OPENINGBALANCE><OPENINGVALUE>40</OPENINGVALUE></BATCHALLOCATIONS.LIST></STOCKITEM>')
        state={"Customer":party,"Capital":capital,"Pipe":stock}
        if conflicting:
            party.find('BILLALLOCATIONS.LIST/NAME').text='OTHER-BILL'
        if not accepted:
            party.remove(party.find('BILLALLOCATIONS.LIST'))
            party.find('OPENINGBALANCE').text='0'
            stock.remove(stock.find('BATCHALLOCATIONS.LIST'))
            stock.find('OPENINGVALUE').text='0'
            stock.find('OPENINGBALANCE').text='0'
        writes=[]

        async def transport(client, xml):
            root=ET.fromstring(xml)
            if root.findtext('HEADER/TALLYREQUEST')=='Export':
                if root.findtext('HEADER/TYPE')=='Collection':
                    entity=root.findtext('.//COLLECTION/TYPE')
                    fields=(root.findtext('.//COLLECTION/FETCH') or '').split(',')
                    if entity=='StockItem' and any(f.startswith('BatchAllocations') for f in fields):
                        self.assertNotIn('BatchAllocations.*',fields)
                        self.assertNotIn('BatchAllocations.Name',fields)
                        self.assertTrue({'BatchAllocations.GodownName','BatchAllocations.BatchName',
                            'BatchAllocations.OpeningBalance','BatchAllocations.OpeningValue'}.issubset(fields))
                        self.assertIsNone(root.find('.//SVFROMDATE'))
                        if stock_timeout:
                            raise TimeoutError('Tally did not respond')
                    nodes=[stock] if entity=='StockItem' else [party,capital]
                    return '<ENVELOPE><BODY><DATA><COLLECTION>'+''.join(ET.tostring(n,encoding='unicode') for n in nodes)+'</COLLECTION></DATA></BODY></ENVELOPE>'
                name=root.findtext('HEADER/ID')
                node=copy.deepcopy(state[name])
                self.assertNotEqual(node.tag,'STOCKITEM','StockItem object exports must not be used for opening verification')
                fields=[n.text for n in root.findall('.//FETCH')]
                self.assertEqual(root.findtext('.//SVFROMDATE'),'20260501')
                self.assertEqual(root.findtext('.//SVTODATE'),'20260501')
                # Tally returns an empty list placeholder for the old .List fetch.
                collection='BillAllocations' if node.tag=='LEDGER' else 'BatchAllocations'
                if collection+'.*' not in fields and not any(f.startswith(collection+'.Opening') for f in fields):
                    for child in node.findall(collection.upper()+'.LIST'):
                        child.clear()
                return '<ENVELOPE><BODY><DATA><TALLYMESSAGE>'+ET.tostring(node,encoding='unicode')+'</TALLYMESSAGE></DATA></BODY></ENVELOPE>'
            node=root.find('.//LEDGER')
            if node is None:
                node=root.find('.//STOCKITEM')
            name=node.get('NAME')
            writes.append(name)
            existing=state[name]
            for child in node:
                for old in existing.findall(child.tag):
                    existing.remove(old)
                existing.append(copy.deepcopy(child))
            return '<RESPONSE><ALTERED>1</ALTERED></RESPONSE>'

        @asynccontextmanager
        async def unlocked(*args):
            yield

        plan={'kind':'company_opening','prepared_by':'ca','approved_by':'ca','cutover_date':'2026-05-01',
            'align_empty_company_books_begin':False,'lines':[
                {'ledger':'Customer','group':'Sundry Debtors','type':'debit','amount':'100'},
                {'ledger':'Capital','group':'Capital Account','type':'credit','amount':'140'},
                {'ledger':'Stock-in-Hand','group':'Stock-in-Hand','type':'debit','amount':'40'}],
            'bills':[{'ledger':'Customer','reference':'APR-1','date':'2026-04-24','type':'debit','amount':'100'}],
            'inventory':[{'name':'Pipe','unit':'Metre','godown':'Main Warehouse','batch':'Primary Batch','quantity':'10','value':'40'}]}
        client=NS(id='c',tenant_id='t',tally_company='Company',tally_setup={},tally_inventory_mappings={})
        job=NS(id='j',company_guid='guid',payload=plan,progress={'ledger:Customer':'sending'} if accepted else {},state='needs_attention',updated_at=datetime.now())
        catalog={'company_guid':'guid','books_begin':'20260501','stock_items':[{'name':'Pipe','unit':'Metre','batchwise':True}],'godowns':['Main Warehouse']}
        with patch('app.services.opening_plan.company_post_lock',unlocked), \
             patch('app.services.opening_plan.refresh_company',AsyncMock(return_value=catalog)), \
             patch('app.services.linked_tally.TallyGateway._vouchers',AsyncMock(return_value=[])), \
             patch('app.services.linked_tally.route_tally_xml',side_effect=transport), \
             patch('app.services.opening_plan.route_tally_xml',side_effect=transport), \
             patch('app.services.opening_plan.audit_log',AsyncMock()):
            result=await execute(NS(commit=AsyncMock()),client,job,'ca')
        return result,writes

    async def test_new_bill_and_stock_writes_are_verified_with_full_details(self):
        result,writes=await self.run_plan()
        self.assertEqual(result['state'],'verified',result)
        self.assertEqual(writes,['Customer','Pipe'])

    async def test_resume_recognizes_accepted_bill_and_stock_without_duplicate_writes(self):
        result,writes=await self.run_plan(accepted=True)
        self.assertEqual(result['state'],'verified',result)
        self.assertEqual(writes,[])

    async def test_real_bill_mismatch_still_blocks_without_overwriting(self):
        result,writes=await self.run_plan(accepted=True,conflicting=True)
        self.assertEqual(result['state'],'needs_attention')
        self.assertIn('Conflicting opening balance',result['progress']['error'])
        self.assertEqual(writes,[])

    async def test_stock_timeout_records_exact_step_without_another_write(self):
        result,writes=await self.run_plan(accepted=True,stock_timeout=True)
        self.assertEqual(result['state'],'needs_attention')
        self.assertEqual(result['progress']['current_step'],'Reading opening stock allocations')
        self.assertIn('Reading opening stock allocations: Tally did not respond',result['progress']['error'])
        self.assertEqual(writes,[])
