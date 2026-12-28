import unittest
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree as ET

from fastapi import FastAPI
from httpx import AsyncClient, ASGITransport

from app.api.v1 import reports
from app.core.database import get_db
from app.core import tally_routing as routing
from app.services import report_views as views, financial_reports as financial
from app.services.tally_report_data import tally_report_vouchers

AUG = date(2026, 8, 1)
END = date(2026, 8, 31)
COMPANY = ET.fromstring("<COMPANY><GUID>good</GUID><BOOKSFROM>20260729</BOOKSFROM></COMPANY>")
BILL = ET.fromstring("""<VOUCHER><DATE>20260809</DATE><GUID>abc</GUID><MASTERID>77</MASTERID>
<VOUCHERTYPENAME>Sales</VOUCHERTYPENAME><VOUCHERNUMBER>21</VOUCHERNUMBER>
<PARTYLEDGERNAME>Palm</PARTYLEDGERNAME>
<LEDGERENTRIES.LIST><LEDGERNAME>Palm</LEDGERNAME><AMOUNT>-105</AMOUNT></LEDGERENTRIES.LIST>
<LEDGERENTRIES.LIST><LEDGERNAME>Output VAT</LEDGERNAME><AMOUNT>5</AMOUNT></LEDGERENTRIES.LIST>
<ALLINVENTORYENTRIES.LIST><STOCKITEMNAME>Valve</STOCKITEMNAME><ACTUALQTY>-2 Pcs</ACTUALQTY>
<AMOUNT>100</AMOUNT><ACCOUNTINGALLOCATIONS.LIST><LEDGERNAME>Sales</LEDGERNAME>
<AMOUNT>100</AMOUNT></ACCOUNTINGALLOCATIONS.LIST></ALLINVENTORYENTRIES.LIST></VOUCHER>""")


TRIAL = "<ENVELOPE>" + "".join(
    f"<DSPACCNAME><DSPDISPNAME>{name}</DSPDISPNAME></DSPACCNAME>"
    f"<DSPACCINFO><DSPCLDRAMT><DSPCLDRAMTA>{dr}</DSPCLDRAMTA></DSPCLDRAMT>"
    f"<DSPCLCRAMT><DSPCLCRAMTA>{cr}</DSPCLCRAMTA></DSPCLCRAMT></DSPACCINFO>"
    for name, dr, cr in [("Loans", "", ""), ("Current Assets", "-40", ""), ("Capital Account", "", "40")]
) + "</ENVELOPE>"


class ReportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = SimpleNamespace(id="test", name="Test", tenant_id="firm", tally_company="Test",
                                      tally_setup={"company_guid": "good"}, tally_direct_mode=False)
        self.connector = SimpleNamespace(id="test-pc", name="Test PC")
        self.enterContext(patch.object(routing, "_connector_for_client", AsyncMock(return_value=self.connector)))
        self.enterContext(patch.object(routing, "REPORT_PAUSE", 0))
        self.addCleanup(routing._report_backoff.pop, ("connector", "test-pc"), None)

    async def test_all_routes_use_guard_and_busy_request_does_not_export(self):
        app = FastAPI()
        app.include_router(reports.router)
        app.dependency_overrides[reports._require_report_client] = lambda: self.client
        app.dependency_overrides[get_db] = lambda: None
        for route in reports.router.routes:
            self.assertIn(reports._protect_reports, [d.call for d in route.dependant.dependencies])
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://unit") as api:
            with patch.object(views, "report_view", AsyncMock(return_value={"rows": [], "metrics": {}})) as read:
                url = "/views/day-book?client_id=test&from_date=2026-08-01&to_date=2026-08-31"
                async with routing.dashboard_tally_read(self.client):
                    self.assertEqual((await api.get(url)).status_code, 409)
                read.assert_not_awaited()
                result = await api.get(url)
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(result.json()["source"], "tally_live")
                read.assert_awaited_once()
                self.assertFalse(routing._active_dashboard_pcs)

    async def test_timeout_does_not_retry_and_next_read_cools_down(self):
        xml = "<TALLYREQUEST>Export</TALLYREQUEST>"
        manager = routing.tunnel_manager
        with patch.object(manager, "is_connected", return_value=True), patch.object(manager, "tally_alive", return_value=True), patch.object(manager, "send_and_wait", AsyncMock(side_effect=TimeoutError())) as send:
            async with routing.dashboard_tally_read(self.client):
                with self.assertRaises(TimeoutError):
                    await routing.route_tally_xml(self.client, xml)
            async with routing.dashboard_tally_read(self.client):
                with self.assertRaisesRegex(ConnectionError, "recovering"):
                    await routing.route_tally_xml(self.client, xml)
            send.assert_awaited_once()

    async def test_connector_timeout_is_not_a_missing_collection(self):
        manager = routing.tunnel_manager
        with patch.object(manager, "is_connected", return_value=True), patch.object(
                manager, "tally_alive", return_value=True), patch.object(
                manager, "send_and_wait", AsyncMock(return_value="<ERROR>Tally did not respond.</ERROR>")) as send:
            async with routing.dashboard_tally_read(self.client):
                xml = "<TALLYREQUEST>Export</TALLYREQUEST>"
                with self.assertRaisesRegex(ConnectionError, "did not respond"):
                    await routing.route_tally_xml(self.client, xml)
                with self.assertRaisesRegex(ConnectionError, "recovering"):
                    await routing.route_tally_xml(self.client, xml)
            send.assert_awaited_once()

    async def test_cancelled_export_pauses_pc_across_companies(self):
        import asyncio
        manager = routing.tunnel_manager
        xml = "<TALLYREQUEST>Export</TALLYREQUEST>"
        other = SimpleNamespace(id="other", tally_company="Different")
        with patch.object(manager, "is_connected", return_value=True), patch.object(
                manager, "tally_alive", return_value=True), patch.object(
                manager, "send_and_wait", AsyncMock(side_effect=asyncio.CancelledError())) as send:
            async with routing.dashboard_tally_read(self.client):
                with self.assertRaisesRegex(ValueError, "switch companies"):
                    await routing.route_tally_xml(other, xml)
                with self.assertRaises(asyncio.CancelledError):
                    await routing.route_tally_xml(self.client, xml)
            async with routing.dashboard_tally_read(other):
                with self.assertRaisesRegex(ConnectionError, "recovering"):
                    await routing.route_tally_xml(other, xml)
            send.assert_awaited_once()

    async def test_native_ledger_points_validate_membership_and_dates(self):
        gateway = views.TallyGateway(self.client, "Test & Co", AUG, END)
        catalog = ({"Loans": ""}, {"current assets": ("Current Assets", "Loans"),
                                   "capital account": ("Capital Account", "Loans")})
        with patch.object(financial, "route_tally_xml", AsyncMock(side_effect=[
                TRIAL, TRIAL.replace("Current Assets", "Loans"), TRIAL.replace("Capital Account", "Current Assets"),
                TRIAL.replace("Current Assets", "Unknown"), TRIAL.replace("-40", "NaN"),
                TRIAL.replace("<DSPCLCRAMTA>40</DSPCLCRAMTA>", "")])) as send:
            rows = await financial.ledger_point(gateway, catalog, END)
            self.assertEqual(rows, {"Current Assets": ("Loans", 40), "Capital Account": ("Loans", -40)})
            request = ET.fromstring(send.await_args.args[1])
            self.assertEqual(request.findtext(".//SVCURRENTCOMPANY"), "Test & Co")
            self.assertEqual(request.findtext(".//SVTODATE"), "31-Aug-2026")
            self.assertEqual(request.findtext(".//EXPLODEFLAG"), "Yes")
            self.assertEqual(request.findtext(".//ID"), "Trial Balance")
            self.assertIsNone(request.find(".//TDL"))
            for _ in range(5):
                with self.assertRaises(ValueError):
                    await financial.ledger_point(gateway, catalog, END)
            self.assertEqual(send.await_count, 6)

    async def test_collapsed_groups_checked_against_separate_debit_and_credit_totals(self):
        gateway = views.TallyGateway(self.client, "Test", AUG, END)
        catalog = ({"Duties & Taxes": "Primary"}, {
            "input": ("Input", "Duties & Taxes"), "output": ("Output", "Duties & Taxes")})
        def row(name, dr="", cr=""):
            return (f"<DSPACCNAME><DSPDISPNAME>{name}</DSPDISPNAME></DSPACCNAME>"
                    f"<DSPACCINFO><DSPCLDRAMT><DSPCLDRAMTA>{dr}</DSPCLDRAMTA></DSPCLDRAMT>"
                    f"<DSPCLCRAMT><DSPCLCRAMTA>{cr}</DSPCLCRAMTA></DSPCLCRAMT></DSPACCINFO>")
        def ledger(value):
            return ET.fromstring(f"<LEDGER><PARENT>Duties &amp; Taxes</PARENT>"
                                 f"<CLOSINGBALANCE>{value}</CLOSINGBALANCE></LEDGER>")
        xml = ("<ENVELOPE>" + row("Opening Stock") + row("Sales Bills to Make")
               + row("Purchase Bills to Come") + row("Duties &amp; Taxes", "-10", "15") + "</ENVELOPE>")
        with patch.object(financial, "route_tally_xml", AsyncMock(return_value=xml)) as send, patch.object(
                views.TallyGateway, "object", AsyncMock(side_effect=[
                    ledger(-10), ledger(15), ledger(-11), ledger(16), TimeoutError()])) as read:
            result = await financial.ledger_point(gateway, catalog, END)
            self.assertEqual(result, {"Input": ("Duties & Taxes", 10), "Output": ("Duties & Taxes", -15)})
            with self.assertRaisesRegex(ValueError, "do not match"):
                await financial.ledger_point(gateway, catalog, END)
            with self.assertRaises(TimeoutError):
                await financial.ledger_point(gateway, catalog, END)
            for invalid in (xml.replace(row("Opening Stock"), row("Opening Stock", "-10")),
                            xml.replace(row("Opening Stock"), row("Input", "-10"))):
                send.return_value = invalid
                with self.assertRaises(ValueError):
                    await financial.ledger_point(gateway, catalog, END)
            self.assertEqual(read.await_count, 5)

    async def test_audit_reports_compare_independent_totals_without_calculated_collections(self):
        def chart(label, kind, fields):
            self.assertNotIn("ClosingBalance", fields)
            if kind == "Group":
                return [ET.fromstring('<GROUP NAME="Loans"/>')]
            return [ET.fromstring(f'<LEDGER NAME="{name}"><PARENT>Loans</PARENT><OPENINGBALANCE>0</OPENINGBALANCE></LEDGER>')
                    for name in ("Current Assets", "Capital Account")]
        with patch.object(views.TallyGateway, "object", AsyncMock(return_value=COMPANY)), patch.object(
                views.TallyGateway, "collection", AsyncMock(side_effect=chart)), patch.object(
                financial, "route_tally_xml", AsyncMock(return_value=TRIAL)) as send, patch.object(
                views, "tally_report_vouchers", AsyncMock(return_value=[])) as vouchers:
            for view in ("month-end", "accounting-exceptions", "tally-reconciliation"):
                report = await views.controls(self.client, date(2026, 7, 29), END, view)
                self.assertEqual(report["metrics"]["Ledger exceptions"], 2)
            self.assertEqual(send.await_count, 3)
            send.side_effect = TimeoutError()
            with self.assertRaises(TimeoutError):
                await views.controls(self.client, AUG, END, "tally-reconciliation")
            self.assertEqual(send.await_count, 4)
            self.assertEqual(vouchers.await_count, 3)

    async def test_inventory_only_skips_ledgers(self):
        with patch.object(views.TallyGateway, "object", AsyncMock(return_value=COMPANY)), patch.object(
                financial, "financial_ledgers", AsyncMock(return_value=[])) as ledgers, patch.object(
                financial, "stock_summary_nodes", AsyncMock(return_value=[])) as summary, patch.object(
                financial, "ledger_point", AsyncMock(side_effect=AssertionError)) as balances:
            with self.assertRaisesRegex(ValueError, "start of books"):
                await financial.snapshot(self.client, date(2026, 1, 1))
            await financial.snapshot(self.client, END, purpose="inventory")
            ledgers.assert_not_awaited()
            balances.assert_not_awaited()
            summary.assert_awaited_once()

    async def test_disconnect_stops_next_batch_and_does_not_retry(self):
        manager = routing.tunnel_manager
        with patch.object(manager, "is_connected", return_value=True), patch.object(
                manager, "tally_alive", return_value=True), patch.object(
                manager, "send_and_wait", AsyncMock(side_effect=ConnectionError("disconnected during request"))) as send:
            with self.assertRaisesRegex(ConnectionError, "disconnected"):
                await tally_report_vouchers(self.client, AUG, END)
            with self.assertRaisesRegex(ConnectionError, "recovering"):
                await tally_report_vouchers(self.client, AUG, END)
            send.assert_awaited_once()

    async def test_trial_balance_only_reads_identity_and_condensed_report(self):
        company = '<ENVELOPE><COMPANY NAME="Test"><GUID>good</GUID><BOOKSFROM>20260729</BOOKSFROM></COMPANY></ENVELOPE>'
        manager = routing.tunnel_manager
        db = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: self.client)))
        with patch.object(manager, "is_connected", return_value=True), patch.object(
                manager, "tally_alive", return_value=True), patch.object(
                manager, "send_and_wait", AsyncMock(side_effect=[company, TRIAL, company, TimeoutError()])) as send:
            async with routing.dashboard_tally_read(self.client):
                report = await reports.get_tally_report("test", "trial_balance", str(AUG), str(END), db)
            self.assertEqual(report["totals"], {"debit": 40, "credit": 40})
            first, second = [ET.fromstring(c.args[1]) for c in send.await_args_list]
            self.assertEqual(first.findtext(".//SUBTYPE"), "Company")
            for tag, value in {"TYPE":"Data", "ID":"Trial Balance", "EXPLODEFLAG":"No",
                               "SVCURRENTCOMPANY":"Test", "SVFROMDATE":"01-Aug-2026",
                               "SVTODATE":"31-Aug-2026", "TALLYREQUEST":"Export"}.items():
                self.assertEqual(second.findtext(".//" + tag), value)
            self.assertIsNone(second.find(".//TDL"))
            from app.services.native_trial_balance import read_trial_balance
            async with routing.dashboard_tally_read(self.client):
                with self.assertRaises(TimeoutError):
                    await read_trial_balance(self.client, AUG, END)
                with self.assertRaisesRegex(ConnectionError, "recovering"):
                    await read_trial_balance(self.client, AUG, END)
            self.assertEqual(send.await_count, 4)

    def test_condensed_trial_validates_each_column_and_exact_totals(self):
        from app.services.native_trial_balance import parse_trial_balance
        rows = parse_trial_balance(TRIAL)["groups"][0]["entries"]
        self.assertEqual([r["ledger"] for r in rows], ["Current Assets", "Capital Account"])
        self.assertEqual(rows[0]["closing_dr"], 40)
        for bad in (TRIAL.replace("-40", "-40.01"), TRIAL.replace("-40", "NaN"),
                    TRIAL.replace("Current Assets", "Capital Account"),
                    TRIAL.replace("<DSPCLCRAMTA></DSPCLCRAMTA>", "", 1),
                    TRIAL.replace("-40", "").replace("40", ""), "<ENVELOPE/>"):
            with self.assertRaises(ValueError):
                parse_trial_balance(bad)

    async def test_vat_reads_only_mapped_and_vat_ledgers_and_keeps_differences(self):
        catalog = [ET.fromstring(f'<LEDGER NAME="{name}"><PARENT>Duties &amp; Taxes</PARENT></LEDGER>')
                   for name in ("Output VAT", "Input Tax", "Cash", "Sales")]
        self.client.tally_setup["vat_control_ledgers"] = ["input tax"]
        calls = []
        async def read(gateway, kind, name, fields):
            if kind == "Company":
                return COMPANY
            calls.append((name, gateway.last, fields[-1]))
            value = 4 if name == "Output VAT" and gateway.last == END else 0
            return ET.fromstring(f"<LEDGER><CLOSINGBALANCE>{value}</CLOSINGBALANCE></LEDGER>")
        with patch.object(views.TallyGateway, "object", read), patch.object(
                views.TallyGateway, "collection", AsyncMock(return_value=catalog)) as chart, patch.object(
                views, "ledger_point", AsyncMock(side_effect=AssertionError)), patch.object(
                views.TallyGateway, "_vouchers", AsyncMock(return_value=[BILL])):
            result = await views.controls(self.client, AUG, END, "vat-reconciliation")
        self.assertEqual(chart.await_args.args[-1], ["Name", "Parent"])
        self.assertEqual(calls, [(name, cutoff, "ClosingBalance")
                                 for cutoff in (date(2026, 7, 31), END) for name in ("Output VAT", "Input Tax")])
        self.assertEqual(result["metrics"]["Ledger exceptions"], 1)
        self.assertEqual(result["rows"][1]["Difference"], 1)

    async def test_vat_first_day_missing_control_and_timeout(self):
        gateway = views.TallyGateway(self.client, "Test", AUG, END)
        catalog = [ET.fromstring(f'<LEDGER NAME="{name}"/>') for name in ("Input VAT", "Other VAT")]
        with patch.object(gateway, "collection", AsyncMock(return_value=catalog)), patch.object(
                views.TallyGateway, "object", AsyncMock(side_effect=[
                    ET.fromstring("<LEDGER><OPENINGBALANCE>-20</OPENINGBALANCE></LEDGER>"),
                    TimeoutError()])) as read, patch.object(
                views, "ledger_point", AsyncMock(side_effect=AssertionError)):
            with self.assertRaises(ValueError):
                await views.vat_snapshots(gateway, AUG, AUG, END, ["Missing"])
            read.assert_not_awaited()
            with self.assertRaises(TimeoutError):
                await views.vat_snapshots(gateway, AUG, AUG, END, ["Input VAT"], exact=True)
            self.assertEqual([(c.args[1], c.args[2][-1]) for c in read.await_args_list],
                             [("Input VAT", "OpeningBalance"), ("Input VAT", "ClosingBalance")])

    async def test_bank_controls_only_read_bank_balances(self):
        calls = []
        async def read(gateway, kind, name, fields):
            if kind == "Company":
                return COMPANY
            calls.append((name, gateway.last, fields[-1]))
            return ET.fromstring('<LEDGER><CLOSINGBALANCE>-51454.05</CLOSINGBALANCE></LEDGER>')
        groups = [ET.fromstring('<GROUP NAME="Local"><PARENT>Bank Accounts</PARENT></GROUP>')]
        ledgers = [ET.fromstring('<LEDGER NAME="Bank"><PARENT>Local</PARENT></LEDGER>'),
                   ET.fromstring('<LEDGER NAME="Sales"><PARENT>Sales Accounts</PARENT></LEDGER>')]
        with patch.object(views.TallyGateway, "object", read), patch.object(
                views.TallyGateway, "collection", AsyncMock(side_effect=[groups, ledgers])), patch.object(
                views, "ledger_point", AsyncMock(side_effect=AssertionError)), patch.object(
                views, "tally_report_vouchers", AsyncMock(return_value=[])):
            report = await views.controls(self.client, AUG, END, "bank-statements")
        self.assertEqual(calls, [("Bank", date(2026, 7, 31), "ClosingBalance"), ("Bank", END, "ClosingBalance")])
        self.assertEqual(report["rows"][0]["Opening"], Decimal("51454.05"))
        self.assertEqual(report["rows"][0]["Closing"], Decimal("51454.05"))

    async def test_month_windows_and_report_projections(self):
        with patch.object(views.TallyGateway, "object", AsyncMock(return_value=COMPANY)), patch.object(
                views.TallyGateway, "_vouchers", AsyncMock(return_value=[BILL])) as export:
            rows = await tally_report_vouchers(self.client, date(1900, 1, 1), END, include_inventory=True)
        self.assertEqual(len(rows), 1)
        self.assertEqual([call.args[:2] for call in export.await_args_list],
                         [(date(2026, 7, 29), date(2026, 7, 31)), (AUG, END)])
        self.assertNotIn("*", export.await_args.args[2])
        self.assertEqual(views.journal_rows(rows, "day-book")[0]["Credit"], 105)
        self.assertEqual(views.journal_rows(rows, "stock-movement")[0]["Actual qty"], "-2 Pcs")
        self.assertEqual(views.journal_rows(rows, "invoice-audit")[0]["Tally ID"], "abc")
        self.assertEqual(views.vat_dashboard(rows)["metrics"]["Output VAT"], 5)
        before = {"Palm": ("Debtors", Decimal(0)), "Sales": ("Income", Decimal(0)), "Output VAT": ("Tax", Decimal(0))}
        after = {"Palm": ("Debtors", Decimal(105)), "Sales": ("Income", Decimal(-100)), "Output VAT": ("Tax", Decimal(-4))}
        for view in views.CONTROLS:
            data = views.reconcile(before, after, rows, view, {"Palm"}, [])
            self.assertEqual(data["metrics"]["Ledger exceptions"], 0 if view == "bank-statements" else 1)
            if view == "accounting-exceptions":
                self.assertEqual(len(data["rows"]), 1)
                self.assertEqual(data["rows"][0]["Difference"], 1)

    async def test_native_stock_summary_never_requests_computed_stock_master_values(self):
        gateway = views.TallyGateway(self.client, "Test", AUG, END)
        def masters(*args):
            return {"Valve": ET.fromstring('<STOCKITEM NAME="Valve"><OPENINGVALUE>-40</OPENINGVALUE></STOCKITEM>')}
        xml = ("<ENVELOPE><DSPACCNAME><DSPDISPNAME>Valve</DSPDISPNAME></DSPACCNAME>"
               "<DSPSTKINFO><DSPSTKCL><DSPCLQTY>3 Pcs</DSPCLQTY><DSPCLAMTA>-60</DSPCLAMTA>"
               "</DSPSTKCL></DSPSTKINFO></ENVELOPE>")
        with patch.object(gateway, "stock_collection", AsyncMock(side_effect=masters)) as catalog, patch(
                "app.services.financial_reports.route_tally_xml",
                AsyncMock(side_effect=[xml, "<ENVELOPE/>", xml.replace("Valve", "Primary")])) as send:
            data = views.stock_rows(await views.stock_summary_nodes(gateway), "stock-valuation")
            self.assertEqual(data["metrics"]["Closing value (AED)"], 60)
            self.assertFalse({"ClosingBalance", "ClosingValue", "OpeningValue", "CostingMethod"} & set(catalog.await_args.args[1]))
            self.assertIn("<ID>Stock Summary</ID>", send.await_args.args[1])
            for _ in range(2):
                with self.assertRaises(ValueError):
                    await views.stock_summary_nodes(gateway)

    async def test_stock_identity_and_incomplete_response(self):
        with patch.object(views.TallyGateway, "object", AsyncMock(return_value=COMPANY)), patch.object(
                views, "ledger_point", AsyncMock(return_value=[])) as export:
            self.client.tally_setup = {"company_guid": "different"}
            with self.assertRaises(ValueError):
                await views.inventory(self.client, AUG, END, "stock-summary")
            export.assert_not_awaited()
        with self.assertRaises(ValueError):
            views.stock_rows([ET.fromstring('<STOCKITEM NAME="Missing"/>')], "stock-summary")
        item = ET.fromstring('<STOCKITEM NAME="Valve"><OPENINGBALANCE>5 Pcs</OPENINGBALANCE>'
                             '<CLOSINGBALANCE>3 Pcs</CLOSINGBALANCE><CLOSINGVALUE>-60</CLOSINGVALUE></STOCKITEM>')
        for view in views.INVENTORY:
            self.assertEqual(views.stock_rows([item], view)["metrics"]["Closing value (AED)"], 60)
