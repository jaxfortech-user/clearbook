import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from xml.etree import ElementTree as ET

from fastapi import HTTPException

from app.api.v1.reports import get_balance_sheet
from app.core import tally_routing as routing
from app.services.native_balance_sheet import parse_balance_sheet


def statement(*rows):
    return "<ENVELOPE>" + "".join(
        f"<BSNAME><DSPACCNAME><DSPDISPNAME>{name}</DSPDISPNAME></DSPACCNAME></BSNAME>"
        f"<BSAMT><BSSUBAMT/><BSMAINAMT>{amount}</BSMAINAMT></BSAMT>"
        "<BSAMT><BSSUBAMT/><BSMAINAMT/></BSAMT>" for name, amount in rows
    ) + "</ENVELOPE>"


COMPANY = '<ENVELOPE><COMPANY NAME="A &amp; B"><GUID>good</GUID><BOOKSFROM>20260601</BOOKSFROM></COMPANY></ENVELOPE>'
REPORT = statement(("Capital Account", "500"), ("Current Liabilities", "200"),
                   ("Profit &amp; Loss A/c", "-20"), ("Fixed Assets", "-300"),
                   ("Current Assets", "(-) 380"))


class NativeBalanceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        client = SimpleNamespace(id="a", tally_company="A & B", tally_setup={"company_guid": "good"})
        result = Mock()
        result.scalar_one.return_value = client
        self.db = SimpleNamespace(execute=AsyncMock(return_value=result))
        self.request = SimpleNamespace(scope={}, is_disconnected=AsyncMock(return_value=False))
        pc = SimpleNamespace(id="bs-pc", name="Test PC")
        self.enterContext(patch.object(routing, "_connector_for_client", AsyncMock(return_value=pc)))
        self.enterContext(patch.object(routing, "REPORT_PAUSE", 0))
        self.addCleanup(routing._report_backoff.pop, ("connector", pc.id), None)
        for key, value in {"is_connected": True, "has_pending_request": False,
                           "tally_alive": True, "company_open": True}.items():
            self.enterContext(patch.object(routing.tunnel_manager, key, return_value=value))
        self.send = self.enterContext(patch.object(routing.tunnel_manager, "send_and_wait", AsyncMock()))

    async def read(self):
        return await get_balance_sheet(self.request, "a", "2026-06-30", self.db)

    async def test_only_identity_and_condensed_report(self):
        self.send.side_effect = [COMPANY, REPORT]
        result = await self.read()
        self.assertTrue(result["balanced"])
        self.assertEqual(result["company_guid"], "good")
        self.assertEqual(result["total_assets"], 680)
        self.assertEqual(result["total_equity"], 480)
        self.assertEqual(result["total_liabilities"], 200)
        self.assertEqual(result["total_liabilities_and_equity"], 680)
        identity, report = [ET.fromstring(c.args[1]) for c in self.send.await_args_list]
        self.assertEqual(identity.findtext(".//SUBTYPE"), "Company")
        self.assertEqual(identity.findtext(".//SVFROMDATE"), "20260630")
        self.assertEqual(report.findtext(".//ID"), "Balance Sheet")
        self.assertEqual(report.findtext(".//SVTODATE"), "30-Jun-2026")
        self.assertEqual(report.findtext(".//SVCURRENTCOMPANY"), "A & B")
        self.assertEqual(report.findtext(".//EXPLODEFLAG"), "No")
        for xml in (identity, report):
            self.assertEqual(xml.findtext(".//TALLYREQUEST"), "Export")

    async def test_timeout_stops_without_retry_or_snapshot(self):
        self.send.side_effect = [COMPANY, TimeoutError()]
        for message in ("No entries were sent", "recovering"):
            with self.assertRaises(HTTPException) as err:
                await self.read()
            self.assertEqual(err.exception.status_code, 409)
            self.assertIn(message, err.exception.detail)
        self.assertEqual(self.send.await_count, 2)

    async def test_identity_and_books_start_checked_before_report(self):
        for company in (COMPANY.replace("good", "other"), COMPANY.replace("20260601", "20260701")):
            self.send.reset_mock()
            self.send.return_value = company
            with self.assertRaises(HTTPException):
                await self.read()
            self.send.assert_awaited_once()

    def test_condensed_explicit_empty_groups_and_trailing_blank(self):
        xml = statement(("Capital Account", ""), ("Loans (Liability)", ""),
                        ("Current Liabilities", "20584.55"), ("Profit &amp; Loss A/c", "7463.00"),
                        ("Fixed Assets", "-1800.00"), ("Current Assets", "-26247.55"),
                        ("Investments", "")).replace("<BSAMT><BSSUBAMT/><BSMAINAMT/></BSAMT>", "")
        result = parse_balance_sheet(xml)
        self.assertEqual(result["total_assets"], 28047.55)
        self.assertEqual(result["total_liabilities_and_equity"], 28047.55)
        self.assertEqual(result["total_equity"], 7463)
        self.assertEqual(result["liabilities"][0]["amount"], 0)
        self.assertEqual(result["assets"][-1]["amount"], 0)
        for broken in (xml.replace("<BSMAINAMT></BSMAINAMT>", "", 1),
                       xml.replace("<BSAMT><BSSUBAMT/><BSMAINAMT></BSMAINAMT></BSAMT>", "", 1),
                       statement(("Capital Account", ""), ("Current Assets", ""))):
            with self.assertRaises(ValueError):
                parse_balance_sheet(broken)

    def test_blank_first_column_does_not_hide_populated_amount(self):
        xml = REPORT.replace("<BSAMT>", "<BSAMT><BSSUBAMT/><BSMAINAMT/></BSAMT><BSAMT>", 1)
        self.assertEqual(parse_balance_sheet(xml), parse_balance_sheet(REPORT))

    def test_refuses_incomplete_ambiguous_and_unbalanced_responses(self):
        for xml in ("<ENVELOPE/>", REPORT.replace("500", "500.01"), REPORT.replace("500", "NaN"),
                    REPORT.replace("500", ""), REPORT.replace("Current Assets", "Fixed Assets"),
                    REPORT.replace("Fixed Assets", "Custom group"), REPORT.replace("Fixed Assets", "Suspense A/c"),
                    REPORT.replace("<BSSUBAMT/>", "<BSSUBAMT>100</BSSUBAMT>"),
                    REPORT.replace("<BSMAINAMT/>", "<BSMAINAMT>100</BSMAINAMT>")):
            with self.subTest(xml=xml), self.assertRaises(ValueError):
                parse_balance_sheet(xml)
