"""Regression boundaries for the seven accounting workflow gaps."""
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from contextlib import asynccontextmanager
from xml.etree import ElementTree as ET
from pydantic import ValidationError
from fastapi import HTTPException
from app.services.accounting import bank_leg
from app.services.bank_reconciliation import bridge_amounts
from app.services.financial_reports import balance_sheet, category
from app.services.opening_plan import OpeningPlan
from app.services.vat_workpaper import compute_boxes
from app.models.client_period import VATReturn, PeriodStatus, ChecklistStatus


class FinancialTests(unittest.TestCase):
    def test_meridian_financial_events_reconcile_without_a_balancing_plug(self):
        """Reference-event replay tests calculations, not live posting/extraction."""
        from collections import defaultdict
        fixture=json.loads((Path(__file__).parent/'fixtures/meridian_may_controls.json').read_text())
        balances=defaultdict(lambda:D(0))
        for v in fixture['book_vouchers']:
            for e in v['entries']:
                if e['ledger']!='Stock-in-Hand':balances[e['ledger']]+=D(e['debit'])-D(e['credit'])
        cats={
            'Accrued Expenses':'liabilities','Accumulated Depreciation':'assets','Bank Charges':'expenses',
            'Bayline Logistics LLC':'liabilities','Cash':'assets','Creekside Mechanical LLC':'assets',
            'Depreciation Expense':'expenses','Falcon Valve & Sanitary LLC':'liabilities',
            'Freight & Delivery Expenses':'expenses','Harbor Build Facilities LLC':'assets',
            'Harbour Test Bank - MC-TEST-001':'assets','Input VAT 5%':'tax','North Quay Projects LLC':'assets',
            'Oasis Pipe & Fittings LLC':'liabilities','Office Equipment':'assets','Output VAT 5%':'tax',
            'Owner Capital':'equity','Palm Vista Maintenance LLC':'assets','Purchase Account':'purchases',
            'Purchase Returns':'purchases','Repairs & Maintenance':'expenses','Sales Account':'income',
            'Sales Returns':'income','Service Income':'income','TechFlow Services LLC':'liabilities','Warehouse Rent Expense':'expenses'}
        data={'ledgers':[{'name':name,'category':cats[name],'balance':value} for name,value in balances.items()],
            'stock':D(fixture['stock_closing']),'opening_stock':D('9640'),
            'vat_control_ledgers':['Input VAT 5%','Output VAT 5%']}
        result=balance_sheet(data)
        self.assertTrue(result['balanced'])
        self.assertEqual(D(str(result['total_assets'])),D(fixture['total_assets']))
        self.assertEqual(D(str(result['total_liabilities_and_equity'])),D(fixture['total_liabilities_and_equity']))
        profit=next(row['amount'] for row in result['equity'] if row['name']=='Current earnings')
        self.assertEqual(D(str(profit)),D(fixture['profit']))
        self.assertEqual(balances['Harbour Test Bank - MC-TEST-001'],D(fixture['bank_book_closing']))

    def test_unpresented_cheque_reconciles_without_a_statement_match(self):
        result=bridge_amounts(D('45029.20'),D('45218.20'),[D('-189')])
        self.assertTrue(result['balanced'])
        self.assertEqual(result['variance'],0)

    def test_deposit_in_transit_has_the_opposite_sign(self):
        self.assertTrue(bridge_amounts(D(120),D(100),[D(20)])['balanced'])

    def test_an_unexplained_difference_is_not_complete(self):
        self.assertFalse(bridge_amounts(D(100),D(101),[])['balanced'])

    def test_contra_uses_the_selected_bank_leg_not_the_total_voucher(self):
        v=NS(approved_entries=None,ledger_entries=[
            {'ledger_name':'Bank A','is_debit':False,'amount':'500'},
            {'ledger_name':'Bank B','is_debit':True,'amount':'500'}])
        self.assertEqual(bank_leg(v,'Bank A'),D(-500))
        self.assertEqual(bank_leg(v,'Bank B'),D(500))

    def test_delayed_clearance_requires_a_reason_and_still_checks_amount(self):
        from app.services.bank_reconciliation import validate_clearance
        v=NS(voucher_date=date(2026,5,31),approved_entries=[{'ledger_name':'Bank','is_debit':False,'amount':'189'}],ledger_entries=[])
        line=NS(transaction_date=date(2026,6,20),debit=D(189),credit=D(0))
        with self.assertRaisesRegex(ValueError,'reason'):validate_clearance(v,line,'Bank')
        validate_clearance(v,line,'Bank','Cheque presented after month end')
        line.debit=D('189.01')
        with self.assertRaisesRegex(ValueError,'amount'):validate_clearance(v,line,'Bank','Cheque presented after month end')

    def test_group_hierarchy_is_used_not_the_ledger_name(self):
        self.assertEqual(category('Trade creditors',{'Trade creditors':'Sundry Creditors'}),'liabilities')
        with self.assertRaises(ValueError): category('Unknown',{})
        with self.assertRaises(ValueError): category('A',{'A':'B','B':'A'})

    def test_balance_sheet_does_not_plug_an_unexplained_opening_difference(self):
        data={'ledgers':[{'name':'Bank','category':'assets','balance':D(100)},
                         {'name':'Capital','category':'equity','balance':D(-90)}],
              'stock':D(0),'opening_stock':D(0)}
        self.assertFalse(balance_sheet(data)['balanced'])
        data['ledgers'].append({'name':'Suspense','category':'suspense','balance':D(0)})
        self.assertFalse(balance_sheet(data)['balanced'])


