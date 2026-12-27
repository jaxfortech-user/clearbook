import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from fastapi import HTTPException
from app.services.credit_note_reference import normalize_credit_reference


class CreditReferenceTests(unittest.TestCase):
    def normalize(self,text,**fields):
        return normalize_credit_reference(dict(document_type='credit_note',source_text=text,**fields))

    def test_supplier_reference_is_separate_from_note_and_physical_return(self):
        data=dict(document_type='credit_note',invoice_number='FV-CN-2605-001',reference_invoice_number=None,
                  source_text='Original supplier invoice: FV-2605-201 dated 07 May 2026. '
                              'Physical return reference SRN-2605-001.')
        result=normalize_credit_reference(data)
        self.assertEqual(result['reference_invoice_number'],'FV-2605-201')
        self.assertEqual(result['invoice_number'],'FV-CN-2605-001')
        self.assertIsNone(data['reference_invoice_number'])

    def test_customer_reference_and_common_label_variants(self):
        for label in ('Original invoice:', 'Original sales invoice no.', 'Original purchase invoice number:',
                      'Invoice being credited:', 'Credit against invoice #'):
            result=self.normalize(label+'\nMC-SI-2605-002 dated 08 May 2026')
            self.assertEqual(result['reference_invoice_number'],'MC-SI-2605-002')

    def test_repeated_same_reference_is_not_ambiguous(self):
        result=self.normalize('Original invoice: INV-123\nOriginal invoice: inv-123')
        self.assertEqual(result['reference_invoice_number'],'INV-123')

    def test_missing_unlabelled_or_date_only_text_cannot_supply_a_reference(self):
        for text in ('','Physical return reference SRN-123','Invoice date: 2026-05-20',
                     'Original invoice: 2026-05-20', 'Some invoice INV-123'):
            result=self.normalize(text)
            self.assertNotIn('reference_invoice_number',result)

    def test_multiple_or_conflicting_references_need_review(self):
        for text,fields in (('Original invoice: INV-1\nOriginal invoice: INV-2',{}),
                            ('Original invoice: INV-1',dict(reference_invoice_number='INV-2'))):
            result=self.normalize(text,**fields)
            self.assertTrue(result['credit_reference_review'])

    def test_reviewer_reference_is_preserved(self):
        result=self.normalize('Original invoice: INV-1',reference_invoice_number='Reviewed-2',
                              corrected_fields=['reference_invoice_number'])
        self.assertEqual(result['reference_invoice_number'],'Reviewed-2')
        self.assertNotIn('credit_reference_review',result)

    def test_other_document_types_are_unchanged(self):
        data=dict(document_type='purchase_invoice',source_text='Original invoice: INV-1')
        self.assertEqual(normalize_credit_reference(data),data)


class ExistingCreditReferenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_existing_document_recovers_reference_before_creation_guard(self):
        from app.api.v1.documents import create_voucher_from_document
        doc=NS(id='doc',client_id='client',tenant_id='firm',status='extracted',declared_side='supplier_credit_note',corrections={},
               extracted_data=dict(document_type='credit_note',document_number='CN-123',
                                   source_text='Original supplier invoice: INV-123. Physical return SRN-1.'))
        client=NS(id='client',tenant_id='firm',trn=None,name='Company',tally_company='Company')
        db=NS(execute=AsyncMock(side_effect=[NS(scalar_one_or_none=lambda:doc),
                                           NS(first=lambda:None),
                                           NS(scalar_one_or_none=lambda:client)]),commit=AsyncMock())
        with patch('app.services.inventory_transformations.require_editable_source',new=AsyncMock()), \
             patch('app.api.v1.documents._write_back_resolution',return_value=False), \
             patch('app.api.v1.vouchers.check_duplicate_invoice',AsyncMock(return_value='existing')) as duplicate:
            # Stop at duplicate detection, after the reference guard. This
            # exercises the existing upload without creating another voucher.
            with self.assertRaises(HTTPException) as error:
                await create_voucher_from_document('doc',db,NS(tenant_id='firm',role='ca_admin'))
        self.assertEqual(error.exception.status_code,409)
        self.assertEqual(doc.extracted_data['reference_invoice_number'],'INV-123')
        duplicate.assert_awaited_once_with(db,'client','CN-123',party_name=None,voucher_type='Debit Note',tenant_id='firm')
        db.commit.assert_not_awaited()
