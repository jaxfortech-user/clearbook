import unittest

from app.services.party_resolution import resolve_side


class PartyResolutionTests(unittest.TestCase):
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
