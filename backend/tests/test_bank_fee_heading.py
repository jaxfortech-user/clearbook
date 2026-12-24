import unittest

from app.services.document_classification import classify_source_heading


class BankFeeHeadingTests(unittest.TestCase):
    def test_named_deduction_routes_to_bank_charges(self):
        source = ("Tax invoice - bank service fee\nMonthly account fee. "
                  "Deducted from Dune Test Bank - CK-TEST-101 on 30 Nov 2026.\n")
        original = dict(document_type="purchase_invoice", source_text=source)
        result = classify_source_heading(original)
        self.assertEqual(result["document_type"], "bank_charges_voucher")
        self.assertEqual(result["bank_account"], "Dune Test Bank - CK-TEST-101")
        self.assertEqual(original["document_type"], "purchase_invoice")

    def test_fee_invoice_without_named_deduction_is_not_a_payment(self):
        original = dict(document_type="purchase_invoice",
                        source_text="Tax invoice - bank service fee\nPayment due in 30 days.")
        self.assertEqual(classify_source_heading(original)["document_type"], "purchase_invoice")

    def test_other_invoice_with_deduction_is_not_a_bank_fee(self):
        original = dict(document_type="purchase_invoice",
                        source_text="Tax invoice\nDiscount deducted from total on 30 Nov 2026.")
        self.assertEqual(classify_source_heading(original)["document_type"], "purchase_invoice")
