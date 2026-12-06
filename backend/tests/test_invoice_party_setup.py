import unittest
from contextlib import asynccontextmanager
from datetime import date
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch
from xml.etree import ElementTree as ET

from app.services.invoice_party_setup import ensure_invoice_party, live_details


@asynccontextmanager
async def unlocked(*args):
    yield


class InvoicePartySetupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = NS(id='client', tenant_id='tenant', name='Our LLC', trn='100000000000001',
            tally_company='Our LLC', tally_setup={'company_guid': 'guid'})
        self.voucher = NS(id='v', client_id='client', tenant_id='tenant', voucher_type='Purchase',
            status='approved', document_id='doc', voucher_date=date(2026, 5, 7), party_name='Supplier LLC')
        self.doc = NS(id='doc', client_id='client', declared_side='supplier_invoice', extracted_data={
            'source_text': 'Supplier / issuer\nSupplier LLC\nWarehouse 1\nSharjah, United Arab Emirates\nTRN: 100000000000002\n'
                           'Buyer / bill to\nOur LLC\nTRN: 100000000000001',
            'vendor_address': 'Warehouse 1', 'vendor_city': 'Sharjah', 'vendor_country': 'United Arab Emirates'})
        self.party = None
        self.db = NS(execute=AsyncMock(side_effect=lambda query: NS(scalar_one_or_none=lambda:
            self.doc if 'FROM documents' in str(query) else self.party)),
            add=MagicMock(), flush=AsyncMock(), commit=AsyncMock(), rollback=AsyncMock())
        self.master = ET.fromstring('<LEDGER NAME="Supplier LLC"><PARENT>Sundry Creditors</PARENT>'
            '<VATTINNUMBER>100000000000002</VATTINNUMBER><ISBILLWISEON>Yes</ISBILLWISEON>'
            '<ADDRESS.LIST><ADDRESS>Warehouse 1</ADDRESS></ADDRESS.LIST><STATENAME>Sharjah</STATENAME>'
            '<COUNTRYOFRESIDENCE>United Arab Emirates</COUNTRYOFRESIDENCE></LEDGER>')

    async def invoke(self, *, existing=True, guid='guid', allow_create=False, preflight=False,
                     names=None, readback=None, sync_error=None):
        gateway = NS(object=AsyncMock(return_value=ET.fromstring(f'<COMPANY><GUID>{guid}</GUID></COMPANY>')),
            collection=AsyncMock(return_value=names if names is not None else ([self.master] if existing else [])))
        sender = AsyncMock(return_value=readback if readback is not None else '<ENVELOPE>' + ET.tostring(self.master, encoding='unicode') + '</ENVELOPE>')
        synchronizer = AsyncMock(side_effect=sync_error)
        with patch('app.services.invoice_party_setup.TallyGateway', return_value=gateway), \
             patch('app.services.invoice_party_setup.company_post_lock', unlocked), \
             patch('app.services.invoice_party_setup.route_tally_xml', sender), \
             patch('app.services.invoice_party_setup.log', AsyncMock()), \
             patch('app.api.v1.parties.sync', synchronizer):
            result = await ensure_invoice_party(self.db, self.client, self.voucher,
                allow_create=allow_create, preflight=preflight, actor='ca@example.test')
        return result, sender, synchronizer

    async def test_existing_matching_supplier_is_imported_and_verified_without_tally_write(self):
        result, sender, synchronizer = await self.invoke()
        self.assertIsNone(result)
        party = self.db.add.call_args.args[0]
        self.assertEqual((party.kind, party.trn, party.sync_status, party.synced_company),
            ('supplier', '100000000000002', 'verified', 'Our LLC'))
        self.assertEqual(party.source_document_id, 'doc')
        self.assertNotIn('Import Data', sender.await_args.args[1])
        synchronizer.assert_not_awaited()
        self.db.commit.assert_awaited_once()

    async def test_matching_customer_is_also_automatic(self):
        self.client.trn = '100000000000002'
        self.client.name = self.client.tally_company = 'Supplier LLC'
        self.voucher.voucher_type = 'Sales'
        self.voucher.party_name = 'Our LLC'
        self.doc.declared_side = 'our_sales_invoice'
        self.doc.extracted_data.update(buyer_address='Office 1', buyer_city='Dubai', buyer_country='United Arab Emirates')
        self.master.set('NAME', 'Our LLC')
        self.master.find('PARENT').text = 'Sundry Debtors'
        self.master.find('VATTINNUMBER').text = '100000000000001'
        result, _, sync = await self.invoke()
        self.assertIsNone(result)
        self.assertEqual(self.db.add.call_args.args[0].kind, 'customer')
        sync.assert_not_awaited()

    async def test_readiness_never_creates_missing_tally_master(self):
        result, sender, sync = await self.invoke(existing=False, preflight=True)
        self.assertIsNone(result)
        sender.assert_not_awaited()
        sync.assert_not_awaited()
        self.db.add.assert_not_called()

    async def test_approved_post_creates_missing_master_and_uses_verified_sync(self):
        result, _, sync = await self.invoke(existing=False, allow_create=True)
        self.assertIsNone(result)
        sync.assert_awaited_once()
        self.assertFalse(sync.await_args.kwargs['replace_existing'])
        self.assertTrue(sync.await_args.kwargs['create_only'])
        self.assertEqual(sync.await_args.kwargs['user'].email, 'ca@example.test')
        self.db.commit.assert_awaited_once()

    async def test_blank_tally_trn_and_mailing_are_completed_from_approved_source(self):
        self.master.find('VATTINNUMBER').text = ''
        self.master.find('ADDRESS.LIST').clear()
        self.master.find('STATENAME').text = ''
        self.master.find('COUNTRYOFRESIDENCE').text = ''
        result, _, sync = await self.invoke(allow_create=True)
        self.assertIsNone(result)
        self.assertTrue(sync.await_args.kwargs['replace_existing'])
        self.assertFalse(sync.await_args.kwargs['create_only'])
        self.assertEqual(len(sync.await_args.kwargs['expected_existing_hash']), 64)
        self.assertEqual(self.db.add.call_args.args[0].trn, '100000000000002')
        self.assertEqual(self.db.add.call_args.args[0].address, 'Warehouse 1')

    async def test_blank_trn_is_preparable_but_readiness_does_not_alter_tally(self):
        self.master.find('VATTINNUMBER').text = ''
        result, _, sync = await self.invoke(preflight=True)
        self.assertIsNone(result)
        sync.assert_not_awaited()
        self.db.add.assert_not_called()

    async def test_blank_trn_with_conflicting_address_still_needs_review(self):
        self.master.find('VATTINNUMBER').text = ''
        self.master.find('ADDRESS.LIST/ADDRESS').text = 'Different warehouse'
        result, _, sync = await self.invoke(allow_create=True)
        self.assertIn('mailing details conflict', result['message'])
        sync.assert_not_awaited()

    async def test_blank_trn_cannot_be_filled_on_unverified_address_evidence(self):
        self.master.find('VATTINNUMBER').text = ''
        self.doc.extracted_data['vendor_address'] = 'Wrong AI address'
        self.doc.corrections = {'vendor_address': 'Wrong AI address'}
        result, _, sync = await self.invoke(allow_create=True)
        self.assertIn('invoice block', result['message'])
        sync.assert_not_awaited()

    async def test_missing_party_cannot_bypass_admin_creation_at_post(self):
        result, _, sync = await self.invoke(existing=False)
        self.assertIn('CA admin', result['message'])
        sync.assert_not_awaited()

    async def test_draft_cannot_create_party(self):
        self.voucher.status = 'draft'
        result, sender, sync = await self.invoke(existing=False, allow_create=True)
        self.assertIn('Approve', result['message'])
        sender.assert_not_awaited()
        sync.assert_not_awaited()

    async def test_conflicting_trn_or_group_never_alters_existing_master(self):
        for tag, wrong in [('PARENT', 'Sundry Debtors'), ('VATTINNUMBER', '100000000000999')]:
            with self.subTest(tag=tag):
                original = self.master.find(tag).text
                self.master.find(tag).text = wrong
                result, _, sync = await self.invoke(allow_create=True)
                self.assertIn('conflicts', result['message'])
                sync.assert_not_awaited()
                self.master.find(tag).text = original
        self.db.add.assert_not_called()

    async def test_different_company_identity_prevents_adoption_and_creation(self):
        result, sender, sync = await self.invoke(guid='other', allow_create=True)
        self.assertIn('company identity', result['message'])
        sender.assert_not_awaited()
        sync.assert_not_awaited()

    async def test_missing_address_is_reviewed_instead_of_invented(self):
        self.doc.extracted_data['vendor_address'] = ''
        self.doc.extracted_data['source_text'] = self.doc.extracted_data['source_text'].replace('Warehouse 1\n', '')
        result, _, sync = await self.invoke(existing=False, allow_create=True)
        self.assertEqual(result['code'], 'party_unverified')
        sync.assert_not_awaited()
        self.db.add.assert_not_called()

    async def test_address_from_the_other_party_is_corrected_from_source_before_creation(self):
        self.doc.extracted_data['vendor_address'] = 'Our office'
        result, _, sync = await self.invoke(existing=False, allow_create=True)
        self.assertIsNone(result)
        self.assertEqual(self.db.add.call_args.args[0].address, 'Warehouse 1')
        sync.assert_awaited_once()

    async def test_uncertain_transport_does_not_claim_party_verified(self):
        from fastapi import HTTPException
        result, _, sync = await self.invoke(existing=False, allow_create=True,
            sync_error=HTTPException(503, 'Master read-back was not verified'))
        self.assertIn('not verified', result['message'])
        sync.assert_awaited_once()
        self.assertNotEqual(self.db.add.call_args.args[0].sync_status, 'verified')

    async def test_existing_live_details_fill_missing_document_address(self):
        for field in ['vendor_address', 'vendor_city', 'vendor_country']:
            self.doc.extracted_data[field] = ''
        result, _, sync = await self.invoke()
        self.assertIsNone(result)
        self.assertEqual(self.db.add.call_args.args[0].city, 'Sharjah')
        sync.assert_not_awaited()

    async def test_same_trn_under_another_name_is_not_duplicated(self):
        self.master.set('NAME', 'Different LLC')
        result, sender, sync = await self.invoke(existing=False, names=[self.master], allow_create=True)
        self.assertIn('another Tally ledger name', result['message'])
        sender.assert_not_awaited()
        sync.assert_not_awaited()

    async def test_listed_but_unreadable_master_is_not_assumed_missing(self):
        result, _, sync = await self.invoke(readback='<ENVELOPE/>', allow_create=True)
        self.assertIn('did not return its details', result['message'])
        sync.assert_not_awaited()

    async def test_previous_uncertain_creation_is_not_blindly_retried(self):
        self.party = NS(id='party', kind='supplier', trn='100000000000002',
            sync_status='verification_required', synced_company=None)
        result, _, sync = await self.invoke(existing=False, allow_create=True)
        self.assertIn('uncertain', result['message'])
        sync.assert_not_awaited()

    async def test_existing_local_identity_conflict_requires_review(self):
        self.party = NS(id='party', kind='customer', trn='100000000000002',
            sync_status='pending', synced_company=None)
        result, sender, sync = await self.invoke(allow_create=True)
        self.assertIn('saved party', result['message'])
        sender.assert_not_awaited()
        sync.assert_not_awaited()

    async def test_verified_party_is_reused_without_extra_master_operations(self):
        self.party = NS(id='party', kind='supplier', trn='100000000000002', sync_status='verified', synced_company='Our LLC')
        result, sender, sync = await self.invoke()
        self.assertIsNone(result)
        sender.assert_not_awaited()
        sync.assert_not_awaited()

    async def test_verified_party_with_different_invoice_trn_is_not_reused(self):
        self.party = NS(id='party', kind='supplier', trn='100000000000999', sync_status='verified', synced_company='Our LLC')
        result, sender, sync = await self.invoke()
        self.assertIn('conflicts', result['message'])
        sender.assert_not_awaited()
        sync.assert_not_awaited()

    async def test_saved_address_conflict_does_not_get_falsely_verified(self):
        self.party = NS(id='party', kind='supplier', trn='100000000000002', sync_status='pending',
            synced_company=None, address='Different warehouse', city='Sharjah', country='United Arab Emirates',
            email=None, phone=None, credit_days=0, maintain_billwise=True)
        result, _, sync = await self.invoke(allow_create=True)
        self.assertIn('details differ', result['message'])
        self.assertEqual(self.party.sync_status, 'pending')
        sync.assert_not_awaited()

    def test_live_mailing_details_preserve_credit_and_do_not_duplicate_city(self):
        ET.SubElement(self.master.find('ADDRESS.LIST'), 'ADDRESS').text = 'Sharjah'
        ET.SubElement(self.master, 'BILLCREDITPERIOD').text = '30 Days'
        details = live_details(self.master, {'address': '', 'city': '', 'country': ''}, date(2026, 5, 7))
        self.assertEqual(details['address'], 'Warehouse 1')
        self.assertEqual(details['credit_days'], 30)

    async def test_master_sync_creates_only_when_live_collection_confirms_absence(self):
        from app.api.v1.parties import sync
        party = NS(id='party', name='Supplier LLC', kind='supplier', address='Warehouse 1', city='Sharjah',
            country='United Arab Emirates', trn='100000000000002', maintain_billwise=True, credit_days=0,
            email=None, phone=None, synced_at=None, synced_company=None)
        db = NS(execute=AsyncMock(return_value=NS(scalar_one_or_none=lambda: party)), commit=AsyncMock())
        company = ET.fromstring('<COMPANY><GUID>guid</GUID><BOOKSFROM>20260501</BOOKSFROM></COMPANY>')
        gateway = NS(collection=AsyncMock(return_value=[]), object=AsyncMock(return_value=company))
        ET.SubElement(self.master.find('ADDRESS.LIST'), 'ADDRESS').text = 'Sharjah'
        sender = AsyncMock(side_effect=['<RESPONSE><CREATED>1</CREATED></RESPONSE>',
            '<ENVELOPE>' + ET.tostring(self.master, encoding='unicode') + '</ENVELOPE>'])
        with patch('app.api.v1.parties.client_for', AsyncMock(return_value=self.client)), \
             patch('app.api.v1.parties.TallyGateway', return_value=gateway), \
             patch('app.api.v1.parties.route_tally_xml', sender), \
             patch('app.api.v1.parties.log', AsyncMock()), \
             patch('app.api.v1.parties.output', lambda value: {'sync_status': value.sync_status}):
            result = await sync('client', 'party', False, db, NS(role='ca_admin', email='ca@example.test'))
        self.assertEqual(result['sync_status'], 'verified')
        self.assertEqual(sender.await_count, 2)
        self.assertIn('ACTION="Create"', sender.await_args_list[0].args[1])
        self.assertNotIn('OPENINGBALANCE', sender.await_args_list[0].args[1])

    async def test_preflight_does_not_report_preparable_party_as_generic_missing_ledger(self):
        from app.services.company_setup import accounting_issues
        self.voucher.approved_entries = None
        self.voucher.ledger_entries = [{'ledger_name': 'Supplier LLC'}, {'ledger_name': 'Purchase Account'}]
        self.voucher.stock_items = []
        gateway = NS(collection=AsyncMock(return_value=[ET.fromstring('<LEDGER NAME="Purchase Account"/>')]))
        with patch('app.services.invoice_party_setup.ensure_invoice_party', AsyncMock(return_value=None)) as prepare, \
             patch('app.services.company_setup.TallyGateway', return_value=gateway), \
             patch('app.services.voucher_ledger_setup.ledger_proposals', AsyncMock(return_value={})): 
            result = await accounting_issues(self.db, self.client, self.voucher, party_preflight=True)
        self.assertEqual(result, [])
        self.assertTrue(prepare.await_args.kwargs['preflight'])
