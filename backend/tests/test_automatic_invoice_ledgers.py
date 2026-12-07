import unittest
from datetime import date
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree as ET
from fastapi import HTTPException
from app.services.voucher_ledger_setup import ensure_approved_invoice_ledgers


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
