import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from xml.etree import ElementTree as ET

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.v1 import reports
from app.core import tally_routing as routing
from app.core.database import get_db
from app.services.profit_loss import parse_profit_loss


def statement(*rows):
    return "<ENVELOPE>" + "".join(
        f"<DSPACCNAME><DSPDISPNAME>{name}</DSPDISPNAME></DSPACCNAME>"
        f"<PLAMT><PLSUBAMT/><BSMAINAMT>{amount}</BSMAINAMT></PLAMT>"
        "<PLAMT><PLSUBAMT/><BSMAINAMT/></PLAMT>" for name, amount in rows
    ) + "</ENVELOPE>"


REPORT = statement(("Sales Accounts", "1,000.00"), ("Opening Stock", "-80"),
                   ("Purchase Accounts", "-400"), ("Closing Stock", "50"),
                   ("Direct Expenses", "-20"), ("Gross Profit c/o", "-550"),
                   ("Gross Profit b/f", "550"), ("Indirect Income", "10"),
                   ("Indirect Expenses", "-200"), ("Nett Profit", "-360"))
COMPANY = '<ENVELOPE><COMPANY NAME="A &amp; B"><GUID>verified</GUID></COMPANY></ENVELOPE>'


def vertical_statement(opening="", purchases="-15175.00", closing="-3577.00", cost="-11598.00"):
    rows = [("Sales Accounts", "", "21591.00"), ("Cost of Sales :", "", cost),
            ("Opening Stock", opening, ""), ("Add: Purchase Accounts", purchases, ""),
            ("Less: Closing Stock", closing, ""), ("Indirect Expenses", "", "-2530.00")]
    return "<ENVELOPE>" + "".join(
        f"<DSPACCNAME><DSPDISPNAME>{name}</DSPDISPNAME></DSPACCNAME>"
        f"<PLAMT><PLSUBAMT>{sub}</PLSUBAMT><BSMAINAMT>{main}</BSMAINAMT></PLAMT>"
        for name, sub, main in rows) + "</ENVELOPE>"