class OpeningTests(unittest.TestCase):
    def test_confirmed_company_locations_are_reused_before_opening_writes(self):
        from app.services.opening_plan import resolve_inventory
        rows=[{'name':'Pipe','unit':'Metre','godown':'Main Warehouse','batch':'','quantity':'10','value':'100'}]
        catalog={'stock_items':[{'name':'Pipe','unit':'Metre','batchwise':False}],'godowns':['Main Location']}
        with self.assertRaisesRegex(ValueError,'godown'):resolve_inventory(rows,catalog,{})
        resolved=resolve_inventory(rows,catalog,{'godowns':{'main warehouse':'Main Location'}})
        self.assertEqual(resolved[0]['godown'],'Main Location')
        self.assertEqual(rows[0]['godown'],'Main Warehouse')

    def plan(self):
        return {'company_guid':'guid','cutover_date':'2026-05-01','mode':'migration',
            'source_document_ids':['source'],'review_note':'Reviewed source trial balance',
            'lines':[{'ledger':'Bank','group':'Bank Accounts','type':'debit','amount':'100'},
                     {'ledger':'Capital','group':'Capital Account','type':'credit','amount':'100'}]}

    def test_balanced_migration_is_valid(self):
        self.assertEqual(OpeningPlan.model_validate(self.plan()).cutover_date,date(2026,5,1))

    def test_unbalanced_opening_is_rejected(self):
        p=self.plan();p['lines'][1]['amount']='99.99'
        with self.assertRaises(ValidationError): OpeningPlan.model_validate(p)

    def test_party_totals_require_bill_allocations(self):
        p=self.plan();p['lines'][0].update(ledger='Customer',group='Sundry Debtors')
        with self.assertRaises(ValidationError): OpeningPlan.model_validate(p)
        p['bills']=[{'ledger':'Customer','reference':'APR-1','date':'2026-04-24','type':'debit','amount':'100'}]
        OpeningPlan.model_validate(p)
        p['bills'][0]['date']='2026-05-01'
        with self.assertRaises(ValidationError): OpeningPlan.model_validate(p)

    def test_inventory_value_must_reconcile_to_the_source_stock_control(self):
        p=self.plan();p['lines'][0].update(ledger='Stock-in-Hand',group='Stock-in-Hand')
        with self.assertRaises(ValidationError): OpeningPlan.model_validate(p)
        p['inventory']=[{'name':'Pipe','unit':'Metre','godown':'Main Warehouse','quantity':'10','value':'100'}]
        OpeningPlan.model_validate(p)
        p['inventory'][0]['value']='99'
        with self.assertRaises(ValidationError): OpeningPlan.model_validate(p)

    def test_duplicate_ledgers_and_xml_control_characters_are_rejected(self):
        p=self.plan();p['lines'][1]['ledger']='BANK'
        with self.assertRaises(ValidationError): OpeningPlan.model_validate(p)
        p=self.plan();p['lines'][0]['ledger']='Bank\x01'
        with self.assertRaises(ValidationError): OpeningPlan.model_validate(p)


