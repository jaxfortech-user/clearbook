import unittest

from app.services.party_resolution import recheck_tax_evidence, reconcile_note

OUR, OTHER = "100000048260400", "100000048260406"
SHORT = "10000048260400"
JOURNAL = f"Juniper Cove Kitchenware Trading LLC\nTRN: {OUR}\nJournal voucher\nJV-1\nDepreciation Expense\n50.00"
ORDER = JOURNAL.replace("Journal voucher", "Purchase order") + f"\nISSUED TO\nCopper Reef Wholesale LLC\nTRN: {OTHER}"


def flag(field, value=SHORT):
    return {"field": field, "value": value, "digits": len(value)}


def record(kind, text, **values):
    return dict(document_type=kind, source_text=text, source_text_method="pdf_text", **values)


class PrintedTrnTests(unittest.TestCase):
    def test_one_tax_number_on_any_document(self):
        for kind in ("journal_voucher", "contra_voucher", "bank_charges_voucher", "receipt", "purchase_invoice"):
            for reading in (SHORT, "1" + OUR, "10" + "0" * 6 + OUR[7:]):
                data = record(kind, JOURNAL, vendor_trn=reading, trn_review=[flag("vendor_trn", reading)])
                fixed = reconcile_note(data, OUR)
                self.assertEqual((fixed["vendor_trn"], fixed["trn_review"]), (OUR, []))
                self.assertEqual(fixed["model_values"]["vendor_trn"], reading)
                self.assertEqual(data["vendor_trn"], reading)
                self.assertEqual(reconcile_note(fixed, OUR), fixed)

    def test_similar_numbers_keep_their_sides(self):
        data = record("purchase_order", ORDER, vendor_trn="10000048260406", buyer_trn=SHORT,
                      trn_review=[flag("vendor_trn"), flag("buyer_trn")])
        fixed = reconcile_note(data, OUR)
        self.assertEqual((fixed["vendor_trn"], fixed["buyer_trn"], fixed["trn_review"]), (OTHER, OUR, []))

    def test_warning_ends_once_the_number_is_right(self):
        data = record("purchase_order", ORDER, vendor_trn=OTHER, buyer_trn=OUR, trn_review=[flag("buyer_trn")],
                      model_values={"buyer_trn": SHORT},
                      intelligence={"profile": {}, "fields": [], "issues": ["Other", "buyer_trn: Check tax number"]})
        fixed = recheck_tax_evidence(data, OUR)
        self.assertEqual(fixed["trn_review"], [])
        self.assertEqual(fixed["model_values"], {"buyer_trn": SHORT})
        self.assertEqual(fixed["intelligence"]["issues"], ["Other"])

    def test_uncertain_numbers_stay_held(self):
        held = [flag("vendor_trn")]
        base = record("journal_voucher", JOURNAL, vendor_trn=SHORT, trn_review=held)
        for change in (
            dict(source_text_method="textract"), dict(source_text=""), dict(source_evidence_review="Compare"),
            dict(corrected_fields=["vendor_trn"]),
            dict(vendor_trn=SHORT[:-1]),                                  # two digits missing
            dict(vendor_trn="100000048260409"),                          # a different full number
            dict(source_text=JOURNAL + f"\nSupplier TRN {SHORT}"),       # the short number is what is printed
            dict(buyer_trn=OUR),                                         # both sides would be one company
            dict(source_text=ORDER.replace(OTHER, "110000048260400")),   # two printed numbers are equally close
        ):
            data = {**base, **change}
            fixed = reconcile_note(data, OUR)
            self.assertEqual((fixed["vendor_trn"], fixed["trn_review"]), (data["vendor_trn"], held), change)

    def test_other_warnings_survive(self):
        for other in ("check", {"field": "other"}, flag("buyer_trn", "123")):
            data = record("journal_voucher", JOURNAL, vendor_trn=OUR, buyer_trn="123",
                          trn_review=[flag("vendor_trn"), other])
            self.assertEqual(reconcile_note(data, OUR)["trn_review"], [other])


if __name__ == "__main__":
    unittest.main()
