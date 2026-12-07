import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from xml.etree import ElementTree as ET
from fastapi import HTTPException
from app.services.native_duplicates import find_native_duplicates,duplicate_query

class NativeDuplicateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client=SimpleNamespace(tally_company='Company & Co')
        self.v=SimpleNamespace(id='current-id',voucher_type='Purchase',voucher_date=date(2026,5,20),bill_ref='INV-1',party_name='Supplier LLC')

    def response(self,kind='Purchase'):
        return '<ENVELOPE><COLLECTION>'+''.join(
            f'<VOUCHER REMOTEID="{identity}"><MASTERID>{number}</MASTERID><VOUCHERTYPENAME>{row_kind}</VOUCHERTYPENAME>'
            f'<REFERENCE>inv-1</REFERENCE><VOUCHERNUMBER>{number}</VOUCHERNUMBER><PARTYLEDGERNAME>{party}</PARTYLEDGERNAME>'
            f'<ISCANCELLED>{cancelled}</ISCANCELLED></VOUCHER>'
            for identity,number,row_kind,party,cancelled in [('current-id',17,kind,'Supplier LLC','No'),
                ('other-party',18,'Purchase','Different Supplier','No'),('payment',19,'Payment','Supplier LLC','No'),
                ('cancelled',20,'Purchase','Supplier LLC','Yes'),('stock-only',21,'Receipt Note','Supplier LLC','No')])+'</COLLECTION></ENVELOPE>'

    async def test_native_match_is_scoped_and_request_can_only_export(self):
        with patch('app.services.native_duplicates.route_tally_xml',new=AsyncMock(return_value=self.response())) as route:
            found=await find_native_duplicates(self.client,self.v)
        self.assertEqual(len(found),1); self.assertEqual(found[0]['master_id'],'17'); self.assertTrue(found[0]['ours'])
        xml=ET.fromstring(route.await_args.args[1])
        self.assertEqual(xml.findtext('HEADER/TALLYREQUEST'),'Export')
        self.assertEqual(xml.findtext('.//SVCURRENTCOMPANY'),'Company & Co')
        self.assertIsNotNone(xml.find('.//FILTER')); self.assertIsNone(xml.find('.//REQUESTDATA'))

    async def test_custom_purchase_type_follows_its_native_parent(self):
        parent=ET.fromstring('<VOUCHERTYPE NAME="Local Purchases"><PARENT>Purchase</PARENT></VOUCHERTYPE>')
        with patch('app.services.native_duplicates.route_tally_xml',new=AsyncMock(return_value=self.response('Local Purchases'))),patch(
            'app.services.native_duplicates.TallyGateway.collection',new=AsyncMock(return_value=[parent])):
            found=await find_native_duplicates(self.client,self.v)
        self.assertEqual(found[0]['master_id'],'17')

    async def test_incomplete_export_does_not_mean_no_duplicates(self):
        with patch('app.services.native_duplicates.route_tally_xml',new=AsyncMock(return_value='<ENVELOPE/>')):
            with self.assertRaises(HTTPException) as failure: await find_native_duplicates(self.client,self.v)
        self.assertEqual(failure.exception.status_code,503)

    async def test_internal_purchase_sequence_is_not_the_supplier_reference(self):
        self.v.bill_ref='17'
        with patch('app.services.native_duplicates.route_tally_xml',new=AsyncMock(return_value=self.response())):
            self.assertEqual(await find_native_duplicates(self.client,self.v),[])

    def test_document_text_cannot_become_executable_tdl(self):
        for reference in ('INV" OR Yes','INV\\','INV\n1'):
            with self.assertRaises(HTTPException): duplicate_query('Company',reference,'20260101','20261231')
