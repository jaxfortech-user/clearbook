import copy
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from fastapi import HTTPException
from app.services.party_resolution import classify_invoice_direction
from app.services.ai_extraction_service import suggest_voucher_entries
from app.api.v1.documents import get_document, _apply_declared_side


def credit_text(issuer='100000000000202', recipient='100000000000001', heading='Credit issued to buyer'):
    return f'''Supplier LLC
Dubai | TRN {issuer} | accounts@example.test
Supplier credit note
Credit note issuer
Supplier LLC
Warehouse 6, Trade Park
Sharjah, United Arab Emirates
TRN: {issuer}
{heading}
Buyer LLC
Unit 14, Industrial Area
Dubai, United Arab Emirates
TRN: {recipient}
'''


class CreditNoteDirectionTests(unittest.TestCase):
    def data(self,source=None):
        return dict(document_type='credit_note',source_text=source or credit_text(),
                    vendor_name='Wrong Seller',buyer_name='Wrong Buyer',
                    total_amount=56.7,subtotal=54,vat_amount=2.7,vat_rate=5,
                    reference_invoice_number='INV-9')

    def test_supplier_credit_uses_buyer_trn_and_preserves_note_kind(self):
        original=self.data()
        before=copy.deepcopy(original)
        result=classify_invoice_direction(original,'100000000000001','Buyer LLC')
        self.assertEqual(result['verified_declared_side'],'supplier_credit_note')
        self.assertEqual(result['document_type'],'credit_note')
        self.assertEqual(result['vendor_name'],'Supplier LLC')
        self.assertEqual(result['vendor_address'],'Warehouse 6, Trade Park')
        self.assertEqual(result['reference_invoice_number'],'INV-9')
        self.assertEqual(original,before)
        suggestion=suggest_voucher_entries(result,own_company='Buyer LLC')
        self.assertEqual(suggestion['voucher_type'],'Debit Note')
        self.assertEqual([(e['is_debit'],e['amount']) for e in suggestion['entries']],
                         [(True,56.7),(False,54),(False,2.7)])

    def test_issued_credit_uses_issuer_trn_with_all_recipient_headings(self):
        for heading in ('Credit issued to','Credit issued to buyer','Credit issued to customer','Buyer / bill to'):
            result=classify_invoice_direction(self.data(credit_text(heading=heading)),
                                               '100000000000202','Supplier LLC')
            self.assertEqual(result['verified_declared_side'],'our_credit_note')
            self.assertEqual(result['buyer_name'],'Buyer LLC')
            self.assertEqual(result['buyer_address'],'Unit 14, Industrial Area')
            self.assertEqual(suggest_voucher_entries(result,own_company='Supplier LLC')['voucher_type'],'Credit Note')

    def test_missing_conflicting_or_unrelated_trn_requires_review(self):
        for source,trn in (('', '100000000000001'),(credit_text(),'100000000000999'),
                           (credit_text(),'bad'),(credit_text(issuer='100000000000001'),'100000000000001')):
            result=classify_invoice_direction({**self.data(),'source_text':source,
                'verified_declared_side':'our_credit_note'},trn)
            self.assertNotIn('verified_declared_side',result)
            self.assertTrue(result['invoice_direction_review'])

    def test_server_still_rejects_wrong_reviewed_declaration(self):
        client=NS(trn='100000000000001',name='Buyer LLC',tally_company='Buyer LLC')
        doc=NS(extracted_data=self.data(),declared_side='our_credit_note')
        with self.assertRaises(HTTPException):
            _apply_declared_side(doc,client)
        doc.declared_side='supplier_credit_note'
        self.assertEqual(_apply_declared_side(doc,client)['vendor_name'],'Supplier LLC')


class ExistingCreditNoteTests(unittest.IsolatedAsyncioTestCase):
    async def test_refresh_suggests_verified_direction_without_rewriting_document(self):
        doc=NS(tenant_id='firm',client_id='client',status='extracted',corrections={},
               declared_side='our_credit_note',extracted_data=CreditNoteDirectionTests().data())
        client=NS(trn='100000000000001',name='Buyer LLC',tally_company='Buyer LLC')
        db=NS(execute=AsyncMock(side_effect=[NS(scalar_one_or_none=lambda:doc),
                                           NS(scalar_one_or_none=lambda:client)]),commit=AsyncMock())
        before=copy.deepcopy(doc.extracted_data)
        with patch('app.api.v1.documents._doc_to_dict',return_value={'declared_side':doc.declared_side}),patch('app.services.inventory_transformations.source_is_protected',new=AsyncMock(return_value=False)):
            result=await get_document('doc',db,NS(tenant_id='firm', role='staff'))
        self.assertEqual(result['extracted_data']['verified_declared_side'],'supplier_credit_note')
        self.assertEqual(doc.extracted_data,before)
        self.assertEqual(doc.declared_side,'our_credit_note')
        db.commit.assert_not_awaited()
        self.assertIn('clients.tenant_id',str(db.execute.await_args.args[0]))
