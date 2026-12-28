"""Day-to-day UAE bookkeeping. Captures are real AI runs on synthetic sources.

CI replays recorded responses without model calls. Fresh model performance is
measured separately by scripts.bookkeeping_benchmark, never by mock accuracy.
"""
import copy
import json
import unittest
from pathlib import Path
from decimal import Decimal
from datetime import date
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree as ET

from app.services.ai_extraction_service import suggest_voucher_entries, finish_extraction
from app.services.bookkeeping_policy import invoice_amounts, review_reason, settlement_reference, source_amounts
from app.services.document_classification import classify_source_heading
from app.services.document_intelligence import assess
from app.services.accounting_pipeline import source_kind, SUPPORTING
from app.services.party_resolution import classify_invoice_direction
from app.services.trading_details import normalize_stock_items, StockLine
from app.services.linked_tally import verify_direct_stock, LinkedPostingError
from app.api.v1.tally import _build_voucher_xml

ROOT = Path(__file__).parent/'fixtures'
CASES = json.loads((ROOT/'common_bookkeeping.json').read_text(encoding='utf-8'))['cases']
CAPTURES = json.loads((ROOT/'common_ai_captures.json').read_text(encoding='utf-8'))


def prepared(case):
    captured = CAPTURES[case['id']]
    data = classify_source_heading({**copy.deepcopy(captured['data']), 'source_text': captured['source_text']})
    data = settlement_reference(classify_invoice_direction(data, case['company_trn'], case['company']))
    if case.get('expense_ledger'):
        data['default_expense_ledger'] = case['expense_ledger']
    return data


