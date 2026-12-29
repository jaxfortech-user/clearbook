"""Printed invoice labels and zero discounts, for any company's wording."""
import unittest

from app.services.bookkeeping_policy import settlement_reference
from app.services.document_intelligence import assess, repair_wrapped_fields


def linked(text, **data):
    return settlement_reference({"document_type": "payment_voucher", "source_text": text, "document_number": "PV-9", **data})


class SettlementLabels(unittest.TestCase):
    def test_common_labels(self):
        for text in ("Related invoice AP-PI-001", "Against document: AP-PI-001", "Settles invoice no. AP-PI-001",
                     "Paid for tax invoice #AP-PI-001", "Ref bill AP-PI-001", "Refund received against AP-PI-001. Account: Bank",
                     "Against invoice AP-PI-001"):
            self.assertEqual(linked("Reference PV-9\n" + text).get("settles_invoice_number"), "AP-PI-001", text)

    def test_amounts_dates_and_own_number_are_not_invoices(self):
        for text in ("Paid for invoice 1,000.00", "Against 1000.00", "For invoice dated 5 May 2026", "Related invoice PV-9",
                     "Invoice settled\nAmount AED", "Against delivery", "Related invoice pending"):
            self.assertIsNone(linked(text).get("settles_invoice_number"), text)

    def test_two_labels_ask_and_an_existing_link_is_kept(self):
        self.assertTrue(linked("Related invoice A-1\nRelated invoice A-2").get("settlement_reference_review"))
        kept = linked("Refund against CN-1\nRelated invoice SI-1", settles_invoice_number="CN-1")
        self.assertEqual(kept["settles_invoice_number"], "CN-1")
        self.assertNotIn("settlement_reference_review", kept)


class ZeroDiscounts(unittest.TestCase):
    def data(self, **changes):
        text = "Oil 2 Ltr 45.00 90.00\nSubtotal AED 90.00\nVAT 5% AED 4.50\nTotal AED 94.50"
        return {**dict(document_type="sales_invoice", source_text=text, subtotal=90, vat_amount=4.5, total_amount=94.5,
                       discount_amount=0, line_items=[dict(description="Oil", quantity=2, unit_price=45, amount=90,
                                                           discount_amount=0)]), **changes}

    def discounts(self, report):
        return [i for i in report["issues"] if "discount" in i]

    def test_zero_is_accepted_only_when_the_sums_need_no_discount(self):
        self.assertEqual(self.discounts(assess(self.data(), {}, [])), [])
        self.assertTrue(self.discounts(assess(self.data(total_amount=84.5), {}, [])))
        self.assertTrue(self.discounts(assess(self.data(line_items=[dict(description="Oil", quantity=2, unit_price=50,
                                                                        amount=90, discount_amount=0)]), {}, [])))
        self.assertTrue(self.discounts(assess(self.data(discount_amount=7), {}, [])))

    def test_saved_extraction_is_repaired_without_touching_other_issues(self):
        old = "discount_amount: No exact source match"
        fields = [dict(field="discount_amount", value="0", reason="No exact source match", strength=0, evidence=None),
                  dict(field="vendor_trn", value="1", reason="Check tax number", strength=0, evidence=None)]
        saved = self.data(intelligence=dict(fields=fields, issues=[old, "vendor_trn: Check tax number"]))
        self.assertEqual(repair_wrapped_fields(saved)["intelligence"]["issues"], ["vendor_trn: Check tax number"])
        wrong = {**saved, "total_amount": 84.5}
        self.assertIn(old, repair_wrapped_fields(wrong)["intelligence"]["issues"])