class VATTests(unittest.TestCase):
    def test_workpaper_and_statement_amounts_reject_nonfinite_or_subcent_values(self):
        from app.api.v1.periods import VATReturnUpdate
        from app.api.v1.bank_reconciliation import ReconciliationPatch
        for value in ('NaN','Infinity','1.001'):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):VATReturnUpdate(box1_vat=value)
                with self.assertRaises(ValidationError):ReconciliationPatch(statement_balance=value)

    def voucher(self,entries):
        return NS(id='v',declared_side='our_sales_invoice',voucher_type='Sales',tax_amount=D(5),
            approved_entries=entries,ledger_entries=None,voucher_date=date(2026,5,1),tally_verified_at=datetime(2026,5,2))

    def test_totals_follow_fta_output_and_input_sections(self):
        v=VATReturn(box1_vat=D(5),box6_vat=D(10),box7_vat=D(-1),box9_amount=D(100),box9_vat=D(5),box10_vat=D(2))
        v.recalculate()
        self.assertEqual(v.box8_total_output_vat,D(14))
        self.assertEqual(v.box11_vat,D(7))
        self.assertEqual(v.box12_vat,D(14))
        self.assertEqual(v.box13_total_input_vat,D(7))
        self.assertEqual(v.box14_net_vat_due,D(7))

    def test_explicit_mapping_and_credit_reversal(self):
        rules=[{'ledger_name':'Sales','box':1,'field':'amount','emirate':'Dubai'}, {'ledger_name':'Output VAT','box':1,'field':'vat','emirate':'Dubai'},
               {'ledger_name':'Customer','box':0,'field':'amount'}]
        entries=[{'ledger_name':'Sales','amount':'100','is_debit':False},
                 {'ledger_name':'Output VAT','amount':'5','is_debit':False},
                 {'ledger_name':'Customer','amount':'105','is_debit':True}]
        boxes,first,_=compute_boxes([self.voucher(entries)],rules)
        self.assertEqual(boxes['box1_vat'],D(5))
        reversed_entries=[{**e,'is_debit':not e['is_debit']} for e in entries]
        boxes,second,_=compute_boxes([self.voucher(reversed_entries)],rules)
        self.assertEqual(boxes['box1_amount'],D(-100))
        self.assertNotEqual(first,second)

    def test_unmapped_ledger_and_derived_box_mapping_cannot_be_approved(self):
        with self.assertRaises(ValueError):compute_boxes([self.voucher([{'ledger_name':'Unknown','amount':10}])],[])
        with self.assertRaises(ValueError):compute_boxes([],[{'ledger_name':'VAT','box':12,'field':'vat'}])


class PDFTests(unittest.TestCase):
    def test_all_pages_of_general_and_bank_documents_are_processed(self):
        import fitz
        from app.services import ai_extraction_service as service
        with tempfile.TemporaryDirectory() as directory:
            path=str(Path(directory)/'five-pages.pdf')
            doc=fitz.open()
            for i in range(5):doc.new_page().insert_text((30,30),str(i))
            doc.save(path);doc.close()
            self.assertEqual(len(service._pdf_to_images(path)),5)
            with patch.object(service,'_extract_from_multi_page_pdf',return_value={}) as extract:
                result=service._extract_once(path)
                self.assertEqual(len(extract.call_args.args[0]),5)
                self.assertTrue(result['extraction_coverage']['complete'])
            with patch.object(service,'_extract_from_multi_page_pdf',return_value={}) as extract:
                result=service.extract_bank_statement(path)
                self.assertEqual(len(extract.call_args.args[0]),5)
                self.assertEqual(result['extraction_coverage']['processed_pages'],5)
            with self.assertRaises(RuntimeError):service._pdf_to_images(path,max_pages=4)


