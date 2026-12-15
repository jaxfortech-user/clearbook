from datetime import date
from decimal import Decimal
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
import xml.etree.ElementTree as ET

from app.services.tally_report_data import _voucher_row
from app.core.tally_routing import dashboard_tally_read, route_tally_xml
from app.services.trading_dashboard import closing_position, dashboard_activity, trading_activity


def voucher(date_text, kind, party, entries, stock="", invoice=False):
    ledger_xml = "".join(
        f"<LEDGERENTRIES.LIST><LEDGERNAME>{ledger}</LEDGERNAME><AMOUNT>{amount}</AMOUNT></LEDGERENTRIES.LIST>"
        for ledger, amount in entries
    )
    return _voucher_row(ET.fromstring(
        f"<VOUCHER><DATE>{date_text}</DATE><VOUCHERTYPENAME>{kind}</VOUCHERTYPENAME>"
        f"<ISINVOICE>{'Yes' if invoice else 'No'}</ISINVOICE><PARTYLEDGERNAME>{party}</PARTYLEDGERNAME>"
        f"{ledger_xml}{stock}</VOUCHER>"
    ), include_inventory=True)


class TradingDashboardTests(unittest.TestCase):
    def test_register_groups_returns_and_cash_transfers_use_distinct_bases(self):
        stock = "<ALLINVENTORYENTRIES.LIST><STOCKITEMNAME>Valve</STOCKITEMNAME><AMOUNT>100</AMOUNT></ALLINVENTORYENTRIES.LIST>"
        chart = [{"name": name, "groups": {group}} for name, group in (
            ("Customer", "Sundry Debtors"), ("Supplier", "Sundry Creditors"), ("Sales", "Sales Accounts"),
            ("Purchases", "Purchase Accounts"), ("VAT", "Duties & Taxes"),
            ("Bank", "Bank Accounts"), ("Cash", "Cash-in-Hand"),
        )]
        vouchers = [
            voucher("20260701", "Sales", "Customer", [("Customer", -105), ("Sales", 100), ("VAT", 5)], stock),
            voucher("20260702", "Credit Note", "Customer", [("Customer", 21), ("Sales", -20), ("VAT", -1)], stock.replace(">100<", ">-20<")),
            voucher("20260703", "Trade Purchase", "Supplier", [("Supplier", 63), ("Purchases", -60), ("VAT", -3)], invoice=True),
            voucher("20260704", "Debit Note", "Supplier", [("Supplier", -10.5), ("Purchases", 10), ("VAT", 0.5)]),
            voucher("20260705", "Receipt", "Customer", [("Bank", -84), ("Customer", 84)]),
            voucher("20260706", "Payment", "Supplier", [("Supplier", -52.5), ("Bank", 52.5)]),
            voucher("20260707", "Contra", "", [("Cash", -10), ("Bank", 10)]),
        ]
        result = trading_activity(vouchers, chart, date(2026, 7, 1), date(2026, 8, 1))
        self.assertEqual(result["sales"]["register"], 84)
        self.assertEqual(result["sales"]["accounts"], 80)
        self.assertEqual(result["sales"]["items"], [{"name": "Valve", "amount": 80}])
        self.assertEqual(result["purchases"]["register"], 52.5)
        self.assertEqual(result["purchases"]["accounts"], 50)
        self.assertEqual(result["purchases"]["invoice_count"], 1)
        self.assertEqual(result["sales"]["trend"][1], {"month": "2026-08", "register": 0, "accounts": 0})
        self.assertEqual(result["cash_flow"], {"in": 84, "out": 52.5, "net": 31.5})

    def test_closing_stock_is_counted_once_and_party_balances_preserve_sign(self):
        data = {"stock": Decimal(200), "stock_rows": [{"item_name": "Valve", "value": 200}], "ledgers": [
            {"name": "Cash", "groups": {"Cash-in-Hand", "Current Assets"}, "category": "assets", "balance": Decimal(10)},
            {"name": "Customer", "groups": {"Sundry Debtors", "Current Assets"}, "category": "assets", "balance": Decimal(-15)},
            {"name": "Supplier", "groups": {"Sundry Creditors", "Current Liabilities"}, "category": "liabilities", "balance": Decimal(-40)},
            {"name": "Stock", "groups": {"Stock-in-Hand", "Current Assets"}, "category": "stock", "balance": Decimal(200)},
        ]}
        result = closing_position(data)
        self.assertEqual(result["balances"]["Current Assets"], 195)
        self.assertEqual(result["balances"]["Current Liabilities"], 40)
        self.assertEqual(result["balances"]["Sundry Debtors"], -15)
        self.assertEqual(result["balances"]["Sundry Creditors"], 40)


class DashboardReadTests(unittest.IsolatedAsyncioTestCase):
    async def test_vouchers_use_month_windows_and_stop_after_first_failed_window(self):
        client = SimpleNamespace(tally_company="Sample", tally_setup={"company_guid": "verified"})
        with patch("app.services.trading_dashboard.TallyGateway.object", AsyncMock(return_value=ET.fromstring("<COMPANY><GUID>verified</GUID></COMPANY>"))), \
             patch("app.services.trading_dashboard.ledger_chart", AsyncMock(return_value=[])), \
             patch("app.services.trading_dashboard.report_voucher_window", AsyncMock(side_effect=[[], TimeoutError("Slow Tally")])) as window:
            with self.assertRaises(TimeoutError):
                await dashboard_activity(client, date(2026, 7, 10), date(2026, 9, 8))
        self.assertEqual([call.args[1:] for call in window.call_args_list], [
            (date(2026, 7, 10), date(2026, 7, 31)),
            (date(2026, 8, 1), date(2026, 8, 31)),
        ])

    async def test_dashboard_rejects_another_company_on_same_connector_and_does_not_retry(self):
        client = SimpleNamespace(id="a", tally_company="First", tally_direct_mode=False)
        other = SimpleNamespace(id="b", tally_company="Second", tally_direct_mode=False)
        connector = SimpleNamespace(id="shared-pc", name="Tally PC")
        with patch("app.core.tally_routing._connector_for_client", AsyncMock(return_value=connector)), \
             patch("app.core.tally_routing.tunnel_manager.is_connected", return_value=True), \
             patch("app.core.tally_routing.tunnel_manager.tally_alive", return_value=True), \
             patch("app.core.tally_routing.tunnel_manager.send_and_wait", AsyncMock(side_effect=TimeoutError("Slow Tally"))) as send:
            async with dashboard_tally_read(client):
                with self.assertRaisesRegex(ConnectionError, "already reading"):
                    async with dashboard_tally_read(other):
                        self.fail("The second dashboard was admitted")
                with self.assertRaises(TimeoutError):
                    await route_tally_xml(client, "<TALLYREQUEST>Export</TALLYREQUEST>")
            async with dashboard_tally_read(other):
                send.assert_awaited_once()
