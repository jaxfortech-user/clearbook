import unittest
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree as ET
from app.api.v1.tally import _ensure_ledgers_via_tunnel


class PartyLedgerGroupingTests(unittest.IsolatedAsyncioTestCase):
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
