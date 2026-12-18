import unittest
from app.services.logistics_extraction import normalize_logistics_locations


class LogisticsExtractionTests(unittest.TestCase):
    def test_dispatch_and_receipt_repair_existing_footer_pairs_without_reupload(self):
        for kind, statement in (
            ("delivery_note", "Dispatched from West Depot. Sales invoice S-1. Delivery confirmed in full."),
            ("receipt_note", "Received in full against PO-1. Supplier invoice P-1. West Depot."),
        ):
            source = ("SKU\nDescription\nQuantity\nUnit\nP1\nPipe\n300\nPcs\n"
                      "E1\nElbow\n150\nPcs\nT1\nTee\n100\nPcs\n" + statement +
                      "\nFICTIONAL TEST DATA   /   NOT FOR FILING OR COMMERCIAL USE\nJUN 2026 / 1\n")
            data = self.note(source_text=source)
            data["document_type"] = kind
            fresh = normalize_logistics_locations(data)
            data["line_items"][-1].update(godown="FICTIONAL TEST DATA", batch="NOT FOR FILING OR COMMERCIAL USE")
            repaired = normalize_logistics_locations(data)
            self.assertEqual(repaired, fresh)
            self.assertEqual(normalize_logistics_locations(repaired), repaired)
            self.assertTrue(all(i.get("godown") == "West Depot" and not i.get("batch")
                                for i in repaired["line_items"]))
            self.assertEqual(data["line_items"][-1]["godown"], "FICTIONAL TEST DATA")

    def test_only_an_actual_labelled_column_can_supply_row_pairs(self):
        rows = "P1 / Pipe\n300\nPcs\nEast / A1\nE1 / Elbow\n150\nPcs\nWest / A2\nT1 / Tee\n100\nPcs\nTerms / Conditions"
        data = self.note(source_text=rows)
        self.assertFalse(any(i.get("godown") for i in normalize_logistics_locations(data)["line_items"]))
        data["source_text"] = "Code / item\nQuantity\nUnit\nGodown / batch\n" + rows.replace("Terms / Conditions","South / A3")
        result = normalize_logistics_locations(data)
        self.assertEqual([(i["godown"], i["batch"]) for i in result["line_items"]],
                         [("East","A1"), ("West","A2"), ("South","A3")])
        data["corrected_fields"] = ["line_items"]
        data["line_items"][0].update(godown="North", batch="B1")
        self.assertEqual(normalize_logistics_locations(data), data)

    def test_no_overwrite_of_a_distinct_location_or_partial_disclaimer_match(self):
        data = self.note(source_text="Received in full against PO-1. Supplier invoice P-1. West Depot.\n"
                         "Test / Not for filing")
        data["line_items"][0].update(godown="Test", batch="Real lot")
        data["line_items"][1].update(godown="East")
        rows = normalize_logistics_locations(data)["line_items"]
        self.assertEqual([i["godown"] for i in rows], ["Test", "East", "West Depot"])

    def note(self, **extra):
        return dict(document_type="receipt_note", line_items=[
            {"description": "Pipe", "quantity": 300, "godown": None, "batch": None},
            {"description": "Elbow", "quantity": 150},
            {"description": "Tee", "quantity": 100}], **extra)

    def test_printed_pair_is_recovered_for_all_lines_without_changing_quantities(self):
        source = "Consignee address\nWarehouse 21\nGodown / batch\nMain Warehouse / Primary Batch\nGoods received\n"
        original = self.note(source_text=source)
        result = normalize_logistics_locations(original)
        self.assertEqual([i['quantity'] for i in result['line_items']], [300, 150, 100])
        for row in result['line_items']:
            self.assertEqual((row['godown'], row['batch']), ('Main Warehouse', 'Primary Batch'))
        self.assertIsNone(original['line_items'][0]['godown'])

    def test_existing_document_defaults_are_used_and_line_overrides_preserved(self):
        data = self.note(godown='Main Warehouse', batch='Primary Batch')
        data['line_items'][1].update(godown='Secondary Store', batch='Lot 22')
        rows = normalize_logistics_locations(data)['line_items']
        self.assertEqual(rows[0]['godown'], 'Main Warehouse')
        self.assertEqual((rows[1]['godown'], rows[1]['batch']), ('Secondary Store', 'Lot 22'))

    def test_no_default_is_invented_from_address_or_ambiguous_pairs(self):
        for source in ('Supplier address\nMain Warehouse / Primary Batch',
                       'Godown / batch\nMain / Lot1\nGodown / batch\nSecondary / Lot2',
                       'Godown / batch\nMain / Branch / Lot1', ''):
            rows = normalize_logistics_locations(self.note(source_text=source))['line_items']
            self.assertFalse(rows[0].get('godown'))
            self.assertFalse(rows[0].get('batch'))

    def test_only_goods_notes_receive_document_location_defaults(self):
        data = self.note(godown='Main Warehouse', batch='Primary Batch')
        data['document_type'] = 'purchase_invoice'
        self.assertIsNone(normalize_logistics_locations(data)['line_items'][0]['godown'])

    def test_inline_label_and_delivery_notes_are_supported(self):
        data = self.note(source_text='Godown / batch: Secondary Store / Lot A\nGoods delivered')
        data['document_type'] = 'delivery_note'
        row = normalize_logistics_locations(data)['line_items'][0]
        self.assertEqual((row['godown'], row['batch']), ('Secondary Store', 'Lot A'))
