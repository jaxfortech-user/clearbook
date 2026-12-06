import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock
from xml.etree import ElementTree as ET
from app.services.linked_tally import TallyGateway, LinkedPostingError


class BatchDiscoveryTests(unittest.IsolatedAsyncioTestCase):
    def gateway(self):
        gateway = TallyGateway(SimpleNamespace(), 'Company', date(2026, 5, 1), date(2026, 5, 8))
        gateway.object = AsyncMock(side_effect=AssertionError('Individual StockItem batch objects must not be requested'))
        gateway.collection = AsyncMock(return_value=[ET.fromstring(
            '<STOCKITEM NAME="Valve"><BATCHALLOCATIONS.LIST><BATCHNAME>Opening Batch</BATCHNAME>'
            '</BATCHALLOCATIONS.LIST></STOCKITEM>')])
        gateway._vouchers = AsyncMock(return_value=[])
        return gateway

    async def test_opening_batches_use_one_collection_and_filter_requested_items(self):
        gateway = self.gateway()
        self.assertEqual(await gateway.batch_masters({'Valve', 'Mixer'}), {'Valve': ['Opening Batch'], 'Mixer': []})
        gateway.collection.assert_awaited_once()
        self.assertEqual(gateway.collection.await_args.args[2], ['Name', 'BatchAllocations.BatchName'])
        gateway.object.assert_not_awaited()

    async def test_transaction_batches_are_combined_without_cancelled_or_other_item_values(self):
        gateway = self.gateway()
        gateway._vouchers.return_value = [ET.fromstring(
            '<VOUCHER><ALLINVENTORYENTRIES.LIST><STOCKITEMNAME>Valve</STOCKITEMNAME>'
            '<BATCHALLOCATIONS.LIST><BATCHNAME>Receipt Batch</BATCHNAME></BATCHALLOCATIONS.LIST>'
            '</ALLINVENTORYENTRIES.LIST></VOUCHER>'), ET.fromstring(
            '<VOUCHER><ISCANCELLED>Yes</ISCANCELLED><ALLINVENTORYENTRIES.LIST><STOCKITEMNAME>Valve</STOCKITEMNAME>'
            '<BATCHALLOCATIONS.LIST><BATCHNAME>Cancelled</BATCHNAME></BATCHALLOCATIONS.LIST>'
            '</ALLINVENTORYENTRIES.LIST></VOUCHER>')]
        self.assertEqual(await gateway.batch_masters({'Valve'}), {'Valve': ['Opening Batch', 'Receipt Batch']})

    async def test_unsupported_opening_collection_can_still_read_transaction_batches(self):
        gateway = self.gateway()
        gateway.collection.side_effect = LinkedPostingError('Unavailable collection')
        self.assertEqual(await gateway.batch_masters({'Valve'}), {'Valve': []})
        gateway._vouchers.assert_awaited_once()
        gateway.object.assert_not_awaited()

    async def test_no_items_does_not_query_tally(self):
        gateway = self.gateway()
        self.assertEqual(await gateway.batch_masters(set()), {})
        gateway.collection.assert_not_awaited()
        gateway._vouchers.assert_not_awaited()
