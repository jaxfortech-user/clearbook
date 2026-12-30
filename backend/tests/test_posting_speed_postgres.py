"""How much Jaxfor asks Tally for while posting, and that nothing old is ever trusted after a write."""
import os
import re
import unittest
from datetime import date, timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

from sqlalchemy import select

from app.core import tally_reuse, tally_routing
from app.models.accounting_work import AccountingJob
from app.services.linked_tally import TallyGateway, run_workflow
from test_linked_tally import MemoryStore, voucher
import test_month_close_postgres as month


class Books:
    """A company with history. It applies each request's dates and counts what it had to export."""
    def __init__(self, months=0, items=("Pipe 25 mm & fittings",)):
        self.items, self.vouchers, self.reads, self.rows, self.sent = items, [], [], 0, []
        for i in range(months * 100):
            day = date(2026, 1, 1) + timedelta(days=i % 120)
            self.vouchers.append(ET.fromstring(f'<VOUCHER REMOTEID="old-{i}"><DATE>{day:%Y%m%d}</DATE><VOUCHERTYPENAME>Journal</VOUCHERTYPENAME>'
                                               f'<REFERENCE>OLD-{i}</REFERENCE><MASTERID>{i + 1}</MASTERID></VOUCHER>'))
        self.vouchers.append(self.stock_row("opening", "Receipt Note", "20260101", 100, "OPEN-1"))

    def stock_row(self, key, kind, day, qty, ref):
        name = escape(self.items[0])
        return ET.fromstring(f'<VOUCHER REMOTEID="{key}"><DATE>{day}</DATE><VOUCHERTYPENAME>{kind}</VOUCHERTYPENAME><REFERENCE>{ref}</REFERENCE>'
            f'<MASTERID>99{len(self.vouchers)}</MASTERID><ALLINVENTORYENTRIES.LIST><STOCKITEMNAME>{name}</STOCKITEMNAME>'
            f'<ISDEEMEDPOSITIVE>{"Yes" if qty > 0 else "No"}</ISDEEMEDPOSITIVE><ACTUALQTY>{abs(qty)} Metre</ACTUALQTY><BATCHALLOCATIONS.LIST>'
            f'<GODOWNNAME>Main Warehouse</GODOWNNAME><BATCHNAME>Primary Batch</BATCHNAME><ACTUALQTY>{abs(qty)} Metre</ACTUALQTY>'
            f'</BATCHALLOCATIONS.LIST></ALLINVENTORYENTRIES.LIST></VOUCHER>')

    def balance(self):
        total = 0
        for v in self.vouchers:
            if v.findtext("VOUCHERTYPENAME") in ("Receipt Note", "Delivery Note"):
                for line in v.findall("ALLINVENTORYENTRIES.LIST"):
                    qty = float((line.findtext("ACTUALQTY") or line.findtext("BILLEDQTY")).split()[0])
                    total += abs(qty) * (1 if line.findtext("ISDEEMEDPOSITIVE") == "Yes" else -1)
        return total

    async def dispatch(self, client, xml, connector, key):
        root = ET.fromstring(xml)
        if root.findtext(".//TALLYREQUEST").startswith("Import"):
            node = root.find(".//VOUCHER")
            ET.SubElement(node, "MASTERID").text = str(5000 + len(self.sent))
            self.vouchers.append(node)
            self.sent.append(node.findtext("VOUCHERTYPENAME"))
            return "<RESPONSE><CREATED>1</CREATED><ERRORS>0</ERRORS></RESPONSE>"
        name = root.findtext(".//SUBTYPE") or root.findtext(".//HEADER/ID")
        self.reads.append(name)
        item = escape(self.items[0])
        if name == "Company":
            return '<ENVELOPE><COMPANY NAME="Test Company"><GUID>g</GUID><ISTRACKINGON>Yes</ISTRACKINGON><BOOKSFROM>20260101</BOOKSFROM></COMPANY></ENVELOPE>'
        body = {"CBGodowns": "<GODOWN NAME='Main Warehouse'/>", "CBUnits": "<UNIT NAME='Metre'><DECIMALPLACES>2</DECIMALPLACES></UNIT>",
                "CBStockGroups": "<STOCKGROUP NAME='Pipes'/>", "CBItemOpeningBatches": f'<STOCKITEM NAME="{item}"/>',
                "CBStockItems": f'<STOCKITEM NAME="{item}"><BASEUNITS>Metre</BASEUNITS><PARENT>Pipes</PARENT></STOCKITEM>',
                "CBOpeningStock": f'<STOCKITEM NAME="{item}"><OPENINGBALANCE>0</OPENINGBALANCE></STOCKITEM>',
                "CBClosingStock": f'<STOCKITEM NAME="{item}"><BASEUNITS>Metre</BASEUNITS><CLOSINGBALANCE>{self.balance():g} Metre</CLOSINGBALANCE></STOCKITEM>',
                "CBPolicyCurrencies": "<CURRENCY NAME='AED'/>"}.get(name)
        if body is None:
            first, last = root.findtext(".//SVFROMDATE"), root.findtext(".//SVTODATE")
            rows = [v for v in self.vouchers if first <= v.findtext("DATE") <= last]
            self.rows += len(rows)
            body = "".join(ET.tostring(v, encoding="unicode") for v in rows)
        return f"<ENVELOPE><COLLECTION>{body}</COLLECTION></ENVELOPE>"


