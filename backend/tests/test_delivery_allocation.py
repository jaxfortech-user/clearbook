import asyncio
import unittest
from types import SimpleNamespace

from app.services.delivery_allocation import allocate_delivery_notes


def source_note(number, date, pipe_qty, elbow_qty, *, related="INV-1", godown="Main Warehouse", batch="Primary Batch"):
    return SimpleNamespace(
        id=number,
        tenant_id="tenant-1",
        client_id="client-1",
        document_type="delivery_note",
        status="extracted",
        extracted_data={
            "document_type": "delivery_note",
            "related_invoice_number": related,
            "delivery_note_number": number,
            "document_date": date,
            "godown": godown,
            "batch": batch,
            "line_items": [
                {"description": "PVC pressure pipe 25 mm", "quantity": pipe_qty, "unit": "Metre"},
                {"description": "PVC elbow 25 mm", "quantity": elbow_qty, "unit": "Pcs"},
            ],
        },
    )


class FakeScalars:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return self.rows


class FakeResult:
    def __init__(self, rows):
        self.rows = rows

    def scalars(self):
        return FakeScalars(self.rows)


class FakeDb:
    def __init__(self, rows):
        self.rows = rows

    async def execute(self, _query):
        return FakeResult(self.rows)


class DeliveryAllocationTests(unittest.TestCase):
    def setUp(self):
        self.invoice = SimpleNamespace(id="invoice-doc", tenant_id="tenant-1", client_id="client-1")
        self.invoice_data = {
            "document_number": "INV-1",
            "delivery_notes": [
                {"delivery_note_no": "DN-A", "date": "2026-05-06"},
                {"delivery_note_no": "DN-B", "date": "2026-05-12"},
                {"delivery_note_no": "DN-C", "date": "2026-05-19"},
            ],
        }
        self.stock_items = [
            {"name": "PVC pressure pipe 25 mm", "quantity": 100, "per": "Metre"},
            {"name": "PVC elbow 25 mm", "quantity": 60, "per": "Pcs"},
        ]

    def allocate(self, rows):
        return asyncio.run(allocate_delivery_notes(FakeDb(rows), self.invoice, self.invoice_data, self.stock_items))

    def test_matches_notes_and_allocates_each_invoice_line_by_source_quantity(self):
        rows = [
            source_note("DN-A", "2026-05-06", 40, 20),
            source_note("DN-B", "2026-05-12", 35, 20),
            source_note("DN-C", "2026-05-19", 25, 20),
            source_note("DN-OTHER", "2026-05-21", 100, 60, related="INV-OTHER"),
        ]

        notes, ready, message = self.allocate(rows)

        self.assertTrue(ready, message)
        self.assertEqual([note["delivery_note_no"] for note in notes], ["DN-A", "DN-B", "DN-C"])
        self.assertEqual(
            [allocation["quantity"] for note in notes for allocation in note["allocations"]],
            ["40", "20", "35", "20", "25", "20"],
        )
        self.assertTrue(all(allocation["godown"] == "Main Warehouse" for note in notes for allocation in note["allocations"]))

    def test_matches_human_item_label_when_source_line_also_contains_sku(self):
        rows = [
            source_note("DN-A", "2026-05-06", 40, 20),
            source_note("DN-B", "2026-05-12", 35, 20),
            source_note("DN-C", "2026-05-19", 25, 20),
        ]
        rows[0].extracted_data["line_items"][0]["description"] = "PVC25 / PVC pressure pipe 25 mm"

        notes, ready, message = self.allocate(rows)

        self.assertTrue(ready, message)
        self.assertEqual(notes[0]["allocations"][0]["quantity"], "40")

    def test_missing_delivery_document_does_not_guess_remaining_quantity(self):
        notes, ready, message = self.allocate([source_note("DN-A", "2026-05-06", 40, 20)])

        self.assertFalse(ready)
        self.assertEqual(notes, [])
        self.assertIn("DN-B, DN-C", message)

    def test_totals_that_do_not_match_invoice_are_rejected(self):
        rows = [
            source_note("DN-A", "2026-05-06", 40, 20),
            source_note("DN-B", "2026-05-12", 35, 20),
            source_note("DN-C", "2026-05-19", 24, 20),
        ]

        notes, ready, message = self.allocate(rows)

        self.assertFalse(ready)
        self.assertEqual(notes, [])
        self.assertIn("total 99", message)

    def test_conflicting_printed_dispatch_location_requires_review(self):
        self.invoice_data["delivery_notes"] = []
        note = source_note("DN-1", "2026-05-01", 100, 60)
        note.extracted_data["source_text"] = "Dispatched from East. Sales invoice INV-1."
        notes, ready, reason = self.allocate([note])
        self.assertFalse(ready)
        self.assertIn("Conflicting stock locations", reason)

    def test_missing_stock_location_is_left_for_live_company_review(self):
        rows = [source_note("DN-A","2026-05-06",40,20,godown=None,batch=None),
                source_note("DN-B","2026-05-12",35,20),source_note("DN-C","2026-05-19",25,20)]
        notes, ready, message = self.allocate(rows)
        self.assertTrue(ready, message)
        self.assertEqual(notes[0]["allocations"][0]["godown"], "")
        self.assertEqual(notes[0]["allocations"][0]["batch"], "")

    def test_purchase_receipts_use_the_same_quantity_reconciliation(self):
        row = source_note("RN-A","2026-05-06",100,60)
        row.document_type = "receipt_note"
        row.extracted_data["document_type"] = "receipt_note"
        row.extracted_data["receipt_note_number"] = "RN-A"
        data = {"document_number":"INV-1", "receipt_notes":[{"receipt_note_no":"RN-A","date":"2026-05-06"}]}
        notes,ready,message = asyncio.run(allocate_delivery_notes(FakeDb([row]),self.invoice,data,self.stock_items,purchase=True))
        self.assertTrue(ready,message)
        self.assertEqual(notes[0]["receipt_note_no"],"RN-A")
        self.assertNotIn("delivery_note_no",notes[0])

if __name__ == "__main__": unittest.main()
