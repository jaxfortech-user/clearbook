import copy
import unittest
from contextlib import asynccontextmanager
from datetime import date
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch
from xml.etree import ElementTree as ET
from fastapi import HTTPException
from app.services.party_group_review import propose_party_group_fix, apply_party_group_fix
from app.api.v1.vouchers import review_voucher_party_group, PartyGroupReviewRequest


@asynccontextmanager
async def unlocked(*args):
    yield


class PartyGroupReviewTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = NS(id='client', tenant_id='tenant', tally_company='Our LLC', name='Our LLC',
            trn='100000000000001', tally_setup={'company_guid': 'guid'})
        self.voucher = NS(id='v', voucher_type='Sales', voucher_date=date(2026, 5, 8), document_id='doc',
            party_name='Palm Vista Maintenance LLC', status='draft', tally_linked_posting=None)
        self.doc = NS(id='doc', client_id='client', declared_side='our_sales_invoice', corrections={}, extracted_data={
            'source_text': 'Supplier / issuer\nOur LLC\nOur street\nDubai, United Arab Emirates\nTRN: 100000000000001\n'
                'Buyer / bill to\nPalm Vista Maintenance LLC\nOffice 12\nDubai, United Arab Emirates\nTRN: 100000000000102'})
        self.ledger = ET.fromstring('<LEDGER NAME="Palm Vista Maintenance LLC"><PARENT>Indirect Expenses</PARENT>'
            '<ISBILLWISEON>Yes</ISBILLWISEON><OPENINGBALANCE>-3150</OPENINGBALANCE>'
            '<BILLALLOCATIONS.LIST><NAME>PV-APR-028</NAME><OPENINGBALANCE>-3150</OPENINGBALANCE></BILLALLOCATIONS.LIST></LEDGER>')
        self.db = NS(execute=AsyncMock(side_effect=lambda q: NS(scalar_one_or_none=lambda:
            self.doc if 'FROM documents' in str(q) else None)), add=MagicMock(), flush=AsyncMock(), commit=AsyncMock())
        self.user = NS(role='ca_admin', tenant_id='tenant', email='ca@example.test')

    def patches(self):
        gateway = NS(object=AsyncMock(return_value=ET.fromstring('<COMPANY><GUID>guid</GUID></COMPANY>')))
        return patch('app.services.party_group_review.TallyGateway', return_value=gateway), \
            patch('app.services.party_group_review.route_tally_xml', AsyncMock(side_effect=lambda *args: '<ENVELOPE>' + ET.tostring(self.ledger, encoding='unicode') + '</ENVELOPE>'))

    async def proposal(self):
        gateway, sender = self.patches()
        with gateway, sender:
            return await propose_party_group_fix(self.db, self.client, self.voucher)

    async def apply(self, proposal):
        gateway, sender = self.patches()
        with gateway, sender, patch('app.services.party_group_review.company_post_lock', unlocked), \
             patch('app.services.party_group_review.log', AsyncMock()), \
             patch('app.api.v1.parties.sync', AsyncMock()) as sync:
            try:
                result = await apply_party_group_fix(self.db, self.client, self.voucher, proposal, self.user)
            except HTTPException as exc:
                result = exc
        return result, sync

    async def test_proposal_is_source_backed_and_read_only(self):
        proposal = await self.proposal()
        self.assertEqual(proposal['name'], 'Palm Vista Maintenance LLC')
        self.assertEqual((proposal['old_group'], proposal['new_group']), ('Indirect Expenses', 'Sundry Debtors'))
        self.assertEqual(proposal['trn'], '100000000000102')
        self.assertEqual(proposal['company_guid'], 'guid')
        self.assertEqual(len(proposal['existing_hash']), 64)
        self.db.add.assert_not_called()
        self.db.commit.assert_not_awaited()

    async def test_reviewed_correction_uses_snapshot_fence_and_verified_sync(self):
        proposal = await self.proposal()
        result, sync = await self.apply(proposal)
        self.assertTrue(result['verified'])
        sync.assert_awaited_once()
        self.assertEqual(sync.await_args.kwargs['expected_existing_hash'], proposal['existing_hash'])
        self.assertEqual(sync.await_args.kwargs['expected_party_version'], 1)
        self.assertTrue(sync.await_args.kwargs['replace_existing'])
        saved = self.db.add.call_args.args[0]
        self.assertEqual(saved.kind, 'customer')
        self.assertEqual(saved.address, 'Office 12')

    async def test_tally_change_after_review_stops_before_any_master_write(self):
        proposal = await self.proposal()
        self.ledger.find('OPENINGBALANCE').text = '-3200'
        result, sync = await self.apply(proposal)
        self.assertEqual(result.status_code, 409)
        sync.assert_not_awaited()

    async def test_source_change_after_review_stops_before_any_master_write(self):
        proposal = await self.proposal()
        self.doc.extracted_data['invoice_number'] = 'Changed'
        result, sync = await self.apply(proposal)
        self.assertEqual(result.status_code, 409)
        sync.assert_not_awaited()

    async def test_tax_identity_conflict_cannot_be_reclassified(self):
        ET.SubElement(self.ledger, 'VATTINNUMBER').text = '100000000000999'
        self.assertIsNone(await self.proposal())

    async def test_bank_master_cannot_be_reclassified_through_invoice(self):
        self.ledger.find('PARENT').text = 'Bank Accounts'
        self.assertIsNone(await self.proposal())

    async def test_staff_and_cross_tenant_users_cannot_apply_correction(self):
        proposal = await self.proposal()
        for changes, status in [({'role': 'ca_staff'}, 403), ({'tenant_id': 'other'}, 404)]:
            original = copy.copy(self.user)
            for field, value in changes.items(): setattr(self.user, field, value)
            result, sync = await self.apply(proposal)
            self.assertEqual(result.status_code, status)
            sync.assert_not_awaited()
            self.user = original

    async def test_posted_voucher_cannot_change_party_group(self):
        proposal = await self.proposal()
        self.voucher.status = 'synced_to_tally'
        result, sync = await self.apply(proposal)
        self.assertEqual(result.status_code, 409)
        sync.assert_not_awaited()

    async def test_endpoint_requires_explicit_review_before_database_access(self):
        with self.assertRaises(HTTPException) as caught:
            await review_voucher_party_group('v', PartyGroupReviewRequest(reviewed=False, proposal={}), self.db, self.user)
        self.assertEqual(caught.exception.status_code, 422)
        self.db.execute.assert_not_awaited()
