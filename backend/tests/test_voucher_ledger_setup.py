import unittest
from contextlib import asynccontextmanager
from datetime import date
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree as ET
from fastapi import HTTPException
from app.services.voucher_ledger_setup import ledger_proposals, create_reviewed_ledgers
from app.api.v1.vouchers import setup_voucher_ledgers, VoucherLedgerSetupRequest


@asynccontextmanager
async def unlocked(*args):
    yield


class VoucherLedgerSetupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = NS(id='client', tenant_id='tenant', tally_company='Company', tally_setup={'company_guid':'guid'})
        self.voucher = NS(id='v', tenant_id='tenant', client_id='client', status='draft', voucher_type='Purchase',
                          voucher_date=date(2026,5,9), party_name='Oasis', stock_items=[], approved_entries=None,
                          ledger_entries=[{'ledger_name':'Purchase Account'}, {'ledger_name':'Input VAT 5%'}, {'ledger_name':'Oasis'}])
        self.rows = [NS(tally_name='Purchase Account', group='Purchase Accounts'),
                     NS(tally_name='Input VAT 5%', group='Duties & Taxes'),
                     NS(tally_name='Oasis', group='Sundry Debtors'),
                     NS(tally_name='Unrelated', group='Purchase Accounts')]
        self.db = NS(execute=AsyncMock(return_value=NS(scalars=lambda:NS(all=lambda:self.rows))), commit=AsyncMock())
        self.items = [{'name':'Purchase Account','group':'Purchase Accounts'}]

    async def test_proposals_are_only_required_nonparty_ledgers_from_tenant_chart(self):
        result = await ledger_proposals(self.db,self.client,self.voucher)
        self.assertEqual(result, {'purchase account':self.items[0]})
        query = str(self.db.execute.await_args.args[0].compile(compile_kwargs={'literal_binds':True}))
        self.assertIn("ledgers.tenant_id = 'tenant'", query)
        self.assertIn('ledgers.is_active = true',query)

    async def test_conflicting_chart_definitions_are_not_proposed(self):
        self.rows.append(NS(tally_name='Purchase Account',group='Sales Accounts'))
        self.assertEqual(await ledger_proposals(self.db,self.client,self.voucher),{})

    async def invoke(self, *, identity='guid', existing=None, readback=True, items=None):
        node = ET.fromstring('<LEDGER NAME="Purchase Account"><NAME>Purchase Account</NAME><PARENT>Purchase Accounts</PARENT></LEDGER>')
        before = [] if existing is None else [ET.fromstring(f'<LEDGER NAME="Purchase Account"><NAME>Purchase Account</NAME><PARENT>{existing}</PARENT></LEDGER>')]
        gateway=NS(object=AsyncMock(return_value=ET.fromstring(f'<COMPANY><GUID>{identity}</GUID></COMPANY>')),
                   collection=AsyncMock(side_effect=[before, [node] if readback else []]))
        sender=AsyncMock(return_value='<RESPONSE><CREATED>1</CREATED></RESPONSE>')
        with patch('app.services.voucher_ledger_setup.TallyGateway',return_value=gateway), \
             patch('app.services.voucher_ledger_setup.company_post_lock',unlocked), \
             patch('app.services.voucher_ledger_setup.route_tally_xml',sender), \
             patch('app.services.voucher_ledger_setup.audit_log',AsyncMock()) as audit:
            try:
                result=await create_reviewed_ledgers(self.db,self.client,self.voucher,items or self.items,'guid','ca@example.test')
            except HTTPException as exc:
                result=exc
        return result,sender,audit

    async def test_mixed_purchase_can_prepare_its_saved_standard_service_account(self):
        self.voucher.stock_items = [dict(name="Paper", quantity=1, unit_price=100, per="Pcs", amount=100)]
        self.voucher.approved_entries = [dict(ledger_name="Service Charges", amount=20, is_debit=True)]
        self.rows = [
            NS(tally_name="Service Charges", group="Indirect Expenses")]
        proposals = await ledger_proposals(self.db, self.client, self.voucher)
        self.assertEqual(proposals['service charges'], dict(name="Service Charges", group="Indirect Expenses"))

    async def test_create_reads_back_group_and_never_posts_invoice_or_unrelated_master(self):
        result,sender,audit=await self.invoke()
        self.assertTrue(result['verified'])
        sender.assert_awaited_once()
        xml=ET.fromstring(sender.await_args.args[1])
        self.assertEqual(xml.findtext('.//SVCURRENTCOMPANY'),'Company')
        self.assertIsNone(xml.find('.//VOUCHER'))
        ledger=xml.find('.//LEDGER')
        self.assertEqual(ledger.get('NAME'),'Purchase Account')
        self.assertEqual(ledger.get('ACTION'),'Create')
        self.assertIsNone(ledger.find('OPENINGBALANCE'))
        self.assertEqual(audit.await_count,2)

    async def test_existing_correct_ledger_is_verified_without_another_write(self):
        result,sender,_=await self.invoke(existing='Purchase Accounts')
        self.assertTrue(result['verified'])
        sender.assert_not_awaited()

    async def test_wrong_company_existing_group_and_unrelated_requests_cannot_write(self):
        for kwargs in ({'identity':'other-guid'},{'existing':'Sundry Debtors'},
                       {'items':[{'name':'Unrelated','group':'Purchase Accounts'}]},
                       {'items':[{'name':'Oasis','group':'Sundry Debtors'}]}):
            result,sender,_=await self.invoke(**kwargs)
            self.assertIsInstance(result,HTTPException)
            sender.assert_not_awaited()

    async def test_import_success_without_readback_is_not_verification(self):
        result,_,_=await self.invoke(readback=False)
        self.assertIsInstance(result,HTTPException)
        self.assertEqual(result.status_code,409)

    async def test_endpoint_requires_ca_and_explicit_review(self):
        for role,reviewed,status in [('staff',True,403),('ca_admin',False,422)]:
            with self.assertRaises(HTTPException) as caught:
                await setup_voucher_ledgers('v',VoucherLedgerSetupRequest(reviewed=reviewed,company_guid='guid',ledgers=self.items),
                                           self.db,NS(role=role,tenant_id='tenant'))
            self.assertEqual(caught.exception.status_code,status)
        self.db.execute.assert_not_awaited()

    async def test_endpoint_lookup_is_tenant_scoped(self):
        self.db.execute=AsyncMock(return_value=NS(scalar_one_or_none=lambda:None))
        with self.assertRaises(HTTPException) as caught:
            await setup_voucher_ledgers('v',VoucherLedgerSetupRequest(reviewed=True,company_guid='guid',ledgers=self.items),
                                       self.db,NS(role='ca_admin',tenant_id='tenant'))
        self.assertEqual(caught.exception.status_code,404)
        query=str(self.db.execute.await_args.args[0].compile(compile_kwargs={'literal_binds':True}))
        self.assertIn("vouchers.tenant_id = 'tenant'",query)
