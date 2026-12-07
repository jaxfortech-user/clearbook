import copy
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree as ET
from fastapi import HTTPException
from app.api.v1.parties import party_xml, read_xml, sync, party_master_hash
from app.models.party import Party


class PartySyncReadbackTests(unittest.IsolatedAsyncioTestCase):
    def party(self):
        return Party(id='party',client_id='client',tenant_id='firm',name='Oasis Pipe & Fittings LLC',
            kind='supplier',address='Warehouse 21, Oasis Industrial Estate',city='Dubai',
            country='United Arab Emirates',trn='100000000000201',email='accounts@example.test',phone=None,
            maintain_billwise=True,credit_days=30,version=1,sync_status='verification_required')

    def test_request_uses_native_uae_trn_and_dated_mailing_without_openings(self):
        xml=party_xml(self.party(),'Company','Alter','20260501')
        ledger=ET.fromstring(xml).find('.//LEDGER')
        self.assertEqual(ledger.findtext('VATTINNUMBER'),'100000000000201')
        self.assertIsNone(ledger.find('VATREGISTRATIONNUMBER'))
        self.assertEqual(ledger.findtext('LEDMAILINGDETAILS.LIST/APPLICABLEFROM'),'20260501')
        self.assertEqual(ledger.findtext('LEDMAILINGDETAILS.LIST/COUNTRY'),'United Arab Emirates')
        self.assertIsNone(ledger.find('OPENINGBALANCE'))
        self.assertIsNone(ledger.find('BILLALLOCATIONS.LIST'))
        fetch=[n.text for n in ET.fromstring(read_xml('Company',self.party().name)).findall('.//FETCH')]
        self.assertIn('Address.*',fetch)
        self.assertIn('LedMailingDetails.*',fetch)
        self.assertIn('VATTINNumber',fetch)

    async def scenario(self,wrong_trn=False,changed_opening=False,wrong_company=False,auto_enrich=False,changed_since_read=False,changed_closing=False):
        p=self.party()
        state=ET.fromstring('<LEDGER NAME="Oasis Pipe &amp; Fittings LLC"><PARENT>Sundry Creditors</PARENT><OPENINGBALANCE>4200.00</OPENINGBALANCE><BILLALLOCATIONS.LIST><NAME>OP-APR-081</NAME><BILLDATE>20260424</BILLDATE><OPENINGBALANCE>4200.00</OPENINGBALANCE></BILLALLOCATIONS.LIST></LEDGER>')
        ET.SubElement(state, 'CLOSINGBALANCE').text = '0'
        expected = party_master_hash(state) if auto_enrich else None
        if changed_since_read:
            ET.SubElement(state, 'VATTINNUMBER').text = '100000000000999'
        writes=[]
        async def transport(client,xml):
            nonlocal state
            root=ET.fromstring(xml)
            if root.findtext('HEADER/TYPE') == 'Collection':
                return '<ENVELOPE><COLLECTION><LEDGER NAME="Oasis Pipe &amp; Fittings LLC"/></COLLECTION></ENVELOPE>'
            if root.findtext('HEADER/SUBTYPE')=='Company':
                return '<ENVELOPE><COMPANY NAME="Company"><GUID>'+('wrong' if wrong_company else 'guid')+'</GUID><BOOKSFROM>20260501</BOOKSFROM></COMPANY></ENVELOPE>'
            if root.findtext('HEADER/TALLYREQUEST')=='Import Data':
                ledger=root.find('.//LEDGER')
                writes.append(copy.deepcopy(ledger))
                old_balance=copy.deepcopy(state.find('OPENINGBALANCE'))
                old_bill=copy.deepcopy(state.find('BILLALLOCATIONS.LIST'))
                old_closing=copy.deepcopy(state.find('CLOSINGBALANCE'))
                state=copy.deepcopy(ledger)
                # Recent Tally reads the dated mailing collection; legacy address
                # may be absent. This must not cause a false verification failure.
                state.remove(state.find('ADDRESS.LIST'))
                state.append(old_balance);state.append(old_bill)
                state.append(old_closing)
                if wrong_trn:state.find('VATTINNUMBER').text='100000000000999'
                if changed_opening:state.find('OPENINGBALANCE').text='0'
                if changed_closing:state.find('CLOSINGBALANCE').text='100'
                return '<RESPONSE><ALTERED>1</ALTERED></RESPONSE>'
            return '<ENVELOPE><BODY><DATA><TALLYMESSAGE>'+ET.tostring(state,encoding='unicode')+'</TALLYMESSAGE></DATA></BODY></ENVELOPE>'
        client=NS(id='client',tenant_id='firm',tally_company='Company',tally_setup={'company_guid':'guid'})
        db=NS(execute=AsyncMock(return_value=NS(scalar_one_or_none=lambda:p)),commit=AsyncMock())
        user=NS(role='ca_admin',email='ca@example.test')
        error=None
        with patch('app.api.v1.parties.client_for',AsyncMock(return_value=client)), \
             patch('app.api.v1.parties.route_tally_xml',side_effect=transport), \
             patch('app.services.linked_tally.route_tally_xml',side_effect=transport), \
             patch('app.api.v1.parties.log',AsyncMock()):
            try:await sync('client','party',True,db,user,expected_existing_hash=expected)
            except HTTPException as exc:error=exc
        return p,writes,error

    async def test_native_fields_verify_and_keep_opening_bills(self):
        p,writes,error=await self.scenario()
        self.assertIsNone(error)
        self.assertEqual(p.sync_status,'verified')
        self.assertEqual(len(writes),1)

    async def test_real_trn_mismatch_remains_unverified(self):
        p,_,error=await self.scenario(wrong_trn=True)
        self.assertEqual(p.sync_status,'verification_required')
        self.assertIn('TRN',error.detail)

    async def test_changed_opening_is_not_marked_verified(self):
        p,_,error=await self.scenario(changed_opening=True)
        self.assertEqual(p.sync_status,'verification_required')
        self.assertIn('Opening balance or bill allocations changed',error.detail)

    async def test_company_identity_mismatch_blocks_before_write(self):
        p,writes,error=await self.scenario(wrong_company=True)
        self.assertEqual(writes,[])
        self.assertEqual(p.sync_status,'verification_required')
        self.assertIn('company identity',error.detail)

    async def test_automatic_blank_enrichment_preserves_opening_balance_and_bills(self):
        p,writes,error=await self.scenario(auto_enrich=True)
        self.assertIsNone(error)
        self.assertEqual(p.sync_status,'verified')
        self.assertEqual(len(writes),1)
        self.assertEqual(writes[0].get('ACTION'),'Alter')
        self.assertIsNone(writes[0].find('OPENINGBALANCE'))
        self.assertIsNone(writes[0].find('BILLALLOCATIONS.LIST'))

    async def test_automatic_enrichment_stops_if_master_changes_between_reads(self):
        _,writes,error=await self.scenario(auto_enrich=True,changed_since_read=True)
        self.assertEqual(writes,[])
        self.assertIn('changed during automatic setup',error.detail)

    async def test_automatic_enrichment_still_checks_financial_readback(self):
        p,_,error=await self.scenario(auto_enrich=True,changed_opening=True)
        self.assertEqual(p.sync_status,'verification_required')
        self.assertIn('Opening balance or bill allocations changed',error.detail)

    async def test_closing_balance_change_cannot_be_marked_verified(self):
        p,_,error=await self.scenario(auto_enrich=True,changed_closing=True)
        self.assertEqual(p.sync_status,'verification_required')
        self.assertIn('closing balance changed',error.detail)
