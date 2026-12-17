import unittest
from contextlib import asynccontextmanager
from datetime import date
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree as ET
from fastapi import HTTPException
from app.services.voucher_ledger_setup import ensure_approved_invoice_ledgers, ledger_proposals


class AutomaticInvoiceLedgerTests(unittest.IsolatedAsyncioTestCase):
    async def invoke(self, *, status='approved', allow_create=True, existing=None):
        client = NS(tally_company='Company', tally_setup={'company_guid': 'guid'})
        voucher = NS(voucher_type='Sales', voucher_date=date(2026, 5, 8), status=status)
        nodes = [] if existing is None else [ET.fromstring(f'<LEDGER NAME="Sales Account"><PARENT>{existing}</PARENT></LEDGER>')]
        gateway = NS(collection=AsyncMock(return_value=nodes))
        with patch('app.services.voucher_ledger_setup.ledger_proposals', AsyncMock(return_value={'sales account': {'name': 'Sales Account', 'group': 'Sales Accounts'}})), \
             patch('app.services.voucher_ledger_setup.TallyGateway', return_value=gateway), \
             patch('app.services.voucher_ledger_setup.create_reviewed_ledgers', AsyncMock()) as create:
            try:
                result = await ensure_approved_invoice_ledgers(None, client, voucher, allow_create=allow_create, actor='ca@example.test')
            except HTTPException as exc:
                result = exc
        return result, create

    async def test_approved_post_creates_only_required_allowlisted_invoice_ledger(self):
        result, create = await self.invoke()
        self.assertIsNone(result)
        create.assert_awaited_once()
        self.assertEqual(create.await_args.args[3], [{'name': 'Sales Account', 'group': 'Sales Accounts'}])
        self.assertEqual(create.await_args.args[4:], ('guid', 'ca@example.test'))

    async def test_draft_cannot_create_missing_ledger(self):
        result, create = await self.invoke(status='draft')
        self.assertEqual(result.status_code, 409)
        create.assert_not_awaited()

    async def test_staff_cannot_create_missing_ledger(self):
        result, create = await self.invoke(allow_create=False)
        self.assertEqual(result.status_code, 409)
        create.assert_not_awaited()

    async def test_existing_correct_master_needs_no_setup_write(self):
        result, create = await self.invoke(existing='Sales Accounts')
        self.assertIsNone(result)
        create.assert_not_awaited()

    async def test_existing_wrong_group_is_never_overwritten(self):
        result, create = await self.invoke(existing='Indirect Expenses')
        self.assertEqual(result.status_code, 409)
        create.assert_not_awaited()

    async def test_existing_service_expense_group_is_preserved_but_nonexpense_blocks(self):
        voucher=NS(voucher_type='Purchase',voucher_date=date(2026,5,15),status='approved')
        client=NS(tally_company='Company')
        for group in ('Direct Expenses','Sundry Debtors'):
            node=ET.Element('LEDGER',NAME='Freight & Delivery Expenses')
            ET.SubElement(node,'PARENT').text=group
            gateway=NS(collection=AsyncMock(return_value=[node]))
            with patch('app.services.voucher_ledger_setup.ledger_proposals',AsyncMock(return_value={
                    'freight & delivery expenses':{'name':'Freight & Delivery Expenses','group':'Indirect Expenses'}})), \
                 patch('app.services.voucher_ledger_setup.TallyGateway',return_value=gateway), \
                 patch('app.services.voucher_ledger_setup.create_reviewed_ledgers',AsyncMock()) as create:
                if group=='Direct Expenses':
                    await ensure_approved_invoice_ledgers(None,client,voucher,allow_create=True)
                else:
                    with self.assertRaises(HTTPException):
                        await ensure_approved_invoice_ledgers(None,client,voucher,allow_create=True)
                create.assert_not_awaited()

    async def test_approved_service_post_creates_and_verifies_only_required_expense(self):
        client = NS(id='client', tenant_id='firm', tally_company='Company', tally_setup={'company_guid':'guid'})
        voucher = NS(id='voucher', voucher_type='Purchase', voucher_date=date(2026,5,15), status='approved',
                     approved_entries=None, stock_items=[], party_name='Supplier',
                     ledger_entries=[{'ledger_name':'Freight & Delivery Expenses'},
                                     {'ledger_name':'Supplier'}, {'ledger_name':'Input VAT 5%'}])
        rows = [NS(tally_name='Freight & Delivery Expenses',group='Indirect Expenses'),
                NS(tally_name='Repairs & Maintenance',group='Indirect Expenses'),
                NS(tally_name='Supplier',group='Sundry Creditors')]
        db = NS(execute=AsyncMock(return_value=NS(scalars=lambda:NS(all=lambda:rows))),commit=AsyncMock())
        node = ET.fromstring('<LEDGER NAME="Freight &amp; Delivery Expenses"><PARENT>Indirect Expenses</PARENT></LEDGER>')
        gateway = NS(object=AsyncMock(return_value=ET.fromstring('<COMPANY><GUID>guid</GUID></COMPANY>')),
                     collection=AsyncMock(side_effect=[[],[],[node]]))
        @asynccontextmanager
        async def unlocked(*args):
            yield
        with patch('app.services.voucher_ledger_setup.TallyGateway',return_value=gateway), \
             patch('app.services.voucher_ledger_setup.company_post_lock',unlocked), \
             patch('app.services.voucher_ledger_setup.route_tally_xml',AsyncMock(return_value='<RESPONSE><CREATED>1</CREATED></RESPONSE>')) as send, \
             patch('app.services.voucher_ledger_setup.audit_log',AsyncMock()):
            await ensure_approved_invoice_ledgers(db,client,voucher,allow_create=True)
        send.assert_awaited_once()
        xml = ET.fromstring(send.await_args.args[1])
        self.assertEqual(xml.find('.//LEDGER').get('NAME'),'Freight & Delivery Expenses')
        self.assertEqual(xml.findtext('.//LEDGER/PARENT'),'Indirect Expenses')
        self.assertIsNone(xml.find('.//VOUCHER'))
        self.assertEqual(gateway.collection.await_count,3)

    async def test_expense_proposals_reject_unapproved_names_groups_and_stock_invoices(self):
        client=NS(id='client', tenant_id='firm')
        voucher=NS(voucher_type='Purchase',approved_entries=None,stock_items=[],party_name='Supplier',
                   ledger_entries=[{'ledger_name':'Freight & Delivery Expenses'},{'ledger_name':'Random Expense'}])
        rows=[NS(tally_name='Freight & Delivery Expenses',group='Indirect Expenses'),
              NS(tally_name='Random Expense',group='Indirect Expenses')]
        db=NS(execute=AsyncMock(return_value=NS(scalars=lambda:NS(all=lambda:rows))))
        result=await ledger_proposals(db,client,voucher)
        self.assertEqual(list(result),['freight & delivery expenses'])
        rows[0].group='Sundry Debtors'
        self.assertEqual(await ledger_proposals(db,client,voucher),{})
