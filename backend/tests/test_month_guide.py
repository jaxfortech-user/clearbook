import re
import unittest
from datetime import datetime
from types import SimpleNamespace

from app.services.month_guide import LABELS, PLAIN, explain, missing_numbers


def doc(**changes):
    return SimpleNamespace(**{**dict(id="d", status="needs_review", source_document_id=None, corrections=None, declared_side=None,
        content_hash="h", updated_at=datetime(2026, 5, 1), extracted_data={}), **changes})


class MissingNumbers(unittest.TestCase):
    def check(self, numbers, wanted, known=(), month="2026-04"):
        self.assertEqual(missing_numbers(numbers, [*numbers, *known], month), wanted)

    def test_breaks_in_a_running_number(self):
        self.check(["PAY-2604-001", "PAY-2604-002", "PAY-2604-004"], {"PAY-2604-": ["PAY-2604-003"]})
        self.check(["PAY-2604-002", "PAY-2604-003"], {"PAY-2604-": ["PAY-2604-001"]})
        self.check(["INV/9", "INV/11", "INV/12"], {"INV/": ["INV/10"]})
        self.check(["MC-004", "MC-004B", "MC-005", "MC-006"], {})

    def test_no_false_alarm(self):
        self.check(["SI-41", "SI-42"], {})                       # the earlier numbers belong to earlier months
        self.check(["PV-1", "PV-3"], {}, known=["pv-2"])          # filed under another month
        self.check(["R-10", "R-9500"], {})                       # not a running number
        self.check(["R-1", "R-50000"], {})
        self.check(["JV-1"], {})
        self.check(["", "Rent"], {})


class PlainWords(unittest.TestCase):
    def test_every_known_stop_has_a_question_and_a_reason(self):
        for text, title, why, fields in PLAIN:
            self.assertTrue(title.endswith("?"), title)
            self.assertTrue(why.endswith("."), why)
            self.assertNotRegex(title + why, r"(?i)voucher|ledger|extract|reconcil|fingerprint|capitali[sz]e|proposal")
            self.assertTrue(set(fields or ()) <= set(LABELS), fields)
            self.assertEqual(text, text.casefold())

    def test_field_review_shows_the_weak_readings_and_can_be_confirmed(self):
        source = doc(extracted_data={"document_number": "A-1", "total_amount": 10.5, "line_items": [{"quantity": 3}],
            "intelligence": {"issues": [], "fields": [
                {"field": "document_number", "strength": 60, "evidence": {}}, {"field": "total_amount", "strength": 100, "evidence": {"text": "10.5"}},
                {"field": "line_items.0.quantity", "strength": 40, "evidence": {"text": "3"}}, {"field": "vendor_address", "strength": 1}]}})
        ask = explain(source, {"message": "The extracted document needs a field review before batch approval. Check vendor_trn."})
        self.assertEqual(ask["title"], "Did Jaxfor read this document correctly?")
        self.assertTrue(ask["confirm"])
        self.assertEqual(ask["fields"], [dict(name="invoice_number", label="Document number", value="A-1"),
                                         dict(name="line_items.0.quantity", label="Line 1 quantity", value="3")])

    def test_tax_number_shows_only_the_flagged_side(self):
        source = doc(extracted_data={"vendor_trn": "1", "buyer_trn": "2", "trn_review": [{"field": "buyer_trn"}]})
        ask = explain(source, {"message": "Review the supporting document TRN before using its evidence"})
        self.assertEqual([f["name"] for f in ask["fields"]], ["buyer_trn"])
        self.assertFalse(ask["confirm"])

    def test_an_unknown_stop_keeps_its_own_message(self):
        ask = explain(doc(), {"message": "Something new happened."})
        self.assertEqual((ask["title"], ask["why"], ask["fields"]), (None, None, []))

    def test_shared_and_unread_sources_are_not_edited_here(self):
        for change in (dict(source_document_id="other"), dict(status="failed")):
            self.assertEqual(explain(doc(extracted_data={"document_date": "2026-05-01"}, **change),
                                     {"message": "Verify document date before preparation."})["fields"], [])


if __name__ == "__main__":
    unittest.main()