class ProfitTests(unittest.IsolatedAsyncioTestCase):
    async def test_vertical_export_without_profit_rows(self):
        self.send.side_effect = [COMPANY, vertical_statement()]
        response = await self.api.get(self.dashboard)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(self.send.await_count, 2)
        self.assertEqual(data["stock_bridge"], {"opening": 0, "net_purchases": 15175, "closing": 3577})
        self.assertEqual(data["expenses"][0]["amount"], 11598)
        self.assertEqual(data["total_expenses"], 14128)
        self.assertEqual((data["gross_profit"], data["net_profit"]), (9993, 7463))

    def test_vertical_stock_and_total_checks(self):
        raw = vertical_statement(opening="-500", cost="-12098")
        self.assertEqual(parse_profit_loss(raw)["net_profit"], 6963)
        for invalid in (vertical_statement(cost="-11597"), raw.replace("Opening Stock", "Other"),
                        raw.replace("Add: Purchase Accounts", "Less: Closing Stock"),
                        raw.replace("</ENVELOPE>", statement(("Nett Profit", "999")).removeprefix("<ENVELOPE>")),
                        raw.replace("<PLSUBAMT>-500</PLSUBAMT><BSMAINAMT></BSMAINAMT>", ""),
                        raw.replace("-3577.00", "3577.00")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_profit_loss(invalid)

    def setUp(self):
        client = SimpleNamespace(id="id", name="A", tally_company="A & B", tally_setup={"company_guid": "verified"})
        db = AsyncMock()
        db.execute.return_value = Mock()
        db.execute.return_value.scalar_one_or_none.return_value = client
        app = FastAPI()
        app.include_router(reports.router)
        app.dependency_overrides[reports._require_report_client] = lambda: client
        app.dependency_overrides[get_db] = lambda: db
        self.api = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.api.aclose)
        pc = SimpleNamespace(id="profit-test", name="PC")
        self.enterContext(patch.object(routing, "_connector_for_client", AsyncMock(return_value=pc)))
        self.enterContext(patch.object(routing, "REPORT_PAUSE", 0))
        self.addCleanup(routing._report_backoff.pop, ("connector", pc.id), None)
        for key, value in {"is_connected": True, "has_pending_request": False,
                           "tally_alive": True, "company_open": True}.items():
            self.enterContext(patch.object(routing.tunnel_manager, key, return_value=value))
        self.send = self.enterContext(patch.object(routing.tunnel_manager, "send_and_wait", AsyncMock()))
        query = "client_id=id&from_date=2026-06-01&to_date=2026-06-30"
        self.dashboard = "/trading-dashboard/profit?" + query
        self.pl = "/tally?report_type=profit_loss&" + query

    async def test_both_routes_use_only_verified_company_and_native_period(self):
        for url in (self.dashboard, self.pl):
            self.send.reset_mock()
            self.send.side_effect = [COMPANY, REPORT]
            response = await self.api.get(url)
            self.assertEqual(response.status_code, 200, response.text)
            data = response.json()
            self.assertEqual((data["gross_profit"], data["net_profit"]), (550, 360))
            self.assertEqual((data["total_income"], data["total_expenses"]), (1010, 650))
            self.assertEqual(data["stock_bridge"], {"opening": 80, "net_purchases": 400, "closing": 50})
            self.assertEqual(data["company_guid"], "verified")
            self.assertEqual(self.send.await_count, 2)
            identity, report = [ET.fromstring(c.args[1]) for c in self.send.await_args_list]
            self.assertEqual(identity.findtext(".//SUBTYPE"), "Company")
            self.assertEqual(identity.findtext(".//SVFROMDATE"), "20260601")
            self.assertEqual(report.findtext(".//ID"), "Profit and Loss")
            self.assertEqual(report.findtext(".//SVCURRENTCOMPANY"), "A & B")
            self.assertEqual(report.findtext(".//SVFROMDATE"), "01-Jun-2026")
            self.assertEqual(report.findtext(".//SVTODATE"), "30-Jun-2026")
            self.assertEqual(report.findtext(".//EXPLODEFLAG"), "No")

    async def test_timeout_no_retry_or_stock_fallback(self):
        self.send.side_effect = [COMPANY, TimeoutError()]
        result = await self.api.get(self.dashboard)
        self.assertEqual(result.status_code, 409)
        self.assertIn("No entries were sent", result.text)
        self.assertIn("recovering", (await self.api.get(self.pl)).text)
        self.assertEqual(self.send.await_count, 2)

    async def test_wrong_company_stops_before_export(self):
        self.send.return_value = COMPANY.replace("verified", "different")
        self.assertEqual((await self.api.get(self.dashboard)).status_code, 409)
        self.send.assert_awaited_once()

    def test_loss_and_unsigned_display(self):
        data = parse_profit_loss(statement(("Sales Accounts", "25.25"), ("Purchase Accounts", "40"),
                                           ("Gross Loss", "14.75"), ("Net Loss", "14.75")))
        self.assertEqual(data["net_profit"], -14.75)
        self.assertEqual(data["gross_profit"], -14.75)

    def test_malformed_partial_conflicting_or_ambiguous_totals_fail(self):
        for raw in ("<ENVELOPE/>", REPORT.replace("360", "359"), REPORT.replace("550", "599"),
                    REPORT.replace("400", "NaN"), REPORT.replace("Closing Stock", "Custom Group"),
                    REPORT.replace("Closing Stock", "Sales Accounts"), REPORT.replace("Nett Profit", "Total"),
                    REPORT.replace("<PLSUBAMT/>", "<PLSUBAMT>12</PLSUBAMT>"),
                    REPORT.replace("1,000.00", "")):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_profit_loss(raw)