CLIENT = dict(id="client", tenant_id="tenant", name="Test Company", trn=None, tally_company="Test Company", connector_id=None, is_active=True,
              tally_setup={"company_guid": "g"}, tally_inventory_mappings={}, tally_host="x", tally_port=1, tally_direct_mode=True)


class Reuse(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tally_reuse._answers.clear()

    async def sale(self, books, posting=True):
        from contextlib import nullcontext
        client, v = NS(**CLIENT), voucher()
        gateway = TallyGateway(client, "Test Company", date(2026, 5, 6), v.voucher_date)
        with patch.object(tally_routing, "_dispatch", books.dispatch), patch.object(tally_routing, "_connector_for_client", AsyncMock(return_value=None)), \
                patch("app.services.posting_controls.dispatch_fence", lambda *a: nullcontext()), \
                (tally_reuse.posting('run') if posting else nullcontext()):
            result = await run_workflow(v, "Test Company", gateway, MemoryStore())
        return result

    async def test_a_stock_sale_reads_the_history_far_less_and_posts_the_same(self):
        measured = {}
        for posting in (False, True):
            tally_reuse._answers.clear()
            books = Books(3)
            self.assertTrue((await self.sale(books, posting))["verified"])
            self.assertEqual(books.sent, ["Delivery Note"] * 3 + ["Sales"])
            self.assertEqual(books.balance(), 70)
            measured[posting] = (len(books.reads), books.rows)
        print("reads and voucher rows, without and with reuse:", measured)
        self.assertLess(measured[True][0], measured[False][0])
        # One full history before each of the four writes, and single days after them.
        self.assertLess(measured[True][1], 4.5 * 302 + 60)

    async def test_an_answer_never_outlives_what_it_describes(self):
        client, other = NS(**CLIENT), NS(**{**CLIENT, "id": "other", "tally_company": "Other"})
        ask = lambda name: f"<ENVELOPE><HEADER><ID>{name}</ID></HEADER></ENVELOPE>"
        good = "<ENVELOPE><COLLECTION></COLLECTION></ENVELOPE>"
        tally_reuse.remember(client, ask("CBUnits"), good)
        self.assertIsNone(tally_reuse.recall(client, ask("CBUnits")))              # not a posting job
        with tally_reuse.posting('run'):
            for name in ("CBUnits", "CBLinkedVouchers", "CBSomethingElse"):
                tally_reuse.remember(client, ask(name), good)
            self.assertEqual(tally_reuse.recall(client, ask("CBUnits")), good)
            self.assertIsNone(tally_reuse.recall(client, ask("CBSomethingElse")))
            self.assertIsNone(tally_reuse.recall(other, ask("CBUnits")))           # another company
            self.assertIsNone(tally_reuse.recall(NS(**{**CLIENT, "tally_setup": {"company_guid": "new"}}), ask("CBUnits")))
            with tally_reuse.posting("next month"):
                self.assertIsNone(tally_reuse.recall(client, ask("CBUnits")))      # another approval
            tally_reuse.forget(client, masters=False)                              # an entry is about to be sent
            self.assertIsNone(tally_reuse.recall(client, ask("CBLinkedVouchers")))
            self.assertEqual(tally_reuse.recall(client, ask("CBUnits")), good)
            tally_reuse.forget(client, masters=True)                               # a ledger or item is about to change
            self.assertIsNone(tally_reuse.recall(client, ask("CBUnits")))
            for bad in ("<ENVELOPE/>", "", "<RESPONSE><LINEERROR>x</LINEERROR></RESPONSE>", good + "<LINEERROR>x</LINEERROR>"):
                tally_reuse.remember(client, ask("CBUnits"), bad)
                self.assertIsNone(tally_reuse.recall(client, ask("CBUnits")), bad)
            for name, seconds in (("CBUnits", tally_reuse.MASTER_SECONDS), ("CBLinkedVouchers", tally_reuse.MOMENT_SECONDS)):
                with patch.object(tally_reuse, "monotonic", return_value=1000):
                    tally_reuse.remember(client, ask(name), good)
                for later, there in ((seconds - 1, True), (seconds + 1, False)):
                    with patch.object(tally_reuse, "monotonic", return_value=1000 + later):
                        self.assertEqual(tally_reuse.recall(client, ask(name)) is not None, there, (name, later))

    async def test_a_sent_entry_that_moved_or_doubled_is_still_found(self):
        books, client = Books(1), NS(**CLIENT)
        gateway = TallyGateway(client, "Test Company", date(2026, 5, 6), date(2026, 5, 19))
        with patch.object(tally_routing, "_dispatch", books.dispatch), patch.object(tally_routing, "_connector_for_client", AsyncMock(return_value=None)):
            books.vouchers.append(books.stock_row("mine", "Delivery Note", "20260507", -5, "N-1"))
            found = await gateway.find_sent("mine", date(2026, 5, 6), source_number="N-1", voucher_type="Delivery Note")
            self.assertEqual(found.findtext("DATE"), "20260507")
            self.assertIsNone(await gateway.find_sent("absent", date(2026, 5, 6), source_number="N-9", voucher_type="Delivery Note"))
            books.vouchers.append(books.stock_row("mine", "Delivery Note", "20260507", -5, "N-1"))
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                await gateway.find_sent("mine", date(2026, 5, 7), source_number="N-1", voucher_type="Delivery Note")


@unittest.skipUnless(month.base.TEST_URL, "Requires an explicitly configured isolated PostgreSQL test database")
class Month(month.MonthClose):
    async def test_a_ledger_added_in_tally_after_a_stop_is_seen_at_once(self):
        tally, view = await self.ready()
        full = dict(month.LEDGERS)
        with patch.object(month, "LEDGERS", {k: v for k, v in full.items() if k != month.BANK}):
            await self.approve(view)
            self.assertTrue(await self.work(tally, 200))
        stopped = await self.api("month_view", "2026-05")
        self.assertEqual(stopped["run"]["state"], "needs_attention")
        await self.api("resume_month", "2026-05")
        self.assertTrue(await self.work(tally, 200))
        self.assertEqual((await self.api("month_view", "2026-05"))["run"]["state"], "completed")
        self.assertEqual(sorted(tally.order), ["Payment", "Purchase", "Receipt", "Sales"])

    async def test_the_month_asks_tally_less_and_analyses_once(self):
        tally, view = await self.ready()
        original, asked = tally.dispatch, []
        async def dispatch(client, xml, connector, key):
            asked.append(ET.fromstring(xml).findtext(".//VOUCHER/VOUCHERTYPENAME") or "read")
            return await original(client, xml, connector, key)
        tally.dispatch = dispatch
        async with self.sessions() as db:
            jobs = (await db.scalars(select(AccountingJob.action))).all()
        self.assertEqual(jobs.count("batch_analysis"), 1, jobs)      # four documents prepared, one comparison
        await self.approve(view)
        self.assertTrue(await self.work(tally, 200))
        self.assertEqual((await self.api("month_view", "2026-05"))["run"]["state"], "completed")
        print("reads for four simple entries:", asked.count("read"))
        self.assertLessEqual(asked.count("read"), 26)
        self.assertEqual(len(asked) - asked.count("read"), 4)


for name in [n for n in vars(month.MonthClose) if n.startswith("test_")]:
    setattr(Month, name, None)

if __name__ == "__main__":
    unittest.main()