class WorkflowAccessTests(unittest.IsolatedAsyncioTestCase):
    async def test_closed_month_allows_separate_ca_vat_approval(self):
        await self.check_closed_month_ca_vat_approval('preparer')

    async def test_closed_month_allows_preparing_ca_to_approve_vat(self):
        await self.check_closed_month_ca_vat_approval('reviewer')

    async def check_closed_month_ca_vat_approval(self, preparer):
        from app.api.v1.periods import approve_vat_return
        from app.models.client_period import VATReturnStatus
        vat=VATReturn(id='vat',period_id='p',tenant_id='t',status=VATReturnStatus.DRAFT,
            prepared_by=preparer,evidence={'configuration':{},'fingerprint':'hash',
                'boxes':{'box1_amount':'100.00','box1_vat':'5.00'}},box1_amount=D(100),box1_vat=D(5))
        period=NS(id='p',client_id='c',tenant_id='t',is_vat_period=True,status=PeriodStatus.CLOSED,vat_return=vat,checklist_items=[NS(item_key='ca_vat_approval',status=ChecklistStatus.PENDING)])
        checked={'configuration':{'input_ledger':'Input VAT','output_ledger':'Output VAT','mappings':[]},'company_guid':'guid','fingerprint':'hash','boxes':{'box1_amount':'100.00','box1_vat':'5.00'}}
        # Nonempty reviewed configuration is required even when the service is mocked.
        vat.evidence['configuration']={'review_note':'Reviewed treatment and controls'}
        with patch('app.api.v1.periods._get_period',AsyncMock(return_value=period)), \
             patch('app.services.vat_workpaper.evidence',AsyncMock(return_value=checked)) as evidence, \
             patch('app.api.v1.periods.audit_log',AsyncMock()) as audit:
            company=NS(tally_setup={'company_guid':'guid'})
            db=NS(commit=AsyncMock(),execute=AsyncMock(return_value=NS(scalar_one=lambda:company)))
            reviewer=NS(id='reviewer',role='ca_admin',email='reviewer@example.test',tenant_id='t')
            result=await approve_vat_return('p',db,reviewer)
            self.assertEqual(result['status'],'APPROVED')
            self.assertEqual(period.checklist_items[0].status,ChecklistStatus.COMPLETE)
            self.assertEqual(vat.approved_by,'reviewer')
            self.assertEqual(audit.await_args.kwargs['details']['prepared_by'],preparer)
            self.assertEqual(audit.await_args.kwargs['details']['self_approved'],preparer=='reviewer')
            self.assertTrue(evidence.await_args.kwargs['require_closed'])

    async def test_incomplete_return_period_remains_blocked(self):
        from app.services.vat_workpaper import evidence
        period=NS(is_vat_period=True,period_start=date(2026,5,1),period_end=date(2026,5,31),vat_quarter_end=date(2026,6,30))
        db=NS(execute=AsyncMock())
        with self.assertRaisesRegex(ValueError,'incomplete'):
            await evidence(db,period,{'return_start':'2026-05-01','return_end':'2026-05-31'})
        db.execute.assert_not_awaited()

    async def test_single_ca_vat_approval_still_rejects_staff_and_changed_sources(self):
        from app.api.v1.periods import approve_vat_return
        from app.models.client_period import VATReturnStatus
        vat=VATReturn(status=VATReturnStatus.DRAFT,prepared_by='ca',
            evidence={'configuration':{'review_note':'Reviewed'},'fingerprint':'old','boxes':{}})
        period=NS(vat_return=vat,is_vat_period=True)
        db=NS(commit=AsyncMock())
        with patch('app.api.v1.periods._get_period',AsyncMock(return_value=period)), \
             patch('app.services.vat_workpaper.evidence',AsyncMock(return_value={'fingerprint':'changed','boxes':{}})) as evidence:
            with self.assertRaises(HTTPException) as staff_error:
                await approve_vat_return('p',db,NS(id='ca',tenant_id='t',role='ca_staff'))
            self.assertEqual(staff_error.exception.status_code,403)
            evidence.assert_not_awaited()
            with self.assertRaises(HTTPException) as stale_error:
                await approve_vat_return('p',db,NS(id='ca',tenant_id='t',role='ca_admin'))
            self.assertEqual(stale_error.exception.status_code,409)
            self.assertIn('source records changed',stale_error.exception.detail)
        self.assertEqual(vat.status,VATReturnStatus.DRAFT)
        db.commit.assert_not_awaited()

    async def test_original_report_routes_remain_available(self):
        from app.main import app
        paths=app.openapi()['paths']
        for path in ('/api/v1/reports/vat','/api/v1/reports/stock','/api/v1/reports/vat201',
                     '/api/v1/reports/tally','/api/v1/checklist/{client_id}'):
            self.assertIn(path,paths)

    async def test_every_business_http_route_requires_sign_in(self):
        import re
        from fastapi.routing import APIRoute
        from httpx import AsyncClient,ASGITransport
        from app.main import app
        from app.core.database import get_db
        async def no_database():yield NS()
        app.dependency_overrides[get_db]=no_database
        checked=0
        try:
            async with AsyncClient(transport=ASGITransport(app=app),base_url='http://test') as client:
                for template, operations in app.openapi()['paths'].items():
                    if not template.startswith('/api/v1/') or template in ('/api/v1/auth/login','/api/v1/auth/trial','/api/v1/auth/trial/verify','/api/v1/auth/google','/api/v1/tally-pairing/redeem'):continue
                    path=re.sub(r'\{[^}]+\}','00000000-0000-0000-0000-000000000001',template)
                    for method in operations:
                        if method not in ('get','post','put','patch','delete'):continue
                        response=await client.request(method,path,json={})
                        self.assertIn(response.status_code,(401,403),(method,path,response.text))
                        checked+=1
            self.assertGreater(checked,100)
        finally:app.dependency_overrides.pop(get_db,None)

    async def test_closed_checklist_cannot_be_changed_from_either_screen(self):
        from app.api.v1.periods import update_checklist_item,ChecklistUpdate
        period=NS(status=PeriodStatus.CLOSED)
        with patch('app.api.v1.periods._get_period',AsyncMock(return_value=period)):
            with self.assertRaises(HTTPException) as exc:
                await update_checklist_item('p','trial_balance',ChecklistUpdate(status=ChecklistStatus.PENDING),NS(),NS(tenant_id='t',role='ca_admin'))
            self.assertEqual(exc.exception.status_code,409)

    async def test_valid_payment_does_not_need_bank_clearance_before_approval(self):
        from app.api.v1.vouchers import _check_bank_statement_match
        db=NS(execute=AsyncMock())
        self.assertIsNone(await _check_bank_statement_match(db,NS(voucher_type='Payment')))
        db.execute.assert_not_awaited()


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_outstanding_item_requires_a_live_linked_document_and_relevance_attestation(self):
        from app.services.bank_reconciliation import reconciliation_bridge
        from unittest.mock import patch
        import xml.etree.ElementTree as ET

        client=NS(id='c',tenant_id='t',tally_company='Company',tally_setup={'company_guid':'guid'})
        rec=NS(id='r',client_id='c',tenant_id='t',period_start=date(2026,6,1),
            period_end=date(2026,6,30),bank_account='Main Bank',statement_balance=D('100.00'),
            reconciling_items=[])
        voucher=NS(id='v',declared_side='payment',voucher_number='PAY-1',bill_ref=None,
            voucher_date=date(2026,6,30),approved_entries=[{'ledger_name':'Main Bank','amount':'100.00','is_debit':True}],
            ledger_entries=[])
        class Result:
            def __init__(self,rows=None,value=None):self.rows=rows or [];self.value=value
            def scalar_one(self):return self.value
            def scalar_one_or_none(self):return self.value
            def scalars(self):return self
            def all(self):return self.rows
        class Gateway:
            def __init__(self,*args):pass
            async def object(self,kind,*args):
                root=ET.Element('OBJECT')
                if kind=='Company':ET.SubElement(root,'GUID').text='guid'
                else:ET.SubElement(root,'CLOSINGBALANCE').text='-100'
                return root
        for confirmed in (False,True):
            db=NS(execute=AsyncMock(side_effect=[Result(value=client),Result(rows=[voucher]),
                Result(rows=[]),Result(value='doc')]))
            review=[{'voucher_id':'v','source_document_id':'doc','reason':'Awaiting bank clearance',
                'evidence_relevance_confirmed':confirmed}]
            with patch('app.services.bank_reconciliation.TallyGateway',Gateway), patch(
                    'app.core.tally_routing._connector_for_client', AsyncMock(return_value=NS(id='bank-pc'))):
                bridge=await reconciliation_bridge(db,rec,review)
            self.assertEqual(bridge['outstanding'][0]['reviewed'],confirmed)
            self.assertEqual(bridge['all_reviewed'],confirmed)

    async def test_cutover_recovers_an_accepted_write_after_transport_loss(self):
        from app.services.opening_plan import execute
        plan=OpeningPlan.model_validate(OpeningTests().plan()).model_dump(mode='json')
        plan.update(kind='company_opening',prepared_by='preparer',approved_by='reviewer')
        state={'Bank':D(0),'Capital':D(0)}
        groups={'Bank':'Bank Accounts','Capital':'Capital Account'}
        writes=[]
        failed=False
        def ledger(name):
            node=ET.Element('LEDGER',NAME=name)
            ET.SubElement(node,'PARENT').text=groups[name]
            ET.SubElement(node,'OPENINGBALANCE').text=str(state[name])
            return node
        class Gateway:
            async def _vouchers(self,*args):return []
            async def collection(self,name,*args):
                return [] if name=='CutoverFinalStock' else [ledger(n) for n in state]
            async def object(self,kind,name,fields):return ledger(name)
        async def send(client,xml):
            nonlocal failed
            node=ET.fromstring(xml).find('.//LEDGER')
            name=node.get('NAME')
            state[name]=D(node.findtext('OPENINGBALANCE'))
            writes.append(name)
            if not failed:
                failed=True
                raise ConnectionError('accepted, response lost')
            return '<RESPONSE><ALTERED>1</ALTERED></RESPONSE>'
        @asynccontextmanager
        async def unlocked(*args):yield
        client=NS(id='c',tenant_id='t',tally_company='Company',tally_setup={'company_guid':'guid'},tally_inventory_mappings={})
        job=NS(id='j',company_guid='guid',payload=plan,progress={},state='approved',updated_at=datetime.now())
        db=NS(commit=AsyncMock())
        catalog={'company_guid':'guid','books_begin':'20260501','stock_items':[],'godowns':[]}
        with patch('app.services.opening_plan.company_post_lock',unlocked), \
             patch('app.services.opening_plan.refresh_company',AsyncMock(return_value=catalog)), \
             patch('app.services.opening_plan.TallyGateway',return_value=Gateway()), \
             patch('app.services.opening_plan.route_tally_xml',side_effect=send), \
             patch('app.services.opening_plan.audit_log',AsyncMock()):
            first=await execute(db,client,job,'reviewer')
            self.assertEqual(first['state'],'needs_attention')
            self.assertEqual(first['progress']['ledger:Bank'],'sending')
            second=await execute(db,client,job,'reviewer')
            self.assertEqual(second['state'],'verified')
            self.assertEqual(writes,['Bank','Capital'])
            await execute(db,client,job,'reviewer')
            self.assertEqual(writes,['Bank','Capital'])

    async def test_bank_same_amount_wrong_account_is_not_matched(self):
        from app.api.v1.bank_reconciliation import _auto_match_and_suggest
        voucher=NS(id='v',voucher_type='Payment',voucher_date=date(2026,5,22),amount=D('5445.30'),
            approved_entries=[{'ledger_name':'Other Bank','amount':'5445.30','is_debit':False}],
            ledger_entries=[],voucher_number='PAY1',bill_ref='',tally_voucher_id=None,narration='')
        class Result:
            def __init__(self,rows):self.rows=rows
            def scalars(self):return self
            def all(self):return self.rows
        db=NS(execute=AsyncMock(side_effect=[Result([voucher]),Result([])]))
        txn=NS(debit=D('5445.30'),credit=D(0),reference='PAY1',transaction_date=date(2026,5,22),
            is_matched=False,suggested_voucher_id=None)
        await _auto_match_and_suggest([txn],'c','t',db,'Main Bank')
        self.assertFalse(txn.is_matched)
        self.assertIsNone(txn.suggested_voucher_id)

    async def test_exact_reference_in_voucher_narration_auto_matches_late_clearance(self):
        from app.api.v1.bank_reconciliation import _auto_match_and_suggest
        voucher=NS(id='v',voucher_date=date(2026,5,31),approved_entries=[
            {'ledger_name':'Main Bank','amount':'189.00','is_debit':False}],ledger_entries=[],
            voucher_number='BL-2605-302',bill_ref='BL-2605-302',tally_voucher_id='native-v',
            narration='Payment PAY-2605-010 to Bayline Logistics',status='posted_to_tally',tally_verified_at=datetime.now())
        class Result:
            def __init__(self,rows):self.rows=rows
            def scalars(self):return self
            def all(self):return self.rows
        db=NS(execute=AsyncMock(side_effect=[Result([voucher]),Result([])]))
        txn=NS(id='txn',debit=D('189.00'),credit=D(0),reference=None,
            description='PAY-2605-010 Bayline',transaction_date=date(2026,6,2),
            is_matched=False,suggested_voucher_id=None,suggested_voucher_ref=None,tally_ref=None)
        with patch('app.api.v1.bank_reconciliation.audit_log',AsyncMock()):
            await _auto_match_and_suggest([txn],'c','t',db,'Main Bank',actor='reviewer')
        self.assertTrue(txn.is_matched)
        self.assertEqual(txn.suggested_voucher_id,'v')

    async def test_exact_reference_does_not_hide_another_plausible_voucher(self):
        from app.api.v1.bank_reconciliation import _auto_match_and_suggest
        def voucher(identity,narration,day):
            return NS(id=identity,voucher_date=date(2026,6,2)+timedelta(days=day),
                approved_entries=[{'ledger_name':'Main Bank','amount':'100.00','is_debit':False}],
                ledger_entries=[],voucher_number=identity,bill_ref='',tally_voucher_id=None,
                narration=narration)
        class Result:
            def __init__(self,rows):self.rows=rows
            def scalars(self):return self
            def all(self):return self.rows
        db=NS(execute=AsyncMock(side_effect=[Result([
            voucher('v1','Receipt REF-100',0),voucher('v2','Other receipt',1)]),Result([])]))
        txn=NS(id='txn',debit=D(0),credit=D('100.00'),reference=None,description='REF-100',
            transaction_date=date(2026,6,2),is_matched=False,suggested_voucher_id=None,
            suggested_voucher_ref=None,tally_ref=None)
        with patch('app.api.v1.bank_reconciliation.audit_log',AsyncMock()):
            await _auto_match_and_suggest([txn],'c','t',db,'Main Bank')
        self.assertFalse(txn.is_matched)

    @patch.dict("app.core.tally_routing._report_backoff", clear=True)
    async def test_tally_export_pauses_before_recovery_and_import_is_never_replayed(self):
        from app.core.tally_routing import route_tally_xml
        from contextlib import nullcontext
        client=NS(id='client',name='Test Client',tenant_id='tenant',tally_host='localhost',
            tally_port=9000,tally_direct_mode=True)
        export='<ENVELOPE><HEADER><TALLYREQUEST>Export</TALLYREQUEST></HEADER></ENVELOPE>'
        client.is_active=True
        client.connector_id=None
        client.tally_company="Test"
        client.tally_setup={"company_guid":"guid"}
        write='<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER><BODY><SVCURRENTCOMPANY>Test</SVCURRENTCOMPANY></BODY></ENVELOPE>'
        with patch('app.core.tally_routing._connector_for_client',AsyncMock(return_value=None)), \
             patch('app.core.tally_routing._direct_http',AsyncMock(side_effect=[TimeoutError('slow'),'<ENVELOPE/>'])) as send:
            with self.assertRaises(TimeoutError):
                await route_tally_xml(client,export)
            with self.assertRaises(ConnectionError):
                await route_tally_xml(client,export)
            with self.assertRaises(ConnectionError):
                await route_tally_xml(client,write)
            self.assertEqual(send.await_count,1)
            with patch('app.core.tally_routing.monotonic', return_value=float("inf")):
                self.assertEqual(await route_tally_xml(client,export),'<ENVELOPE/>')
            self.assertEqual(send.await_count,2)
        with patch('app.core.tally_routing._connector_for_client',AsyncMock(return_value=None)), \
             patch('app.services.posting_controls.dispatch_fence', return_value=nullcontext()), \
             patch('app.core.tally_routing._direct_http',AsyncMock(side_effect=['<ENVELOPE><COMPANY NAME="Test"><GUID>guid</GUID></COMPANY></ENVELOPE>', TimeoutError('ambiguous')])) as send:
            with self.assertRaises(TimeoutError):
                await route_tally_xml(client,write)
            self.assertEqual(send.await_count,2)
            self.assertEqual(sum(call.args[2] == write for call in send.await_args_list),1)
