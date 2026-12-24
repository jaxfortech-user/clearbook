"""Independent accounting outcomes and negative source/review boundaries."""
import copy,unittest,tempfile
from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock,MagicMock,patch
from app.services.extended_accounting import AccountingTerms,BillAllocation,prepare_source,finish_suggestion,source_hash,reviewed_terms,settlement_fx
from app.services.ai_extraction_service import suggest_voucher_entries,finish_extraction
from app.services.party_resolution import resolve_side
from app.services.document_bundles import PageRange,split_pdf

def source(**changes):
    return dict(document_type='sales_invoice',document_number='INV-1',document_date='2026-05-02',currency='AED',
        vendor_name='Own',buyer_name='Customer LLC',subtotal=100,vat_amount=5,vat_rate=5,total_amount=105,
        invoice_subtype='accounting_invoice',expense_type='service',line_items=[dict(description='Consulting',quantity=1,unit='Job',unit_price=100,amount=100,vat_rate=5)],**changes)

def calculate(data,terms):
    data,context=prepare_source(data,terms)
    result=finish_suggestion(suggest_voucher_entries(data,'Own'),data,terms,context)
    assert not result.get('needs_review'),result
    return data,result,context

class ExtendedAccountingTests(unittest.IsolatedAsyncioTestCase):
    def test_usd_conversion_keeps_source_and_produces_balanced_aed(self):
        data=source();data['currency']='USD'
        converted,result,context=calculate(data,AccountingTerms(source_currency='USD',aed_per_unit='3.6725',rate_date=date(2026,5,2),rate_evidence='Independent reviewed tax-point rate'))
        self.assertEqual(result['currency'],'AED');self.assertEqual(result['total_amount'],385.61)
        self.assertEqual(context['source_total'],'105');self.assertEqual(data['currency'],'USD')
        self.assertEqual(converted['vat_amount'],18.36)
        with self.assertRaises(ValueError):prepare_source(data,AccountingTerms(source_currency='USD',aed_per_unit=3.6,rate_date=date(2026,5,1),rate_evidence='Wrong date'))

    def test_reverse_charge_partial_recovery_has_no_supplier_tax(self):
        data=source();data.update(document_type='purchase_invoice',vendor_name='Foreign supplier',buyer_name='Own',vat_amount=0,total_amount=100,tax_treatment='reverse_charge',source_text='Reverse charge service')
        terms=AccountingTerms(tax_treatment='reverse_charge_services',tax_basis_evidence='Reviewed service import and eligibility',reverse_charge_rate=5,recoverable_fraction='.5',input_tax_ledger='Input VAT 5.00%',output_tax_ledger='Output VAT 5.00%',nonrecoverable_tax_ledger='Nonrecoverable VAT',reviewed_expense_ledger='Professional Fees')
        converted,result,context=calculate(data,terms)
        values={e['ledger_name']:D(str(e['amount'])) for e in result['entries']}
        self.assertEqual(values['Foreign supplier'],100)
        self.assertEqual(values['Input VAT 5.00%'],D('2.5'));self.assertEqual(values['Output VAT 5.00%'],5)
        self.assertEqual(values['Nonrecoverable VAT'],D('2.5'));self.assertEqual(context['debit_total'],'105.0')
        self.assertEqual(data['source_text'],'Reverse charge service')

    def test_combined_payment_uses_each_reviewed_reference_and_amount(self):
        data=source();data.update(document_type='payment_voucher',vendor_name='Supplier',buyer_name='Own',subtotal=100,total_amount=100,vat_amount=0,bank_account='Operating Bank',source_text='Against invoice A-1 30\nAgainst invoice A-2 70',line_items=[])
        terms=AccountingTerms(allocations=[dict(reference='A-1',amount=30),dict(reference='A-2',amount=70)])
        _,result,_=calculate(data,terms)
        self.assertEqual({e['bill_ref']:e['amount'] for e in result['entries'] if e.get('bill_ref')},{'A-1':30,'A-2':70})
        with self.assertRaises(ValueError):prepare_source(data,AccountingTerms(allocations=[dict(reference='UNPRINTED-3',amount=100)]))

    def test_landed_costs_allocate_exact_cents_without_changing_source(self):
        data=source();data.update(document_type='purchase_invoice',vendor_name='Supplier LLC',buyer_name='Own',subtotal=100,vat_amount=5.5,total_amount=115.5,additional_charges=[dict(kind='freight',amount=10)],line_items=[dict(description='Part A',quantity=1,unit='Nos',unit_price=30,amount=30,vat_rate=5),dict(description='Part B',quantity=1,unit='Nos',unit_price=70,amount=70,vat_rate=5)])
        converted,result,_=calculate(data,AccountingTerms(freight_allocation='value'))
        self.assertEqual([l['amount'] for l in converted['line_items']],[33,77])
        self.assertEqual(sum(D(str(l['amount'])) for l in result['stock_items']),110)
        self.assertEqual(data['line_items'][0]['amount'],30)
        with self.assertRaises(ValueError):prepare_source(data,AccountingTerms())

    def test_retention_is_separate_from_invoice_revenue_and_tax(self):
        _,result,_=calculate(source(),AccountingTerms(retention_amount=10,retention_ledger='Retention Receivable',retention_due=date(2026,12,31),retention_evidence='Reviewed certificate'))
        values={e['ledger_name']:e['amount'] for e in result['entries']}
        self.assertEqual(values['Customer LLC'],95);self.assertEqual(values['Retention Receivable'],10)
        self.assertEqual(values['Output VAT 5%'],5)

    def test_advance_is_a_liability_instead_of_revenue(self):
        data=source();data.update(document_type='receipt',bank_account='Bank',vat_amount=0,total_amount=100,subtotal=100,line_items=[])
        _,result,context=calculate(data,AccountingTerms(transaction_kind='advance_receipt',advance_ledger='Customer Advances',advance_reference='ADV-1'))
        self.assertEqual([(e['ledger_name'],e['is_debit'],e['amount']) for e in result['entries']],[('Bank',True,100),('Customer Advances',False,100)])
        self.assertEqual(context['advance_reference'],'ADV-1')

    async def test_foreign_settlement_books_realized_exchange_difference(self):
        data=source();data.update(document_type='receipt',currency='USD',subtotal=20,total_amount=20,vat_amount=0,bank_account='Bank',line_items=[],settles_invoice_number='INV-1',source_text='Against invoice INV-1')
        terms=AccountingTerms(source_currency='USD',aed_per_unit='3.7',rate_date=date(2026,5,2),rate_evidence='Reviewed receipt rate',forex_gain_ledger='Realised FX Gain',forex_loss_ledger='Realised FX Loss')
        converted,result,context=calculate(data,terms);context['calculation_source']=converted
        bill=dict(party='Customer LLC',reference='INV-1',source_currency='USD',foreign_outstanding='100',aed_per_unit='3.6',outstanding='360')
        with patch('app.services.bill_ledger.bill_rows',AsyncMock(return_value=[bill])):
            result=await settlement_fx(None,None,result,terms,context)
        self.assertEqual({e['ledger_name']:e['amount'] for e in result['entries']},{'Bank':74,'Customer LLC':72,'Realised FX Gain':2})
        self.assertEqual(context['foreign_allocations'][0]['amount'],'20')

    def test_review_cannot_survive_source_or_company_change(self):
        doc=NS(extracted_data=source(),content_hash='bytes',corrections=None,accounting_review=None)
        client=NS(id='one',tenant_id='tenant',tally_setup=dict(company_guid='guid'))
        doc.accounting_review=dict(source_hash=source_hash(doc),source_hash_version=3,client_id='one',tenant_id='tenant',company_guid='guid',terms=AccountingTerms().model_dump(mode='json'))
        self.assertIsNotNone(reviewed_terms(doc,client))
        doc.extracted_data['total_amount']=106
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):reviewed_terms(doc,client)
        doc.extracted_data['total_amount']=105;client.id='other'
        with self.assertRaises(HTTPException):reviewed_terms(doc,client)

    def test_arabic_labels_and_digits_resolve_company_without_translating_names(self):
        text='المورد\nشركة المورد\nرقم التسجيل الضريبي: ١٠٠٠٠٠٠٠٠٠٠٠٠٠٢\nالمشتري\nشركتنا\nالرقم الضريبي: ١٠٠٠٠٠٠٠٠٠٠٠٠٠١'
        result=resolve_side(text,'100000000000001')
        self.assertEqual(result['role'],'buyer');self.assertEqual(result['counterparty_name'],'شركة المورد')
        self.assertEqual(result['counterparty_trn'],'100000000000002')

    def test_bundle_boundaries_require_complete_nonoverlapping_page_coverage(self):
        import pymupdf
        with tempfile.NamedTemporaryFile(suffix='.pdf') as f:
            with pymupdf.open() as pdf:
                for i in range(3):pdf.new_page().insert_text((30,30),f'Page {i+1}')
                pdf.save(f.name)
            chunks=split_pdf(f.name,[PageRange(first=1,last=2),PageRange(first=3,last=3)])
            self.assertEqual([x[0] for x in chunks],['1-2','3-3'])
            for bad in [[PageRange(first=1,last=2)],[PageRange(first=1,last=3),PageRange(first=3,last=3)]]:
                with self.assertRaises(ValueError):split_pdf(f.name,bad)


