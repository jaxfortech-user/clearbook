import unittest
from pathlib import Path

from app.services.document_intelligence import assess
from app.services.party_resolution import extract_text
from app.services.source_recovery import recover_source
from app.services.warehouse_review import proposals


class OrderReviewTests(unittest.TestCase):
    def setUp(self):
        self.data = dict(document_type="purchase_order", source_text_method="pdf_text",
            source_text="Purchase Order\nDescription Quantity Unit Price USD\nBolt set 4 12.50\n"
                        "Washers 5 2\nDeliver to Bay 9. Order total USD 60.00 excluding tax",
            currency="USD", total_amount=60, line_items=[
                dict(description="Bolt set", quantity=4, unit_price="12.50", amount=50),
                dict(description="Washers", quantity=5, unit_price=2, amount=10)])

    def test_recovery_and_preservation(self):
        report = assess(self.data, {}, [])
        self.assertEqual(report["issues"], [])
        for field in report["fields"]:
            if field["field"].endswith(".amount"):
                self.assertIn("Calculated", field["evidence"]["text"])
                field.update(reason="No exact source match", strength=0, evidence=None)
                report["issues"].append(field["field"] + ": No exact source match")
        self.assertEqual(len(report["issues"]), 2)
        report["issues"].append("Check supplier")
        result = recover_source(dict(self.data, intelligence=report), None)
        self.assertEqual(result["intelligence"]["issues"], ["Check supplier"])
        self.assertEqual(recover_source(result, None), result)
        self.assertEqual(len(report["issues"]), 3)

    def test_incomplete_and_conflicting_orders(self):
        self.data["line_items"][0].pop("amount")
        self.assertEqual(recover_source(self.data, None)["line_items"][0]["amount"], "50.00")
        for change in (dict(currency="CAD"), dict(total_amount=59), dict(is_handwritten=True),
                       dict(source_text_method="textract"), dict(corrected_fields=["currency"]),
                       dict(uncertain_fields=["line_items.1.quantity"]),
                       dict(extraction_coverage={"complete":False}),
                       dict(confidence_scores={"line_items.0.unit_price":0.5}),
                       dict(source_text=self.data["source_text"].replace("5 2", "5 3")),
                       dict(source_text=self.data["source_text"] + "\nDiscount 2")):
            with self.subTest(change=change):
                data = {**self.data, **change}
                self.assertNotIn("amount", recover_source(data, None)["line_items"][0])

    def test_warehouse_suggestions_never_select_or_override(self):
        def choice(names, mapping=None):
            return proposals({"West Warehouse":["po.pdf"]}, {"godowns": names}, mapping or {})[0]
        row = choice(["West Depot"])
        self.assertEqual(row["suggestion"], "West Depot")
        self.assertFalse(row["target"])
        self.assertIsNone(choice(["West Store","West Depot"])["suggestion"])
        self.assertIsNone(choice(["West Depot"], {"west warehouse":"Old"})["suggestion"])
        self.assertTrue(choice(["West Warehouse","West Depot"], {"west warehouse":"West Depot"})["conflict"])
        self.assertEqual(choice(["West Depot"], {"west warehouse":"West Depot"})["target"], "West Depot")

    def test_local_trial_orders(self):
        paths = list((Path(__file__).resolve().parents[2] / "output/pdf").rglob("*-PO-001.pdf"))
        if not paths:
            self.skipTest("Local trial PDFs unavailable")
        for path in paths:
            with self.subTest(path=path.name):
                prefix = path.name.split("-")[0]
                data = dict(document_type="purchase_order", source_text_method="pdf_text",
                    source_text=extract_text(path), currency="AED", total_amount=1600,
                    line_items=[dict(description=prefix+"-C40 Workshop cable reel", quantity=20, unit_price=40),
                                dict(description=prefix+"-K80 Service tool kit", quantity=10, unit_price=80)])
                result = recover_source(data, None)
                report = assess(result, {"pages":1}, [])
                self.assertEqual(report["issues"], [])
                self.assertEqual([r["amount"] for r in result["line_items"]], ["800","800"])