class CommonBookkeepingTests(unittest.IsolatedAsyncioTestCase):
    def test_duplicated_model_discount_requires_reconciled_lines_and_source(self):
        source=dict(document_type='purchase_invoice',source_text='Line discount 10\nSubtotal 90\nVAT 4.5\nTotal 94.5',
            subtotal=90,vat_amount=4.5,total_amount=94.5,discount_amount=10,
            line_items=[dict(quantity=1,unit_price=100,discount_amount=10,amount=90)])
        result=source_amounts(source)
        self.assertEqual(result['discount_amount'],0)
        self.assertEqual(result['model_document_discount'],10)
        self.assertEqual(source['discount_amount'],10)
        for override in ({'source_text':''},{'source_text':'Document discount: 10'}, {'total_amount':80}):
            self.assertEqual(source_amounts({**source,**override})['discount_amount'],10)

    def test_service_lines_override_model_goods_label_without_suppressing_stock(self):
        from app.services.expense_selection import service_category
        data=dict(invoice_subtype='item_invoice',expense_type='goods',line_items=[dict(description='Electricity utilities',unit='Job')])
        self.assertEqual(service_category(data),'utilities')
        data['line_items'].append(dict(description='Cable',unit='m'))
        self.assertIsNone(service_category(data))
        self.assertEqual(service_category(dict(line_items=[dict(description='Advertising campaign',unit='Job')])),'advertising')

    async def test_settlements_require_verified_same_party_bill_and_available_amount(self):
        from app.services.bill_ledger import validate_settlement
        from fastapi import HTTPException
        from unittest.mock import MagicMock
        result=MagicMock();result.scalars.return_value.all.return_value=[]
        db=NS(execute=AsyncMock(return_value=result));client=NS(id='company',tenant_id='tenant')
        v=NS(voucher_type='Receipt',party_name='Customer',voucher_date=date(2026,5,20),approved_entries=None,
            ledger_entries=[dict(ledger_name='Customer',bill_ref='S-1',is_debit=False,amount=20)])
        bill=dict(party='Customer',reference='S-1',side='ar',outstanding=Decimal('50'))
        with patch('app.services.bill_ledger.bill_rows',AsyncMock(return_value=[bill])):
            await validate_settlement(db,client,v)
            v.ledger_entries[0]['amount']=51
            with self.assertRaises(HTTPException): await validate_settlement(db,client,v)
            v.ledger_entries[0]['amount']=20
            for wrong in ({**bill,'party':'Other'}, {**bill,'side':'ap'}):
                with patch('app.services.bill_ledger.bill_rows',AsyncMock(return_value=[wrong])):
                    with self.assertRaises(HTTPException): await validate_settlement(db,client,v)
        with patch('app.services.bill_ledger.bill_rows',AsyncMock(return_value=[])):
            with self.assertRaises(HTTPException): await validate_settlement(db,client,v)
        result.scalars.return_value.all.return_value=[NS(party_name='Customer',approved_entries=[dict(ledger_name='Customer',bill_ref='S-1',amount=40)])]
        with patch('app.services.bill_ledger.bill_rows',AsyncMock(return_value=[bill])):
            with self.assertRaises(HTTPException): await validate_settlement(db,client,v)

    async def test_vat_ledger_name_alone_does_not_prove_correct_tax_master(self):
        from app.services.company_setup import accounting_issues
        v=NS(voucher_type='Purchase',party_name='Supplier',stock_items=[],approved_entries=None,
            ledger_entries=[dict(ledger_name='Input VAT 5%',is_debit=True,amount=5)],voucher_date=date(2026,5,20))
        client=NS(tally_company='Company')
        node=ET.fromstring('<LEDGER NAME="Input VAT 5%"><PARENT>Duties &amp; Taxes</PARENT><TAXTYPE>Others</TAXTYPE></LEDGER>')
        with patch('app.services.invoice_party_setup.ensure_invoice_party',AsyncMock(return_value=None)),patch(
                'app.services.company_setup.TallyGateway.collection',AsyncMock(return_value=[node])):
            self.assertEqual((await accounting_issues(None,client,v))[0]['code'],'tax_master_conflict')
            node.find('TAXTYPE').text='VAT';ET.SubElement(node,'RATEOFTAXCALCULATION').text='5'
            self.assertEqual(await accounting_issues(None,client,v),[])

    def test_all_positive_cases_balance_and_generate_native_xml(self):
        for case in CASES:
            if case['expect'] != 'post': continue
            with self.subTest(case=case['id']):
                data = prepared(case)
                result = suggest_voucher_entries(data, case['company'])
                self.assertFalse(result.get('needs_review'), result.get('review_reason'))
                entries = result['entries']
                self.assertTrue(all(Decimal(str(e['amount'])) > 0 for e in entries))
                self.assertEqual(sum(Decimal(str(e['amount']))*(1 if e['is_debit'] else -1) for e in entries), 0)
                stocks = normalize_stock_items(result['stock_items'], result['voucher_type'])
                for row in stocks: StockLine.model_validate(row)
                xml = ET.fromstring(_build_voucher_xml(case['company'], result['voucher_type'], date(2026,5,20),
                    result.get('narration') or '', entries, stock_items=stocks,
                    invoice_subtype=result['invoice_subtype'], reference=data['document_number']))
                node = xml.find('.//VOUCHER')
                rows = node.findall('LEDGERENTRIES.LIST') or node.findall('ALLLEDGERENTRIES.LIST')
                rows += node.findall('ALLINVENTORYENTRIES.LIST/ACCOUNTINGALLOCATIONS.LIST')
                self.assertEqual(sum(Decimal(r.findtext('AMOUNT')) for r in rows), 0)
                self.assertEqual(len(node.findall('ALLINVENTORYENTRIES.LIST')), len(stocks))

    def test_unsupported_and_unsafe_cases_never_produce_financial_entries(self):
        for case in CASES:
            if case['expect'] != 'review' or case['id'] == 'physical_customer_return': continue
            with self.subTest(case=case['id']):
                result = suggest_voucher_entries(prepared(case), case['company'])
                self.assertTrue(result.get('needs_review'))
                self.assertFalse(result['entries'])
        for case in CASES:
            if case['expect'] == 'supporting':
                self.assertIn(source_kind(prepared(case)), SUPPORTING)

    def test_receipts_and_payments_recover_printed_reference_without_guessing(self):
        for case in CASES:
            if case['data']['document_type'] not in {'receipt','payment_voucher'} or case['id']=='missing_bank': continue
            data = prepared(case)
            self.assertEqual(data['settles_invoice_number'], case['data']['settles_invoice_number'])
            result = suggest_voucher_entries(data, case['company'])
            self.assertTrue(any(e.get('bill_ref') == data['settles_invoice_number'] for e in result['entries']))
        conflict = dict(document_type='receipt', source_text='Against invoice INV-001\nAgainst invoice INV-002')
        self.assertIsNotNone(review_reason(settlement_reference(conflict)))

    def test_discount_allocation_reconciles_to_the_cent_and_preserves_source(self):
        original = dict(document_type='sales_invoice', subtotal=3, discount_amount=1, vat_amount=.10,
            total_amount=2.10, line_items=[dict(description=str(i), quantity=1, unit_price=1, amount=1) for i in range(3)])
        result = invoice_amounts(original)
        self.assertEqual(sum(Decimal(str(x['amount'])) for x in result['line_items']), 2)
        self.assertEqual([x['allocated_document_discount'] for x in result['line_items']], [.33,.33,.34])
        self.assertEqual(original['line_items'][0]['amount'], 1)
        bad = {**original, 'line_items': original['line_items'][:2]}
        with self.assertRaises(ValueError): invoice_amounts(bad)

    def test_valid_mixed_rates_and_gross_prices_have_no_false_arithmetic_warning(self):
        for name in ('mixed_vat_rates','gross_price_inclusive','invoice_discount_goods','invoice_discount_service'):
            case = next(c for c in CASES if c['id'] == name)
            data = prepared(case)
            report = assess(data, {}, [])
            arithmetic = [s for s in report['issues'] if any(term in s for term in ('reconcile','taxable base','line totals'))]
            self.assertFalse(arithmetic, (name,arithmetic))

    async def test_direct_sales_require_available_stock_and_unambiguous_location(self):
        from app.services.trading_details import TradingDetails
        line = dict(name='Part', quantity=2, unit_price=10, per='Pcs', amount=20, ledger_name='Sales Account')
        details = TradingDetails(invoice_subtype='item_invoice', stock_items=[line])
        client = NS(tally_company='Company')
        v = NS(voucher_type='Sales',voucher_date=date(2026,5,20))
        catalog = dict(stock_items=[dict(name='Part',batchwise=False)],godowns=['Main Location'])
        with patch('app.services.linked_tally.TallyGateway.stock',new=AsyncMock(return_value={'Part':'1'})):
            with self.assertRaisesRegex(LinkedPostingError,'Insufficient'): await verify_direct_stock(client,v,details,catalog)
        with patch('app.services.linked_tally.TallyGateway.stock',new=AsyncMock(return_value={'Part':'2'})):
            await verify_direct_stock(client,v,details,catalog)
            catalog['godowns'].append('Other')
            with self.assertRaisesRegex(LinkedPostingError,'warehouse'): await verify_direct_stock(client,v,details,catalog)

    async def test_batch_sale_without_a_note_is_proved_by_exact_location(self):
        from app.services.linked_tally import InsufficientStock
        from app.services.trading_details import TradingDetails, verify_stock_readback
        from app.api.v1.tally import _build_voucher_xml
        from xml.etree.ElementTree import fromstring
        line = dict(name='Reel', quantity=4, unit_price=65, per='Pcs', amount=260, ledger_name='Sales Account',
                    godown='Main', batch='C01')
        client = NS(tally_company='Company')
        v = NS(id='v',bill_ref='SI-2',voucher_type='Sales',voucher_date=date(2026,6,13))
        catalog = dict(stock_items=[dict(name='Reel',batchwise=True)],godowns=['Main','Other'])
        def details(**change):
            return TradingDetails(invoice_subtype='item_invoice', stock_items=[{**line,**change}])
        target='app.services.linked_tally.TallyGateway.availability_issues'
        with patch(target,new=AsyncMock(return_value=[])) as check:
            await verify_direct_stock(client,v,details(),catalog)
            sent=check.await_args.args[0][0]
            self.assertEqual((sent['voucher_type'],sent['details']['date'],sent['items'][0]['godown'],sent['items'][0]['batch']),
                             ('Delivery Note','2026-06-13','Main','C01'))
            check.reset_mock()
            for bad in (dict(godown=''),dict(godown='Unknown'),dict(batch='')):
                with self.assertRaisesRegex(LinkedPostingError,'warehouse'):
                    await verify_direct_stock(client,v,details(**bad),catalog)
            check.assert_not_awaited()
        with patch(target,new=AsyncMock(return_value=[dict(message='needs 4; available 0')])):
            with self.assertRaises(InsufficientStock): await verify_direct_stock(client,v,details(),catalog)
        xml=_build_voucher_xml('Company','Sales',v.voucher_date,'',[dict(ledger_name='Buyer',amount=260,is_debit=True),
            dict(ledger_name='Sales Account',amount=260,is_debit=False)],stock_items=[line],invoice_subtype='item_invoice')
        self.assertTrue(verify_stock_readback(fromstring(xml),[line],voucher_type='Sales'))
        for old,new in (('>C01<','>C02<'),('>Main<','>Other<')):
            self.assertFalse(verify_stock_readback(fromstring(xml.replace(old,new)),[line],voucher_type='Sales'))
        plain={k:x for k,x in line.items() if k not in ('godown','batch')}
        self.assertTrue(verify_stock_readback(fromstring(xml),[plain],voucher_type='Sales'))

    async def test_refund_uses_only_the_verified_credit_balance(self):
        from app.services.bill_ledger import validate_settlement
        from fastapi import HTTPException
        from unittest.mock import MagicMock
        for kind,side in (('Payment','ar'),('Receipt','ap')):
            result=MagicMock();result.scalars.return_value.all.return_value=[]
            db=NS(execute=AsyncMock(return_value=result));client=NS(id='company',tenant_id='tenant')
            v=NS(voucher_type=kind,party_name='Party',voucher_date=date(2026,6,16),approved_entries=None,
                ledger_entries=[dict(ledger_name='Party',bill_ref='INV-1',is_debit=kind=='Payment',amount=68.25)])
            def bill(balance):
                return patch('app.services.bill_ledger.bill_rows',AsyncMock(return_value=[
                    dict(party='Party',reference='INV-1',side=side,outstanding=Decimal(balance))]))
            with bill('-68.25'): await validate_settlement(db,client,v)
            for balance in ('-68','0','68.25'):
                with bill(balance), self.assertRaises(HTTPException): await validate_settlement(db,client,v)
            result.scalars.return_value.all.return_value=[NS(party_name='Party',approved_entries=v.ledger_entries)]
            with bill('-68.25'), self.assertRaises(HTTPException): await validate_settlement(db,client,v)