class MultiPageExtractionTests(unittest.TestCase):
    def test_every_page_group_contributes_rows_and_conflicting_identity_holds(self):
        from app.services.ai_extraction_service import merge_page_chunks
        groups=[dict(document_number='INV-1',currency='AED',total_amount=105,overall_confidence=.9,
            processed_page_range=[1,8],line_items=[dict(description='First group',amount=40)]),
            dict(document_number='INV-1',currency='AED',total_amount=105,overall_confidence=.85,
            processed_page_range=[9,10],line_items=[dict(description='Last group',amount=60)])]
        result=merge_page_chunks(groups)
        self.assertEqual(len(result['line_items']),2);self.assertEqual(result['page_groups'],[[1,8],[9,10]])
        self.assertFalse(result['multiple_invoices'])
        groups[1]['document_number']='OTHER'
        self.assertTrue(merge_page_chunks(groups)['multiple_invoices'])
    def test_statement_identity_conflict_is_not_merged(self):
        from app.services.ai_extraction_service import merge_page_chunks
        with self.assertRaises(ValueError):merge_page_chunks([dict(account_number='A'),dict(account_number='B')],bank_statement=True)


class BilingualPartyTests(unittest.TestCase):
    def test_bilingual_labels_in_either_order_and_arabic_indic_trns(self):
        for seller,buyer in [('Supplier / المورد','المشتري / Buyer'),('المورد / Supplier','Buyer / المشتري')]:
            text=f'{seller}\nOwn LLC\nTRN: ١٠٠٠٠٠٠٠٠٠٠٠٠٠١\n{buyer}\nCustomer LLC\nTRN: ١٠٠٠٠٠٠٠٠٠٠٠٠٠٢'
            result=resolve_side(text,'100000000000001')
            self.assertEqual(result['role'],'issuer');self.assertEqual(result['counterparty_name'],'Customer LLC')
            self.assertEqual(result['counterparty_trn'],'100000000000002')
