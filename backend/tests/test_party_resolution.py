import unittest

from app.services.party_resolution import resolve_side


class PartyResolutionTests(unittest.TestCase):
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

    def test_wrong_or_absent_own_trn_is_still_rejected(self):
        for text in (self.two_column_text(buyer='100000000000999'),
                     self.two_column_text().replace('TRN 100000000000001', ''),
                     'Buyer / bill to\nNo TRN supplied\nSupplier / invoice issuer\nOther LLC\nTRN 100000000000001'):
            self.assertIsNone(resolve_side(text, '100000000000001')['role'])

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


if __name__ == "__main__":
    unittest.main()
