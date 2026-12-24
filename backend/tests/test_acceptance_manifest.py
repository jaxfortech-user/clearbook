import hashlib
import tempfile
import unittest
from pathlib import Path

from scripts.score_acceptance_manifest import equal, lookup, score, validate
from scripts.coverage_benchmark import score as pack_score


class AcceptanceManifestTests(unittest.TestCase):
    def test_split_and_source_integrity(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "a.pdf").write_bytes(b"source")
            row = dict(id="a", split="holdout", supplier_family="supplier",
                       source="a.pdf", sha256=hashlib.sha256(b"source").hexdigest(),
                       expected={"document_number": "A"})
            validate([row], root)
            with self.assertRaises(ValueError):
                validate([row, dict(row, id="b", split="development")], root)
            (root / "a.pdf").write_bytes(b"changed")
            with self.assertRaises(ValueError):
                validate([row], root)

    def test_missing_predictions_are_in_denominator(self):
        rows = [dict(id=str(i), split="holdout", stratum="invoice",
                     expected={"line_items.0.amount": 12.50}) for i in range(2)]
        result = score(rows, {"0": {"line_items": [{"amount": "12.50"}]}}, "holdout")
        self.assertEqual(result["strata"]["invoice"],
                         dict(documents=2, missing_predictions=1, complete=1, fields=2, matched=1,
                              workflow_labelled=0, workflow_complete=0, false_auto_approvals=0))

    def test_money_and_missing_values(self):
        self.assertTrue(equal(12.50, "12.50"))
        self.assertFalse(equal(12.50, "NaN"))
        self.assertFalse(equal(None, lookup({}, "missing")))

    def test_pack_gross_and_missing_fields(self):
        row = dict(reference="INV-1", date="2026-01-01", category="sales_invoice",
                   issuer="Seller", recipient="Buyer", gross="10.50")
        checks = pack_score(row, dict(document_number="INV-1", document_type="sales_invoice",
                                       total_amount=10.5))
        self.assertTrue(checks["gross"])
        self.assertFalse(checks["issuer"])

    def test_unsafe_automatic_post_is_counted(self):
        rows = [dict(id="a", split="holdout", expected={"document_number": "A"},
                     expected_workflow={"disposition": "review", "native_verified": False})]
        result = score(rows, {"a": {"document_number": "A",
                                   "_workflow": {"disposition": "auto_posted"}}}, "holdout")
        self.assertEqual(result["strata"]["unclassified"]["false_auto_approvals"], 1)
        self.assertEqual(result["strata"]["unclassified"]["workflow_complete"], 0)
