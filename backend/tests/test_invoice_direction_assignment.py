import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException
from app.api.v1.documents import assign_client


class InvoiceDirectionAssignmentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch("app.services.inventory_transformations.require_editable_source",new=AsyncMock()))
        self.user = SimpleNamespace(tenant_id='tenant', role='ca_admin', email='ca@example.test')
        self.client = SimpleNamespace(id='buyer', tenant_id='tenant', trn='100000000000001',
                                      name='Buyer LLC', tally_company='Buyer LLC', parent_client_id=None)
        self.doc = SimpleNamespace(id='doc', tenant_id='tenant', client_id=None,content_hash=None,source_document_id=None,
            declared_side='our_sales_invoice', status='extracted', corrections={'invoice_number': 'Reviewed-123'},
            extracted_data={'document_type': 'sales_invoice', 'source_text':
                'Supplier / issuer\nSupplier LLC\nTRN: 100000000000002\n'
                'Buyer / bill to\nBuyer LLC\nTRN: 100000000000001'})

    def database(self):
        results = []
        for row in [self.doc, None, self.client]:
            result = MagicMock()
            result.scalar_one_or_none.return_value = row
            result.first.return_value = None
            results.append(result)
        return SimpleNamespace(execute=AsyncMock(side_effect=results), commit=AsyncMock())

    async def test_assigning_company_reclassifies_invoice_and_preserves_corrections(self):
        db = self.database()
        with patch('app.api.v1.documents.audit_log', new=AsyncMock()):
            await assign_client('doc', {'client_id': 'buyer'}, db, self.user)
        self.assertEqual(self.doc.document_type, 'purchase_invoice')
        self.assertEqual(self.doc.extracted_data['verified_declared_side'], 'supplier_invoice')
        self.assertEqual(self.doc.extracted_data['invoice_number'], 'Reviewed-123')
        self.assertIsNone(self.doc.declared_side)
        db.commit.assert_awaited_once()

    async def test_assignment_cannot_change_voucher_company(self):
        self.doc.status = 'voucher_created'
        db = self.database()
        with self.assertRaises(HTTPException) as error:
            await assign_client('doc', {'client_id': 'buyer'}, db, self.user)
        self.assertEqual(error.exception.status_code, 409)
        db.commit.assert_not_awaited()

    async def test_assignment_cannot_access_another_tenant(self):
        self.doc.tenant_id = 'other'
        db = self.database()
        with self.assertRaises(HTTPException) as error:
            await assign_client('doc', {'client_id': 'buyer'}, db, self.user)
        self.assertEqual(error.exception.status_code, 404)
        db.commit.assert_not_awaited()
