import unittest
from app.services.logistics_extraction import normalize_logistics_locations


class LogisticsExtractionTests(unittest.TestCase):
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
