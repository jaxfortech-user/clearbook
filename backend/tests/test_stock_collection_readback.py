import unittest
import copy
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree as ET
from app.services.linked_tally import TallyGateway, LinkedPostingError


class StockCollectionReadbackTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.gateway = TallyGateway(SimpleNamespace(), 'Company', date(2026, 5, 6), date(2026, 5, 8))
        self.gateway.object = AsyncMock(side_effect=AssertionError('StockItem Object export must not be called'))
        self.opening = ET.fromstring('<STOCKITEM NAME="Valve"><BASEUNITS>Pcs</BASEUNITS>'
            '<OPENINGBALANCE>10 Pcs</OPENINGBALANCE><BATCHALLOCATIONS.LIST>'
            '<GODOWNNAME>Main Warehouse</GODOWNNAME><BATCHNAME>Primary Batch</BATCHNAME>'
            '<OPENINGBALANCE>10 Pcs</OPENINGBALANCE></BATCHALLOCATIONS.LIST></STOCKITEM>')
        self.closing = ET.fromstring('<STOCKITEM NAME="Valve"><BASEUNITS>Pcs</BASEUNITS><CLOSINGBALANCE>90 Pcs</CLOSINGBALANCE></STOCKITEM>')
        self.gateway.collection = AsyncMock(side_effect=lambda name, *args, **kwargs:
            [self.opening] if name == 'OpeningStock' else [self.closing])
        self.gateway._vouchers = AsyncMock(return_value=[ET.fromstring(
            '<VOUCHER><DATE>20260507</DATE><ALLINVENTORYENTRIES.LIST><STOCKITEMNAME>Valve</STOCKITEMNAME>'
            '<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><BATCHALLOCATIONS.LIST>'
            '<GODOWNNAME>Main Warehouse</GODOWNNAME><BATCHNAME>Primary Batch</BATCHNAME>'
            '<ACTUALQTY>80 Pcs</ACTUALQTY></BATCHALLOCATIONS.LIST></ALLINVENTORYENTRIES.LIST></VOUCHER>')])
        self.item = {'name': 'Valve', 'quantity': '25', 'per': 'Pcs', 'godown': 'Main Warehouse', 'batch': 'Primary Batch'}
        self.plan = [{'number': 'DN-1', 'voucher_type': 'Delivery Note', 'details': {'date': '2026-05-08'}, 'items': [self.item]}]

    async def test_sales_availability_reads_openings_and_closing_through_collections(self):
        self.assertEqual(await self.gateway.availability_issues(self.plan), [])
        self.assertEqual(self.gateway.collection.await_count, 2)
        for call in self.gateway.collection.await_args_list:
            self.assertNotIn('BatchAllocations.*', call.args[2])
            self.assertNotIn('BatchAllocations.Name', call.args[2])
        self.assertFalse(self.gateway.collection.await_args_list[0].kwargs['dated'])
        self.assertTrue(self.gateway.collection.await_args_list[1].kwargs['dated'])
        self.gateway.object.assert_not_awaited()

    async def test_receipt_after_delivery_date_cannot_supply_earlier_delivery(self):
        self.plan[0]['details']['date'] = '2026-05-06'
        result = await self.gateway.availability_issues(self.plan)
        self.assertEqual(result[0]['code'], 'insufficient_stock')
        self.assertIn('verified available 10', result[0]['message'])

    async def test_history_must_still_reconcile_to_closing_stock(self):
        self.closing.find('CLOSINGBALANCE').text = '89 Pcs'
        with self.assertRaisesRegex(LinkedPostingError, 'does not reconcile'):
            await self.gateway.availability_issues(self.plan)

    async def test_history_requests_full_native_voucher_and_nested_batch_allocations(self):
        self.assertEqual(await self.gateway.availability_issues(self.plan), [])
        fetch = self.gateway._vouchers.await_args.args[2]
        self.assertEqual(fetch.split(',')[0], '*')
        self.assertIn('AllInventoryEntries.BatchAllocations.*', fetch)

    async def test_nonzero_movement_without_direction_is_rejected(self):
        line = self.gateway._vouchers.return_value[0].find('ALLINVENTORYENTRIES.LIST')
        line.remove(line.find('ISDEEMEDPOSITIVE'))
        with self.assertRaisesRegex(LinkedPostingError, 'omitted the movement direction'):
            await self.gateway.availability_issues(self.plan)

    async def test_missing_batch_actual_quantity_cannot_be_replaced_with_billed_quantity(self):
        line = self.gateway._vouchers.return_value[0].find('ALLINVENTORYENTRIES.LIST')
        ET.SubElement(line, 'ACTUALQTY').text = '80 Pcs'
        batch = line.find('BATCHALLOCATIONS.LIST')
        batch.find('ACTUALQTY').tag = 'BILLEDQTY'
        with self.assertRaisesRegex(LinkedPostingError, 'omitted a batch movement quantity'):
            await self.gateway.availability_issues(self.plan)

    async def test_invoice_with_zero_physical_quantity_does_not_move_stock_twice(self):
        invoice = ET.fromstring('<VOUCHER><DATE>20260507</DATE><ALLINVENTORYENTRIES.LIST>'
            '<STOCKITEMNAME>Valve</STOCKITEMNAME><ACTUALQTY>0 Pcs</ACTUALQTY>'
            '<BATCHALLOCATIONS.LIST><ACTUALQTY>0 Pcs</ACTUALQTY><BILLEDQTY>80 Pcs</BILLEDQTY>'
            '</BATCHALLOCATIONS.LIST></ALLINVENTORYENTRIES.LIST></VOUCHER>')
        self.gateway._vouchers.return_value.append(invoice)
        self.assertEqual(await self.gateway.availability_issues(self.plan), [])

    def add_linked_invoice(self, invoice_kind='Purchase', note_kind='Receipt Note', tracking='tracked-receipt'):
        note = self.gateway._vouchers.return_value[0]
        ET.SubElement(note, 'VOUCHERTYPENAME').text = note_kind
        ET.SubElement(note.find('.//BATCHALLOCATIONS.LIST'), 'TRACKINGNUMBER').text = tracking
        invoice = copy.deepcopy(note)
        invoice.find('VOUCHERTYPENAME').text = invoice_kind
        self.gateway._vouchers.return_value.append(invoice)
        return note, invoice

    async def test_native_receipt_and_invoice_same_actual_qty_count_stock_once(self):
        self.opening.find('OPENINGBALANCE').text = '80 Pcs'
        self.opening.find('BATCHALLOCATIONS.LIST/OPENINGBALANCE').text = '80 Pcs'
        self.closing.find('CLOSINGBALANCE').text = '160 Pcs'
        self.add_linked_invoice()
        self.assertEqual(await self.gateway.availability_issues(self.plan), [])

    async def test_native_delivery_and_sales_invoice_count_stock_once(self):
        self.add_linked_invoice(invoice_kind='Sales', note_kind='Delivery Note')
        for node in self.gateway._vouchers.return_value:
            node.find('.//ISDEEMEDPOSITIVE').text = 'No'
        self.opening.find('OPENINGBALANCE').text = '160 Pcs'
        self.opening.find('BATCHALLOCATIONS.LIST/OPENINGBALANCE').text = '160 Pcs'
        self.closing.find('CLOSINGBALANCE').text = '80 Pcs'
        self.assertEqual(await self.gateway.availability_issues(self.plan), [])

    async def test_standalone_purchase_still_counts_its_physical_stock(self):
        _, invoice = self.add_linked_invoice()
        invoice.find('.//TRACKINGNUMBER').text = 'Not Applicable'
        self.closing.find('CLOSINGBALANCE').text = '170 Pcs'
        self.assertEqual(await self.gateway.availability_issues(self.plan), [])

    async def test_linked_invoice_in_another_godown_is_not_silently_excluded(self):
        _, invoice = self.add_linked_invoice()
        invoice.find('.//GODOWNNAME').text = 'Secondary Store'
        with self.assertRaisesRegex(LinkedPostingError, 'differs from its tracked note'):
            await self.gateway.availability_issues(self.plan)

    async def test_linked_invoice_cannot_exceed_receipt_quantity(self):
        _, invoice = self.add_linked_invoice()
        invoice.find('.//ACTUALQTY').text = '81 Pcs'
        with self.assertRaisesRegex(LinkedPostingError, 'exceed its tracked note'):
            await self.gateway.availability_issues(self.plan)

    async def test_partial_linked_invoices_must_fit_total_note_quantity(self):
        _, invoice = self.add_linked_invoice()
        invoice.find('.//ACTUALQTY').text = '40 Pcs'
        self.gateway._vouchers.return_value.append(copy.deepcopy(invoice))
        self.assertEqual(await self.gateway.availability_issues(self.plan), [])
        self.gateway._vouchers.return_value.append(copy.deepcopy(invoice))
        with self.assertRaisesRegex(LinkedPostingError, 'exceed its tracked note'):
            await self.gateway.availability_issues(self.plan)

    async def test_linked_invoice_cannot_make_stock_available_before_receipt_date(self):
        _, invoice = self.add_linked_invoice()
        invoice.find('DATE').text = '20260505'
        self.plan[0]['details']['date'] = '2026-05-06'
        result = await self.gateway.availability_issues(self.plan)
        self.assertEqual(result[0]['code'], 'insufficient_stock')
        self.assertIn('verified available 10', result[0]['message'])

    async def test_linked_invoice_exclusion_still_requires_closing_reconciliation(self):
        self.add_linked_invoice()
        self.closing.find('CLOSINGBALANCE').text = '89 Pcs'
        with self.assertRaisesRegex(LinkedPostingError, 'does not reconcile'):
            await self.gateway.availability_issues(self.plan)

    async def test_incomplete_history_diagnostic_includes_opening_movement_and_closing(self):
        self.gateway._vouchers.return_value = []
        with self.assertRaisesRegex(LinkedPostingError, r'opening 10 \+ movements 0 = 10, Tally closing 90'):
            await self.gateway.availability_issues(self.plan)

    async def test_missing_opening_quantity_is_not_assumed_zero(self):
        self.opening.remove(self.opening.find('OPENINGBALANCE'))
        with self.assertRaisesRegex(LinkedPostingError, 'Opening stock.*not returned'):
            await self.gateway.availability_issues(self.plan)

    async def test_opening_godown_and_batch_quantities_must_reconcile(self):
        self.opening.find('BATCHALLOCATIONS.LIST/OPENINGBALANCE').text = '5 Pcs'
        with self.assertRaisesRegex(LinkedPostingError, 'Opening stock allocations'):
            await self.gateway.availability_issues(self.plan)

    async def test_missing_closing_item_is_rejected(self):
        self.gateway.collection.return_value = []
        self.gateway.collection.side_effect = None
        with self.assertRaisesRegex(LinkedPostingError, 'did not return closing stock'):
            await self.gateway.stock([self.item])

    async def test_closing_unit_mismatch_is_rejected(self):
        self.closing.find('CLOSINGBALANCE').text = '90 Metre'
        with self.assertRaisesRegex(LinkedPostingError, 'unit mismatch'):
            await self.gateway.stock([self.item])

    async def test_duplicate_stock_masters_are_rejected(self):
        self.gateway.collection.side_effect = None
        self.gateway.collection.return_value = [self.closing, self.closing]
        with self.assertRaisesRegex(LinkedPostingError, 'duplicate stock masters'):
            await self.gateway.stock([self.item])

    async def test_zero_closing_keeps_native_unit_check(self):
        self.closing.find('CLOSINGBALANCE').text = '0'
        self.assertEqual(await self.gateway.stock([self.item]), {'Valve': '0'})

    async def test_stock_collection_exports_use_the_saved_date_range(self):
        gateway = TallyGateway(SimpleNamespace(), 'Company', date(2026, 5, 6), date(2026, 5, 8))
        with patch('app.services.linked_tally.route_tally_xml', AsyncMock(return_value='<ENVELOPE><COLLECTION/></ENVELOPE>')) as transport:
            await gateway.collection('ClosingStock', 'StockItem', ['Name', 'ClosingBalance'], dated=True)
        root = ET.fromstring(transport.await_args.args[1])
        self.assertEqual(root.findtext('HEADER/TYPE'), 'Collection')
        self.assertEqual(root.findtext('.//SVFROMDATE'), '20260506')
        self.assertEqual(root.findtext('.//SVTODATE'), '20260508')
