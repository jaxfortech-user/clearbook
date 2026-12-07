"""Native Tally identities and uncertain-import recovery must not duplicate payments."""
import unittest
from datetime import date
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree as ET

from app.api.v1.vouchers import _verify_tally_voucher, _retag_voucher, _post_to_tally_sync_unlocked


class PaymentReadbackTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = NS(tally_setup={"company_guid": "company-guid"})
        self.entries = [dict(ledger_name="Supplier", amount=4200, is_debit=True, bill_ref="APR-081"),
                        dict(ledger_name="Bank", amount=4200, is_debit=False)]
        self.node = '''<VOUCHER REMOTEID="company-guid-00000001"><GUID>company-guid-00000001</GUID>
          <MASTERID> 1</MASTERID><VOUCHERNUMBER>1</VOUCHERNUMBER><VOUCHERTYPENAME>Payment</VOUCHERTYPENAME>
          <DATE>20260502</DATE><NARRATION>Payment PAY-001</NARRATION>
          <ALLLEDGERENTRIES.LIST><LEDGERNAME>Supplier</LEDGERNAME><AMOUNT>-4200.00</AMOUNT>
          <BILLALLOCATIONS.LIST><NAME>APR-081</NAME><BILLTYPE>Agst Ref</BILLTYPE><AMOUNT>-4200</AMOUNT></BILLALLOCATIONS.LIST>
          </ALLLEDGERENTRIES.LIST><ALLLEDGERENTRIES.LIST><LEDGERNAME>Bank</LEDGERNAME><AMOUNT>4200</AMOUNT>
          <ENUM>&#4; Not Applicable</ENUM></ALLLEDGERENTRIES.LIST></VOUCHER>'''

    async def verify(self, node=None, **overrides):
        response = '<ENVELOPE><DESC><CMPINFO><VOUCHER>0</VOUCHER></CMPINFO></DESC><DATA><COLLECTION>' + (self.node if node is None else node) + '</COLLECTION></DATA></ENVELOPE>'
        kwargs = dict(entries=self.entries, narration="Payment PAY-001", bill_ref="APR-081",
                      tally_master_id="1", voucher_type="Payment")
        kwargs.update(overrides)
        with patch("app.core.tally_routing.route_tally_xml", AsyncMock(return_value=response)) as route:
            result = await _verify_tally_voucher(self.client, "Company", "clearbook-id", date(2026, 5, 2), **kwargs)
        xml = ET.fromstring(route.await_args.args[1])
        self.assertEqual(xml.findtext("HEADER/TYPE"), "Collection")
        self.assertEqual(xml.findtext(".//SVCURRENTCOMPANY"), "Company")
        self.assertIn("AllLedgerEntries.*", xml.findtext(".//FETCH"))
        self.assertIn("*", xml.findtext(".//FETCH").split(","))
        return result

    async def test_native_original_and_projection_rows_are_not_counted_twice(self):
        root=ET.fromstring(self.node.replace('&#4;',''))
        import copy
        for row in list(root.findall('ALLLEDGERENTRIES.LIST')):
            native=copy.deepcopy(row)
            native.tag='LEDGERENTRIES.LIST'
            root.append(native)
        result=await self.verify(ET.tostring(root,encoding='unicode'))
        self.assertTrue(result['verified'],result)
        self.assertTrue(result['checks']['ledger_export_views_agree'])
        # A conflicting projection is evidence of inconsistent data, not a
        # duplicate view that can be silently discarded.
        root.find('ALLLEDGERENTRIES.LIST/AMOUNT').text='-4100'
        result=await self.verify(ET.tostring(root,encoding='unicode'))
        self.assertFalse(result['verified'])
        self.assertFalse(result['checks']['ledger_export_views_agree'])

    async def test_partial_native_rows_do_not_verify(self):
        node=self.node.replace('<LEDGERNAME>Bank</LEDGERNAME>','<LEDGERNAME/>')
        self.assertFalse((await self.verify(node))['verified'])

    async def test_saved_native_master_id_with_matching_company_and_content_verifies(self):
        result = await self.verify()
        self.assertTrue(result["verified"], result)
        self.assertEqual(result["tally_master_id"], "1")
        self.assertEqual(result["identity_source"], "tally_master_id_and_company_guid")

    async def test_wrong_company_or_missing_native_id_cannot_claim_a_similar_payment(self):
        self.client.tally_setup = {"company_guid": "other-company"}
        self.assertFalse((await self.verify())["verified"])
        self.client.tally_setup = {}
        self.assertFalse((await self.verify())["verified"])
        self.client.tally_setup = {"company_guid": "company-guid"}
        for native_id in (None, "2", "not-an-id"):
            self.assertFalse((await self.verify(tally_master_id=native_id))["verified"])

    async def test_remote_or_guid_identity_verifies_without_legacy_fallback(self):
        for node in (self.node.replace('REMOTEID="company-guid-00000001"', 'REMOTEID="clearbook-id"'),
                     self.node.replace('<GUID>company-guid-00000001</GUID>', '<GUID>clearbook-id</GUID>')):
            self.assertTrue((await self.verify(node, tally_master_id=None))["verified"])

    async def test_date_type_narration_amount_direction_and_bill_mismatches_fail(self):
        for before, after in (("20260502", "20260503"), (">Payment<", ">Receipt<"),
                              ("Payment PAY-001", "Other payment"), ("-4200.00", "-4201.00"),
                              ("-4200.00", "4200.00"), ("APR-081", "APR-082")):
            with self.subTest(change=before):
                self.assertFalse((await self.verify(self.node.replace(before, after)))["verified"])

    async def test_duplicate_identity_is_not_silently_selected(self):
        self.assertFalse((await self.verify(self.node + self.node))["verified"])

    async def test_non_invoice_types_with_saved_default_are_accounting_vouchers(self):
        for kind in ('Payment', 'Receipt', 'Journal', 'Contra'):
            node = self.node.replace('>Payment<', f'>{kind}<').replace(
                '<DATE>', '<ISINVOICE>No</ISINVOICE><DATE>')
            result = await self.verify(node, voucher_type=kind, invoice_subtype='accounting_invoice')
            self.assertTrue(result['verified'], result)
            self.assertTrue(result['checks']['invoice_mode'])
            self.assertFalse((await self.verify(node.replace('<ISINVOICE>No', '<ISINVOICE>Yes'),
                                               voucher_type=kind, invoice_subtype='accounting_invoice'))['verified'])

    async def test_invoice_types_still_require_the_correct_invoice_mode(self):
        for kind in ('Sales', 'Purchase', 'Credit Note', 'Debit Note'):
            node = self.node.replace('>Payment<', f'>{kind}<').replace(
                '<DATE>', '<ISINVOICE>No</ISINVOICE><DATE>')
            for subtype in ('accounting_invoice', 'item_invoice'):
                self.assertFalse((await self.verify(node, voucher_type=kind, invoice_subtype=subtype))['verified'])
                self.assertTrue((await self.verify(node.replace('<ISINVOICE>No', '<ISINVOICE>Yes'),
                                                  voucher_type=kind, invoice_subtype=subtype))['verified'])
            self.assertTrue((await self.verify(node, voucher_type=kind, invoice_subtype='as_voucher'))['verified'])

    async def test_payment_recovery_with_real_default_runs_readback_without_import(self):
        v = NS(id='clearbook-id', voucher_type='Payment', approved_entries=self.entries,
               ledger_entries=self.entries, logistics_mode=None, voucher_date=date(2026, 5, 2),
               narration='Payment PAY-001', bill_ref='APR-081', reference_invoice=None,
               stock_items=[], invoice_subtype='accounting_invoice', tally_voucher_id='1', delivery_notes=[])
        response = '<ENVELOPE><COLLECTION>' + self.node.replace('<DATE>', '<ISINVOICE>No</ISINVOICE><DATE>') + '</COLLECTION></ENVELOPE>'
        with patch('app.core.tally_routing.route_tally_xml', AsyncMock(return_value=response)) as send, \
             patch('app.api.v1.tally._ensure_ledgers_via_tunnel', AsyncMock()) as prepare:
            result = await _post_to_tally_sync_unlocked(v, 'Company', 'localhost', 9000,
                                                      client_obj=self.client, recovery=True)
        self.assertTrue(result['success'], result)
        self.assertTrue(result['reconciled_existing'])
        self.assertEqual(send.await_count, 1)
        request = ET.fromstring(send.await_args.args[1])
        self.assertEqual(request.findtext('HEADER/TALLYREQUEST'), 'Export')
        prepare.assert_not_awaited()

    async def test_empty_collection_and_metadata_counter_do_not_verify(self):
        self.assertFalse((await self.verify(""))["verified"])

    def test_new_import_stamps_both_identities(self):
        for old in ('<VOUCHER ACTION="Create"/>', '<VOUCHER REMOTEID="old" ACTION="Alter"><GUID>old</GUID></VOUCHER>'):
            root = ET.fromstring(_retag_voucher('<ENVELOPE>' + old + '</ENVELOPE>', 'clearbook-id', False))
            node = root.find('VOUCHER')
            self.assertEqual(node.get('REMOTEID'), 'clearbook-id')
            self.assertEqual(node.findtext('GUID'), 'clearbook-id')
            self.assertEqual(node.get('ACTION'), 'Create')

    async def test_recovery_verifies_before_any_write_or_master_preparation(self):
        v = NS(id='clearbook-id', voucher_type='Payment', approved_entries=self.entries,
               ledger_entries=self.entries, logistics_mode=None, voucher_date=date(2026, 5, 2),
               narration='Payment PAY-001', bill_ref='APR-081', reference_invoice=None,
               stock_items=[], invoice_subtype=None, tally_voucher_id='1', delivery_notes=[])
        for verified in (True, False):
            result = dict(verified=verified, tally_master_id='1')
            with patch('app.api.v1.vouchers._verify_tally_voucher', AsyncMock(return_value=result)), \
                 patch('app.core.tally_routing.route_tally_xml', AsyncMock()) as send, \
                 patch('app.api.v1.tally._ensure_ledgers_via_tunnel', AsyncMock()) as prepare:
                actual = await _post_to_tally_sync_unlocked(v, 'Company', 'localhost', 9000,
                                                          client_obj=self.client, recovery=True)
            self.assertEqual(actual['success'], verified, actual)
            send.assert_not_awaited()
            prepare.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
