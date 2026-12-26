import unittest

from app.services.party_resolution import resolve_side, classify_invoice_direction


class PartyResolutionTests(unittest.TestCase):
    def test_from_issuer_and_to_recipient_headings(self):
        source = ("From / Issuer\nTo / Recipient\n"
                  "Copper Dune Workshop Supplies LLC\nWarehouse 12, Dubai\n"
                  "Dubai, UAE\nTRN 100000000004728\n"
                  "Palm Tools LLC\nOffice 4, Dubai\nDubai, UAE\nTRN 100000000004736")
        for trn, role, name in (
            ("100000000004728", "issuer", "Palm Tools LLC"),
            ("100000000004736", "buyer", "Copper Dune Workshop Supplies LLC"),
        ):
            result = resolve_side(source, trn)
            self.assertEqual((result["role"], result["counterparty_name"]), (role, name))

    def test_unrelated_slash_headings_and_missing_trn_do_not_verify(self):
        source = ("From / Issuer\nTo / Recipient\nExample LLC\n"
                  "TRN 100000000000001\nOther LLC")
        self.assertIsNone(resolve_side(source, "100000000000001")["role"])

    def test_address_after_trn_stays_with_its_own_column(self):
        source = ("From / Issuer\nTo / Recipient\n"
                  "Example LLC\nTRN 100000000000001\nWarehouse 12, Dubai, UAE\n"
                  "Palm Tools LLC\nTRN 100000000000002\nOffice 4, Dubai, UAE")
        result = resolve_side(source, "100000000000001")
        self.assertEqual(result["counterparty_name"], "Palm Tools LLC")
        self.assertNotIn("Warehouse", result["text"] if "text" in result else str(result))

    def two_column_text(self, supplier='100000000000201', buyer='100000000000001'):
        return f'''Oasis Pipe & Fittings LLC
Dubai | TRN {supplier} | accounts@example.test
Tax invoice
Supplier / invoice issuer
Buyer / bill to
Oasis Pipe & Fittings LLC
Warehouse 21, Oasis Industrial Estate, Ras Al Khor
Dubai, United Arab Emirates
TRN {supplier}
Meridian Coast Plumbing Trading LLC
Unit 14, Crescent Trade Centre, Al Quoz Industrial Area 3
Dubai, United Arab Emirates
TRN {buyer}
Code
Description
'''

    def test_adjacent_pdf_column_headings_keep_supplier_and_buyer_trns_separate(self):
        result = resolve_side(self.two_column_text(), '100000000000001')
        self.assertEqual(result['role'], 'buyer')
        self.assertEqual(result['counterparty_name'], 'Oasis Pipe & Fittings LLC')
        self.assertEqual(result['counterparty_trn'], '100000000000201')

    def test_sales_address_comes_from_buyer_block_instead_of_own_model_address(self):
        source = self.two_column_text()
        result = classify_invoice_direction({'document_type': 'sales_invoice', 'source_text': source,
            'buyer_address': 'Warehouse 21, Oasis Industrial Estate, Ras Al Khor'}, '100000000000201')
        self.assertEqual(result['buyer_address'], 'Unit 14, Crescent Trade Centre, Al Quoz Industrial Area 3')
        self.assertEqual(result['buyer_city'], 'Dubai')
        self.assertEqual(result['buyer_country'], 'United Arab Emirates')
        self.assertEqual(result['model_values']['buyer_address'], 'Warehouse 21, Oasis Industrial Estate, Ras Al Khor')

    def test_purchase_address_comes_from_supplier_block(self):
        result = classify_invoice_direction({'document_type': 'purchase_invoice', 'source_text': self.two_column_text(),
            'vendor_address': 'Our wrong address'}, '100000000000001')
        self.assertEqual(result['vendor_address'], 'Warehouse 21, Oasis Industrial Estate, Ras Al Khor')

    def test_unreadable_mailing_block_does_not_keep_an_unverified_address(self):
        source = self.two_column_text().replace('Dubai, United Arab Emirates', 'No explicit city and country')
        result = classify_invoice_direction({'document_type': 'sales_invoice', 'source_text': source,
            'buyer_address': 'Own address guessed by model'}, '100000000000201')
        self.assertIsNone(result['buyer_address'])

    def test_saving_declaration_preserves_reviewed_address_correction(self):
        from types import SimpleNamespace
        from app.api.v1.documents import _write_back_resolution
        client = SimpleNamespace(trn='100000000000201', name='Oasis', tally_company='Oasis')
        doc = SimpleNamespace(declared_side='our_sales_invoice', corrections={'buyer_address': 'Reviewed office'},
            extracted_data={'source_text': self.two_column_text(), 'buyer_address': 'Reviewed office'})
        self.assertTrue(_write_back_resolution(doc, client))
        self.assertEqual(doc.extracted_data['buyer_address'], 'Reviewed office')
        doc.corrections = {}
        self.assertTrue(_write_back_resolution(doc, client))
        self.assertEqual(doc.extracted_data['buyer_address'], 'Unit 14, Crescent Trade Centre, Al Quoz Industrial Area 3')

    def test_wrong_or_absent_own_trn_is_still_rejected(self):
        for text in (self.two_column_text(buyer='100000000000999'),
                     self.two_column_text().replace('TRN 100000000000001', ''),
                     'Buyer / bill to\nNo TRN supplied\nSupplier / invoice issuer\nOther LLC\nTRN 100000000000001'):
            self.assertIsNone(resolve_side(text, '100000000000001')['role'])

    def test_wrong_ai_sale_becomes_purchase_using_company_trn(self):
        original = {'document_type': 'sales_invoice', 'vendor_name': 'Wrong AI name',
                    'source_text': self.two_column_text(), 'line_items': [{'amount': 4000}]}
        result = classify_invoice_direction(original, '100000000000001', 'Our Company')
        self.assertEqual(result['document_type'], 'purchase_invoice')
        self.assertEqual(result['verified_declared_side'], 'supplier_invoice')
        self.assertEqual(result['vendor_name'], 'Oasis Pipe & Fittings LLC')
        self.assertEqual(result['vendor_trn'], '100000000000201')
        self.assertEqual(result['buyer_name'], 'Our Company')
        self.assertEqual(result['model_values']['document_type'], 'sales_invoice')
        self.assertEqual(original['document_type'], 'sales_invoice')
        self.assertNotIn('model_values', original)
        result['line_items'][0]['amount'] = 1
        self.assertEqual(original['line_items'][0]['amount'], 4000)

    def test_wrong_ai_purchase_becomes_sale_for_issuing_company(self):
        result = classify_invoice_direction({'document_type': 'purchase_invoice',
            'source_text': self.two_column_text()}, '100000000000201', 'Oasis Pipe & Fittings LLC')
        self.assertEqual(result['document_type'], 'sales_invoice')
        self.assertEqual(result['verified_declared_side'], 'our_sales_invoice')
        self.assertEqual(result['buyer_name'], 'Meridian Coast Plumbing Trading LLC')
        self.assertEqual(result['buyer_trn'], '100000000000001')
        self.assertEqual(result['vendor_trn'], '100000000000201')

    def test_uncertain_invoice_requires_review_instead_of_trusting_ai_verification(self):
        for text, trn in [('', '100000000000001'), (self.two_column_text(), None),
                          (self.two_column_text(), '100000000000999'),
                          (self.two_column_text(supplier='100000000000001'), '100000000000001')]:
            with self.subTest(text=text, trn=trn):
                result = classify_invoice_direction({'document_type': 'sales_invoice',
                    'source_text': text, 'verified_declared_side': 'our_sales_invoice'}, trn)
                self.assertTrue(result['invoice_direction_review'])
                self.assertNotIn('verified_declared_side', result)

    def test_non_invoice_documents_keep_their_meaning(self):
        for kind in ['receipt_note', 'delivery_note', 'debit_note',
                     'payment_voucher', 'receipt', 'other']:
            with self.subTest(kind=kind):
                result = classify_invoice_direction({'document_type': kind,
                    'source_text': self.two_column_text(), 'verified_declared_side': 'supplier_invoice'},
                    '100000000000001')
                self.assertEqual(result['document_type'], kind)
                self.assertNotIn('verified_declared_side', result)
                self.assertNotIn('invoice_direction_review', result)

    def test_purchase_order_issued_by_our_company_resolves_supplier_from_source(self):
        source = '''From / Issuer
Saffron Gate Workshop Supplies LLC
TRN 100000000000091
To / Recipient
Falcon Bridge Components LLC
TRN 100000000000002
'''
        result = classify_invoice_direction({'document_type': 'purchase_order',
            'vendor_name': 'Saffron Gate Workshop Supplies LLC',
            'vendor_trn': '100000000000091', 'source_text': source},
            '100000000000091', 'Saffron Gate Workshop Supplies LLC')
        self.assertEqual(result['document_type'], 'purchase_order')
        self.assertEqual(result['verified_declared_side'], 'purchase_order')
        self.assertEqual(result['vendor_name'], 'Falcon Bridge Components LLC')
        self.assertEqual(result['vendor_trn'], '100000000000002')
        self.assertEqual(result['buyer_name'], 'Saffron Gate Workshop Supplies LLC')
        self.assertEqual(result['buyer_trn'], '100000000000091')

    def test_purchase_order_with_our_trn_in_buyer_block_resolves_supplier(self):
        result = classify_invoice_direction({'document_type': 'purchase_order',
            'source_text': self.two_column_text()}, '100000000000001',
            'Meridian Coast Plumbing Trading LLC')
        self.assertEqual(result['document_type'], 'purchase_order')
        self.assertEqual(result['verified_declared_side'], 'purchase_order')
        self.assertEqual(result['vendor_name'], 'Oasis Pipe & Fittings LLC')
        self.assertEqual(result['vendor_trn'], '100000000000201')
        self.assertEqual(result['buyer_name'], 'Meridian Coast Plumbing Trading LLC')

    def test_existing_raw_model_values_are_preserved(self):
        result = classify_invoice_direction({'document_type': 'purchase_invoice',
            'source_text': self.two_column_text(), 'model_values': {'document_type': 'sales_invoice'}},
            '100000000000001')
        self.assertEqual(result['model_values']['document_type'], 'sales_invoice')

    def test_generated_sales_invoice_resolves_customer_trn_after_address_lines(self):
        text = """Supplier / issuer
Meridian Coast Plumbing Trading LLC
Unit 14, Crescent Trade Centre
Dubai, United Arab Emirates
TRN: 100000000000001
Buyer / bill to
Harbor Build Facilities LLC
Office 304, Harbour Square
Dubai, United Arab Emirates
TRN: 100000000000101
"""
        result = resolve_side(text, "100000000000001")
        self.assertEqual(result["role"], "issuer")
        self.assertEqual(result["counterparty_name"], "Harbor Build Facilities LLC")
        self.assertEqual(result["counterparty_trn"], "100000000000101")

    def test_generated_supplier_invoice_resolves_our_trn_in_bill_to_block(self):
        text = """Supplier / issuer
Oasis Pipe & Fittings LLC
Warehouse 21, Oasis Industrial Estate
Dubai, United Arab Emirates
TRN: 100000000000201
Buyer / bill to
Meridian Coast Plumbing Trading LLC
Unit 14, Crescent Trade Centre
Dubai, United Arab Emirates
TRN: 100000000000001
"""
        result = resolve_side(text, "100000000000001")
        self.assertEqual(result["role"], "buyer")
        self.assertEqual(result["counterparty_name"], "Oasis Pipe & Fittings LLC")
        self.assertEqual(result["counterparty_trn"], "100000000000201")

    def test_issued_by_and_issued_to_labels_automatically_correct_ai_direction(self):
        text = """Tax Invoice
Issued by
TechFlow Services LLC
Office 16, Technical Services Building, Al Karama
Dubai, United Arab Emirates
TRN: 100000000000204
Issued to
Meridian Coast Plumbing Trading LLC
Unit 14, Crescent Trade Centre, Al Quoz Industrial Area 3
Dubai, United Arab Emirates
TRN: 100000000000001
"""
        result = classify_invoice_direction({'document_type':'sales_invoice','source_text':text,
            'vendor_name':'Meridian Coast Plumbing Trading LLC','buyer_name':'TechFlow Services LLC'},
            '100000000000001','Meridian Coast Plumbing Trading LLC')
        self.assertEqual(result['document_type'],'purchase_invoice')
        self.assertEqual(result['verified_declared_side'],'supplier_invoice')
        self.assertEqual(result['vendor_name'],'TechFlow Services LLC')
        self.assertEqual(result['vendor_trn'],'100000000000204')
        self.assertEqual(result['buyer_name'],'Meridian Coast Plumbing Trading LLC')

    def test_issued_by_and_issued_to_labels_identify_our_sales_invoice(self):
        text = """Tax Invoice
Issued by
Meridian Coast Plumbing Trading LLC
Unit 14, Crescent Trade Centre, Al Quoz Industrial Area 3
Dubai, United Arab Emirates
TRN: 100000000000001
Issued to
Harbor Build Facilities LLC
Office 304, Harbour Square, Business Bay
Dubai, United Arab Emirates
TRN: 100000000000101
"""
        result = classify_invoice_direction({'document_type':'purchase_invoice','source_text':text},
            '100000000000001','Meridian Coast Plumbing Trading LLC')
        self.assertEqual(result['document_type'],'sales_invoice')
        self.assertEqual(result['verified_declared_side'],'our_sales_invoice')
        self.assertEqual(result['buyer_name'],'Harbor Build Facilities LLC')
        self.assertEqual(result['buyer_trn'],'100000000000101')


if __name__ == "__main__":
    unittest.main()
