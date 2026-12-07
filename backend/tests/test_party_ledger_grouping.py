import unittest
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree as ET
from types import SimpleNamespace as NS
from app.api.v1.tally import _ensure_ledgers_via_tunnel


class PartyLedgerGroupingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.gateway = NS(collection=AsyncMock(return_value=[]))
        patcher = patch('app.services.linked_tally.TallyGateway',return_value=self.gateway)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_explicit_customer_role_takes_precedence_over_maintenance_keyword(self):
        entries = [{'ledger_name': 'Palm Vista Maintenance LLC', 'is_debit': False}]
        with patch('app.core.tally_routing.route_tally_xml', AsyncMock(return_value='<RESPONSE><CREATED>1</CREATED></RESPONSE>')) as send:
            await _ensure_ledgers_via_tunnel('Company', None, entries, 'Receipt',
                party_name='Palm Vista Maintenance LLC', party_data={'buyer_name': 'Palm Vista Maintenance LLC', 'buyer_trn': '100000000000102'})
        ledger = ET.fromstring(send.await_args.args[1]).find('.//LEDGER')
        self.assertEqual(ledger.findtext('PARENT'), 'Sundry Debtors')
        self.assertEqual(ledger.findtext('VATTINNUMBER'), '100000000000102')
        self.assertIsNone(ledger.find('VATREGISTRATIONNUMBER'))

    async def test_explicit_supplier_role_takes_precedence_over_transport_keyword(self):
        entries = [{'ledger_name': 'Bayline Transport LLC', 'is_debit': True}]
        with patch('app.core.tally_routing.route_tally_xml', AsyncMock(return_value='<RESPONSE><CREATED>1</CREATED></RESPONSE>')) as send:
            await _ensure_ledgers_via_tunnel('Company', None, entries, 'Payment', party_name='Bayline Transport LLC')
        self.assertEqual(ET.fromstring(send.await_args.args[1]).findtext('.//LEDGER/PARENT'), 'Sundry Creditors')

    async def test_expense_row_still_uses_its_expense_group(self):
        entries = [{'ledger_name': 'Maintenance Expense', 'is_debit': True}]
        with patch('app.core.tally_routing.route_tally_xml', AsyncMock(return_value='<RESPONSE><CREATED>1</CREATED></RESPONSE>')) as send:
            await _ensure_ledgers_via_tunnel('Company', None, entries, 'Payment', party_name='TechFlow LLC')
        self.assertEqual(ET.fromstring(send.await_args.args[1]).findtext('.//LEDGER/PARENT'), 'Indirect Expenses')

    async def test_existing_expense_is_never_recreated_or_reclassified(self):
        self.gateway.collection.return_value=[ET.fromstring(
            '<LEDGER NAME="Freight &amp; Delivery Expenses"><PARENT>Indirect Expenses</PARENT></LEDGER>')]
        with patch('app.core.tally_routing.route_tally_xml',AsyncMock()) as send:
            result=await _ensure_ledgers_via_tunnel('Company',None,
                [{'ledger_name':'Freight & Delivery Expenses','is_debit':True,'amount':600}], 'Purchase')
        self.assertEqual(result,[])
        send.assert_not_awaited()

    async def test_unreadable_catalog_never_triggers_blind_master_creation(self):
        self.gateway.collection.side_effect=RuntimeError('No catalog')
        with patch('app.core.tally_routing.route_tally_xml',AsyncMock()) as send:
            with self.assertRaises(RuntimeError):
                await _ensure_ledgers_via_tunnel('Company',None,
                    [{'ledger_name':'Freight & Delivery Expenses','is_debit':True}], 'Purchase')
        send.assert_not_awaited()

    async def test_changed_company_cannot_change_masters(self):
        self.gateway.object=AsyncMock(return_value=ET.fromstring('<COMPANY><GUID>other</GUID></COMPANY>'))
        with patch('app.core.tally_routing.route_tally_xml',AsyncMock()) as send:
            with self.assertRaises(RuntimeError):
                await _ensure_ledgers_via_tunnel('Company',NS(tally_setup={'company_guid':'bound'}),
                    [{'ledger_name':'Freight & Delivery Expenses','is_debit':True}], 'Purchase')
        send.assert_not_awaited()
