"""One approval for a month: real preparation, approval, posting and read-back. Only Tally is simulated."""
import copy
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch
from xml.etree import ElementTree as ET

from fastapi import HTTPException
from sqlalchemy import select, update

import test_accounting_queue_postgres as base
import test_posting_end_to_end_postgres as e2e
from app.models.accounting_work import AccountingJob, AccountingReview
from app.models.client import Client
from app.models.document import Document
from app.models.posting_run import PostingRun
from app.models.voucher import Voucher

OWN, SUPPLIER, CUSTOMER = e2e.OWN, e2e.SUPPLIER, "Orchid Test Courier LLC"
BANK = "Test Bank - 001"
OWN_TRN, SUPPLIER_TRN, CUSTOMER_TRN = "100000057260500", "100000057260503", "100000057260506"
LEDGERS = {**e2e.LEDGERS, "Cash": "Cash-in-Hand", "Profit & Loss A/c": "Primary", CUSTOMER: "Sundry Debtors", "Service Revenue": "Sales Accounts",
           "Output VAT 5%": "Duties & Taxes", BANK: "Bank Accounts", "Sales Return": "Sales Accounts", "Equipment": "Fixed Assets",
           "Purchase Account": "Purchase Accounts", "Purchase Return": "Purchase Accounts", "Repairs": "Indirect Expenses"}


class Tally(e2e.Tally):
    def __init__(self):
        super().__init__()
        self.refuse, self.offline = set(), False

    async def dispatch(self, client, xml, connector, key):
        if self.offline:
            raise ConnectionError("Tally did not respond.")
        node = ET.fromstring(xml).find(".//VOUCHER")
        if node is not None and node.findtext("REFERENCE") in self.refuse:
            return "<RESPONSE><CREATED>0</CREATED><ERRORS>1</ERRORS><LINEERROR>Refused</LINEERROR></RESPONSE>"
        with patch.object(e2e, "LEDGERS", LEDGERS):
            return await super().dispatch(client, xml, connector, key)

    @property
    def order(self):
        return [v.findtext("VOUCHERTYPENAME") for v in self.vouchers]


async def held(self, items):
    return {i["name"]: "9" for i in items}


@unittest.skipUnless(base.TEST_URL, "Requires an explicitly configured isolated PostgreSQL test database")
class MonthClose(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = e2e.PostingEndToEnd.asyncSetUp
    asyncTearDown = e2e.PostingEndToEnd.asyncTearDown

    async def seed(self):
        from app.models.company_policy import CompanyPolicy
        from app.models.party import Party
        from app.models.tally_connector import TallyConnector
        from app.models.tenant import Tenant
        from app.models.user import User
        party = lambda pk, name, kind, trn: Party(id=pk, tenant_id="t", client_id="c", name=name, name_key=name.casefold(),
            kind=kind, address="Office 4, Al Barsha", city="Dubai", country="United Arab Emirates", trn=trn,
            sync_status="verified", synced_company=OWN)
        async with self.sessions() as db:
            db.add_all([Client(id="c", tenant_id="t", name=OWN, trn=OWN_TRN, connector_id="pc", tally_company=OWN,
                               tally_host="localhost", tally_port=9000,
                               tally_setup=dict(company=OWN, company_guid="g", catalog=dict(company=OWN, company_guid="g",
                                   ledger_names=list(LEDGERS), ledger_groups={k.casefold(): v for k, v in LEDGERS.items()},
                                   godowns=["Main Location"], stock_items=[dict(name="Drive belt DB-8", unit="Pcs", batchwise=False)]))),
                        Tenant(id="t", name="Firm", slug="firm"),
                        User(id="u", tenant_id="t", email="ca@example.test", role="ca_admin", hashed_password="unused"),
                        User(id="s", tenant_id="t", email="staff@example.test", role="staff", hashed_password="unused"),
                        TallyConnector(id="pc", tenant_id="t", name="PC", api_key="unused"),
                        CompanyPolicy(tenant_id="t", client_id="c", company_guid="g", verified_by="u",
                                      policy=dict(base_currency="AED", tax_registered=True, vat_rate=5)),
                        party("p1", SUPPLIER, "supplier", SUPPLIER_TRN), party("p2", CUSTOMER, "customer", CUSTOMER_TRN)])
            await db.commit()
            invoice = dict(currency="AED", source_text_method="pdf_text", vat_rate=5)
            line = lambda text, amount: [dict(description=text, quantity=1, unit="Job", unit_price=amount, amount=amount, vat_rate=5)]
            sale = f"""{OWN}
Workshop 12, Al Quoz, Dubai, UAE
TRN {OWN_TRN}
TAX INVOICE
Reference SI-1 | Date 06 May 2026
Customer / recipient
{CUSTOMER}
Office 4, Al Barsha, Dubai, UAE | TRN {CUSTOMER_TRN}
Service labour 1 Job 200.00 200.00
Total AED 210.00
"""
            self.add(db, "rent", "Purchase", date(2026, 5, 4), SUPPLIER, "WB-1", 3150, 150,
                     [("Rent Expense", 3000, True), ("Input VAT 5%", 150, True), (SUPPLIER, 3150, False)],
                     dict(invoice, document_type="purchase_invoice", vendor_name=SUPPLIER, vendor_trn=SUPPLIER_TRN,
                          buyer_name=OWN, buyer_trn=OWN_TRN, subtotal=3000, line_items=line("Workshop rent - May 2026", 3000),
                          source_text=e2e.SOURCE), "supplier_invoice")
            self.add(db, "sale", "Sales", date(2026, 5, 6), CUSTOMER, "SI-1", 210, 10,
                     [(CUSTOMER, 210, True), ("Service Revenue", 200, False), ("Output VAT 5%", 10, False)],
                     dict(invoice, document_type="sales_invoice", vendor_name=OWN, vendor_trn=OWN_TRN, buyer_name=CUSTOMER,
                          buyer_trn=CUSTOMER_TRN, subtotal=200, line_items=line("Service labour", 200), source_text=sale),
                     "our_sales_invoice")
            self.add(db, "pay", "Payment", date(2026, 5, 20), SUPPLIER, "WB-1", 3150, 0,
                     [(SUPPLIER, 3150, True, "WB-1"), (BANK, 3150, False)],
                     dict(currency="AED", document_type="payment_voucher", vendor_name=SUPPLIER, buyer_name=OWN,
                          settles_invoice_number="WB-1"), "our_payment_voucher", number="PV-1")
            self.add(db, "receipt", "Receipt", date(2026, 5, 16), CUSTOMER, "SI-1", 100, 0,
                     [(BANK, 100, True), (CUSTOMER, 100, False, "SI-1")],
                     dict(currency="AED", document_type="receipt", buyer_name=CUSTOMER, vendor_name=OWN,
                          settles_invoice_number="SI-1"), "our_receipt_voucher", number="RV-1")
            db.add(Document(id="broken", tenant_id="t", client_id="c", file_name="broken.pdf", status="failed",
                            extracted_data={}, content_hash="broken"))
            await db.commit()

    @staticmethod
    def add(db, pk, kind, day, party, ref, amount, vat, rows, data, side, number=None):
        db.add(Document(id=pk, tenant_id="t", client_id="c", file_name=pk + ".pdf", status="voucher_created",
                        confidence_score=.95, declared_side=side, content_hash=pk, document_type=data["document_type"],
                        extracted_data=dict(data, document_number=number or ref, invoice_number=number or ref,
                                            document_date=str(day), total_amount=amount, vat_amount=vat)))
        db.add(Voucher(id="v-" + pk, tenant_id="t", client_id="c", document_id=pk, voucher_type=kind, status="draft",
                       voucher_date=day, party_name=party, amount=amount, tax_amount=vat, bill_ref=ref, created_by="u",
                       invoice_subtype="accounting_invoice", narration=pk,
                       ledger_entries=[dict(ledger_name=r[0], amount=float(r[1]), is_debit=r[2],
                                            **({"bill_ref": r[3]} if len(r) > 3 else {})) for r in rows]))

    async def work(self, tally, steps=80):
        """Run the real worker until nothing is due, skipping retry delays."""
        from app.core import tally_routing
        from app.core.tally_tunnel import tunnel_manager
        tally_routing._report_backoff.clear()
        with patch("app.core.tally_routing._dispatch", tally.dispatch), \
                patch.object(tunnel_manager, "is_connected", return_value=True), \
                patch.object(tunnel_manager, "tally_alive", side_effect=lambda *a: not tally.offline):
            for _ in range(steps):
                if await base.jobs.work_once():
                    continue
                async with self.sessions() as db:
                    # Nothing is due now. Take the one that has waited longest.
                    job = (await db.scalars(select(AccountingJob).where(AccountingJob.state == "retry")
                                            .order_by(AccountingJob.updated_at).limit(1))).first()
                    if job is None:
                        return True
                    job.available_at = datetime.utcnow()
                    await db.commit()
        return False

    async def api(self, name, *args, user="u"):
        from app.api.v1 import month_close as api
        from app.models.user import User
        async with self.sessions() as db:
            return await getattr(api, name)("c", *args, db=db, user=await db.get(User, user))

    async def prepare(self, tally):
        from app.api.v1.accounting_review import prepare_company
        from app.models.user import User
        async with self.sessions() as db:
            await db.execute(update(Document).where(Document.id == "broken").values(status="archived"))
            await db.commit()
            await prepare_company("c", db, await db.get(User, "u"))
            await db.execute(update(Document).where(Document.id == "broken").values(status="failed"))
            await db.commit()
        self.assertTrue(await self.work(tally))
        return await self.api("month_view", None)

    async def approve(self, view):
        from app.api.v1.month_close import MonthApproval
        return await self.api("approve_month", view["month"], MonthApproval(reviewed=True, version=view["version"]))

    async def ready(self):
        await self.seed()
        tally = Tally()
        return tally, await self.prepare(tally)

    async def test_one_approval_posts_the_month_in_order(self):
        tally, view = await self.ready()
        self.assertEqual(view["month"], "2026-05")
        self.assertEqual([i["document_id"] for i in view["clean"]], ["rent", "sale", "receipt", "pay"], view["exceptions"])
        self.assertEqual([i["document_id"] for i in view["exceptions"]], ["broken"])
        self.assertEqual(next(i for i in view["clean"] if i["document_id"] == "pay")["after"], ["WB-1"])
        self.assertTrue(view["summary"]["balanced"])
        self.assertEqual(view["summary"]["debit"], "6610.00")
        await self.approve(view)
        with self.assertRaises(HTTPException) as again:
            await self.approve(view)
        self.assertEqual(again.exception.status_code, 409)
        self.assertTrue(await self.work(tally, 200))
        view = await self.api("month_view", "2026-05")
        self.assertEqual((view["run"]["state"], view["run"]["posted"], view["posted"]), ("completed", 4, 4), view["run"])
        self.assertEqual(sorted(tally.order[:2]), ["Purchase", "Sales"])
        self.assertEqual(tally.order[0], "Purchase")
        self.assertEqual(sorted(tally.order[2:]), ["Payment", "Receipt"])
        self.assertEqual(len(tally.vouchers), 4)
        self.assertEqual(view["clean"], [])

    async def test_a_refused_entry_stops_only_what_depends_on_it_and_resumes_once(self):
        tally, view = await self.ready()
        tally.refuse.add("WB-1")
        await self.approve(view)
        self.assertTrue(await self.work(tally, 200))
        view = await self.api("month_view", "2026-05")
        states = {i["document_id"]: i["state"] for i in view["run"]["items"]}
        self.assertEqual((view["run"]["state"], states), ("needs_attention", {"rent": "failed", "pay": "waiting"}))
        self.assertEqual(view["resumable"], 2)
        self.assertEqual(tally.order, ["Sales", "Receipt"])
        tally.refuse.clear()
        await self.api("resume_month", "2026-05")
        # The earlier request could still arrive, so nothing is sent until that is impossible.
        self.assertFalse(await self.work(tally, 40))
        self.assertNotIn("Purchase", tally.order)
        with patch("app.api.v1.vouchers.POSTING_STALE_AFTER", timedelta(0)):
            self.assertTrue(await self.work(tally, 200))
        view = await self.api("month_view", "2026-05")
        self.assertEqual((view["run"]["state"], view["run"]["posted"]), ("completed", 4), view["run"])
        self.assertEqual(sorted(tally.order), ["Payment", "Purchase", "Receipt", "Sales"])

    async def test_a_busy_company_is_waited_for_and_never_stops_the_month(self):
        """Another task holds the company at the last moment, first briefly and then for longer than one write waits."""
        import asyncio
        from app.models.audit_log import AuditLog
        for wait, hold in ((8.0, .5), (.3, 1.2)):
            with self.subTest(hold=hold):
                if hold > 1:
                    await self.asyncTearDown(); await self.asyncSetUp()
                tally, view = await self.ready()
                original, state = tally.dispatch, dict(armed=False, times=0)
                async def holder(ready):
                    async with self.sessions() as other:
                        await other.execute(select(Client).where(Client.id == "c").with_for_update())
                        ready.set()
                        await asyncio.sleep(hold)
                async def dispatch(client, xml, connector, key):
                    result = await original(client, xml, connector, key)
                    root = ET.fromstring(xml)
                    # The identity check inside the PC lock is the last read before a write takes its locks.
                    if root.findtext(".//SUBTYPE") == "Company" and "BooksFrom" not in xml and state["times"] < 3:
                        state["times"] += 1
                        ready = asyncio.Event()
                        state["task"] = asyncio.create_task(holder(ready))
                        await ready.wait()
                    return result
                tally.dispatch = dispatch
                await self.approve(view)
                with patch("app.services.posting_controls.BUSY_WAIT", wait):
                    self.assertTrue(await self.work(tally, 300))
                await state["task"]
                view = await self.api("month_view", "2026-05")
                self.assertEqual((view["run"]["state"], view["run"]["posted"]), ("completed", 4), view["run"])
                self.assertEqual(sorted(tally.order), ["Payment", "Purchase", "Receipt", "Sales"])
                self.assertEqual(state["times"], 3)
                async with self.sessions() as db:
                    actions = (await db.scalars(select(AuditLog.action))).all()
                self.assertNotIn("tally_post_ambiguous", actions)
                self.assertEqual("tally_write_deferred" in actions, hold > 1)

    async def test_the_month_does_not_recheck_everything_after_every_entry(self):
        tally, view = await self.ready()
        async with self.sessions() as db:
            before = len((await db.scalars(select(AccountingJob.id).where(AccountingJob.action == "prepare"))).all())
        await self.approve(view)
        self.assertTrue(await self.work(tally, 200))
        async with self.sessions() as db:
            jobs = (await db.scalars(select(AccountingJob).where(AccountingJob.action == "prepare")
                                     .order_by(AccountingJob.created_at))).all()[before:]
            last = max(j.updated_at for j in (await db.scalars(select(AccountingJob).where(AccountingJob.action == "post"))).all())
        self.assertEqual((await self.api("month_view", "2026-05"))["run"]["state"], "completed")
        self.assertLessEqual(len([j for j in jobs if j.created_at < last]), 2)

    async def test_proof_that_an_older_write_never_left_comes_from_its_own_first_failure(self):
        from types import SimpleNamespace
        from app.services.audit_service import log
        from app.services.linked_tally import PostingStore
        async with self.sessions() as db:
            async def fail(entity, step, at, error, tenant="t"):
                await log(db, "voucher", entity, "linked_recovery_required", client_id="c", tenant_id=tenant,
                          details=dict(step_id=step, step=dict(sent_at=at, last_error=error)))
                await db.flush()
            lock = "<class 'asyncpg.exceptions.LockNotAvailableError'>: could not obtain lock on row"
            await fail("a", "n1", "T1", lock); await fail("a", "n1", "T1", "A prior linked write remains uncertain.")
            await fail("b", "n1", "T1", "lost"); await fail("b", "n1", "T1", lock)
            await fail("d", "n1", "T1", lock, tenant="other")
            await db.commit()
        for entity, step, at, wanted in (("a", "n1", "T1", True), ("a", "n1", "T2", False), ("a", "n2", "T1", False),
                                         ("b", "n1", "T1", False), ("d", "n1", "T1", False), ("e", "n1", "T1", False)):
            store = PostingStore(SimpleNamespace(id=entity, tenant_id="t", client_id="c"), "x", "y")
            self.assertEqual(await store.never_sent(step, at), wanted, (entity, step, at))

    async def test_an_entry_that_did_reach_tally_is_adopted_not_repeated(self):
        """The answer was lost after Tally saved the entry. Resuming must find it, not send it again."""
        tally, view = await self.ready()
        original, lost = tally.dispatch, []
        async def dispatch(client, xml, connector, key):
            result = await original(client, xml, connector, key)
            if not lost and ET.fromstring(xml).find(".//VOUCHER") is not None:
                lost.append(1)
                raise ConnectionError("The answer was lost.")
            return result
        tally.dispatch = dispatch
        await self.approve(view)
        self.assertTrue(await self.work(tally, 200))
        if (await self.api("month_view", "2026-05"))["run"]["state"] != "completed":
            await self.api("resume_month", "2026-05")
            self.assertTrue(await self.work(tally, 200))
        self.assertEqual((await self.api("month_view", "2026-05"))["run"]["state"], "completed")
        self.assertEqual(tally.order.count("Purchase"), 1)

    async def test_tally_offline_waits_without_losing_the_approval(self):
        tally, view = await self.ready()
        await self.approve(view)
        tally.offline = True
        self.assertFalse(await self.work(tally, 15))
        self.assertEqual(tally.vouchers, [])
        view = await self.api("month_view", "2026-05")
        self.assertEqual(view["run"]["state"], "running")
        tally.offline = False
        self.assertTrue(await self.work(tally, 200))
        self.assertEqual((await self.api("month_view", "2026-05"))["run"]["state"], "completed")
        self.assertEqual(len(tally.vouchers), 4)

    async def test_an_entry_changed_after_approval_needs_a_new_one(self):
        tally, view = await self.ready()
        await self.approve(view)
        async with self.sessions() as db:
            v = await db.get(Voucher, "v-sale")
            v.ledger_entries = [dict(r, ledger_name="Rent Expense" if r["ledger_name"] == "Service Revenue" else r["ledger_name"])
                                for r in v.ledger_entries]
            await db.commit()
        await self.work(tally, 200)
        view = await self.api("month_view", "2026-05")
        self.assertIn(("sale", "changed"), [(i["document_id"], i["state"]) for i in view["run"]["items"]])
        self.assertNotIn("Sales", tally.order)
        self.assertEqual([(i["document_id"], i["changed"]) for i in view["clean"]], [("sale", True)])

    async def test_a_withdrawn_entry_is_never_posted_by_the_month(self):
        from app.api.v1.accounting_review import withdraw_approval
        from app.models.user import User
        tally, view = await self.ready()
        await self.approve(view)
        tally.offline = True
        await self.work(tally, 6)
        async with self.sessions() as db:
            self.assertEqual((await db.get(Voucher, "v-rent")).status, "approved")
            await withdraw_approval("c", "v-rent", db, await db.get(User, "u"))
        tally.offline = False
        await self.prepare(tally)
        await self.work(tally, 200)
        self.assertNotIn("Purchase", tally.order)

    async def test_a_credit_note_posts_after_its_original_under_the_same_approval(self):
        await self.seed()
        text = f"""{OWN}
Workshop 12, Al Quoz, Dubai, UAE
TRN {OWN_TRN}
TAX CREDIT NOTE
Reference CN-1 | Date 24 May 2026
Original invoice: SI-1
Customer / recipient
{CUSTOMER}
Office 4, Al Barsha, Dubai, UAE | TRN {CUSTOMER_TRN}
Total AED 21.00
"""
        async with self.sessions() as db:
            self.add(db, "credit", "Credit Note", date(2026, 5, 24), CUSTOMER, "CN-1", 21, 1,
                     [(CUSTOMER, 21, False), ("Sales Return", 20, True), ("Output VAT 5%", 1, True)],
                     dict(currency="AED", source_text_method="pdf_text", vat_rate=5, document_type="credit_note", vendor_name=OWN,
                          vendor_trn=OWN_TRN, buyer_name=CUSTOMER, buyer_trn=CUSTOMER_TRN, subtotal=20, source_text=text,
                          reference_invoice_number="SI-1",
                          line_items=[dict(description="Service labour allowance", quantity=1, unit="Job", unit_price=20, amount=20, vat_rate=5)]),
                     "our_credit_note")
            await db.flush()
            (await db.get(Voucher, "v-credit")).reference_invoice = "SI-1"
            await db.commit()
        tally = Tally()
        view = await self.prepare(tally)
        self.assertEqual([i["document_id"] for i in view["clean"]][-1], "credit", view["exceptions"])
        await self.approve(view)
        self.assertTrue(await self.work(tally, 200))
        view = await self.api("month_view", "2026-05")
        self.assertEqual((view["run"]["state"], view["run"]["posted"]), ("completed", 5), view["run"])
        self.assertEqual(tally.order[-1], "Credit Note")

    async def test_entries_already_approved_and_stopped_join_the_same_approval(self):
        """Approved one by one, stopped by an old fault. One month approval finishes them with the rest."""
        tally, view = await self.ready()
        async with self.sessions() as db:
            review = await db.get(AccountingReview, "rent")
            fingerprint = review.fingerprint
        from app.api.v1 import accounting_review as review_api
        from app.models.user import User
        async with self.sessions() as db:
            await review_api.approve_batch("c", review_api.BatchApproval(reviewed=True, items=[
                dict(document_id="rent", fingerprint=fingerprint)]), db, await db.get(User, "u"))
            await db.execute(update(AccountingJob).where(AccountingJob.action == "post").values(
                state="needs_attention", result={"message": "Source changed. Review the approval again."}))
            await db.commit()
        view = await self.api("month_view", "2026-05")
        self.assertEqual([i["document_id"] for i in view["stopped"]], ["rent"])
        self.assertEqual([i["document_id"] for i in view["clean"]], ["sale", "receipt", "pay"])
        self.assertEqual(view["resumable"], 1)
        await self.approve(view)
        self.assertTrue(await self.work(tally, 200))
        view = await self.api("month_view", "2026-05")
        self.assertEqual((view["run"]["state"], view["run"]["posted"]), ("completed", 4), view["run"])
        self.assertEqual(tally.order.count("Purchase"), 1)

    async def test_two_administrators_approving_together_create_one_run(self):
        import asyncio
        tally, view = await self.ready()
        results = await asyncio.gather(*(self.approve(view) for _ in range(4)), return_exceptions=True)
        self.assertEqual(sum(isinstance(r, dict) for r in results), 1, results)
        self.assertTrue(all(isinstance(r, dict) or r.status_code == 409 for r in results), results)
        self.assertTrue(await self.work(tally, 200))
        self.assertEqual(len(tally.vouchers), 4)

    async def test_an_overpaid_invoice_is_an_exception(self):
        await self.seed()
        async with self.sessions() as db:
            v = await db.get(Voucher, "v-receipt")
            v.amount = 500
            v.ledger_entries = [dict(r, amount=500.0) for r in v.ledger_entries]
            d = await db.get(Document, "receipt")
            d.extracted_data = {**d.extracted_data, "total_amount": 500}
            await db.commit()
        view = await self.prepare(Tally())
        self.assertNotIn("receipt", [i["document_id"] for i in view["clean"]])
        self.assertIn("more than the invoice", next(i["message"] for i in view["exceptions"] if i["document_id"] == "receipt"))

    def purchase(self, db, pk, ref, text, account, quantity=1, price=100, unit="Pcs", stock=()):
        net, vat = quantity * price, quantity * price * .05
        self.add(db, pk, "Purchase", date(2026, 5, 5), SUPPLIER, ref, net + vat, vat,
                 [(account, net, True), ("Input VAT 5%", vat, True), (SUPPLIER, net + vat, False)],
                 dict(currency="AED", source_text_method="pdf_text", vat_rate=5, document_type="purchase_invoice", vendor_name=SUPPLIER,
                      vendor_trn=SUPPLIER_TRN, buyer_name=OWN, buyer_trn=OWN_TRN, subtotal=net,
                      source_text=e2e.SOURCE.replace("WB-1", ref),
                      line_items=[dict(description=text, quantity=quantity, unit=unit, unit_price=price, amount=net, vat_rate=5)]),
                 "supplier_invoice")

    def credit(self, db, pk, ref, original, text, amount, supplier):
        seller, buyer = (SUPPLIER, OWN) if supplier else (OWN, CUSTOMER)
        trns = {SUPPLIER: SUPPLIER_TRN, OWN: OWN_TRN, CUSTOMER: CUSTOMER_TRN}
        source = f"""{'SUPPLIER ' if supplier else ''}TAX CREDIT NOTE
Reference {ref} | Date 25 May 2026
{seller}
Office 4, Al Barsha, Dubai, UAE
TRN {trns[seller]}
Customer / recipient
{buyer}
Workshop 12, Al Quoz, Dubai, UAE | TRN {trns[buyer]}
Original invoice reference {original}
Total AED {amount * 1.05:.2f}
"""
        db.add(Document(id=pk, tenant_id="t", client_id="c", file_name=pk + ".pdf", status="extracted", confidence_score=.95,
                        content_hash=pk, document_type="credit_note", extracted_data=dict(
            document_type="credit_note", document_number=ref, invoice_number=ref, document_date="2026-05-25", currency="AED",
            invoice_subtype="item_invoice", vendor_name=seller, vendor_trn=trns[seller], buyer_name=buyer, buyer_trn=trns[buyer],
            subtotal=amount, vat_amount=round(amount * .05, 2), vat_rate=5, total_amount=round(amount * 1.05, 2),
            source_text=source, source_text_method="pdf_text",
            line_items=[dict(description=text, quantity=1, unit="Pcs", unit_price=amount, amount=amount, vat_rate=5)])))

    async def test_the_guide_finds_gaps_asks_what_it_cannot_see_and_remembers_answers(self):
        from app.api.v1.month_close import HandOver, MonthAnswer, MonthQuestion
        from app.models.month_note import MonthNote
        await self.seed()
        extra = lambda pk, kind, side, number, **data: Document(id=pk, tenant_id="t", client_id="c", file_name=pk + ".pdf",
            status="extracted", declared_side=side, content_hash=pk, extracted_data=dict(document_type=kind, document_number=number, **data))
        async with self.sessions() as db:
            db.add_all([extra("pv4", "payment_voucher", "our_payment_voucher", "PV-4", document_date="2026-05-21", settles_invoice_number="OLD-7"),
                        # A number used in another month is not missing.
                        extra("pv3", "payment_voucher", "our_payment_voucher", "PV-3", document_date="2026-04-28"),
                        # A supplier's own numbering is never questioned.
                        extra("s1", "purchase_invoice", "supplier_invoice", "SUP-1", document_date="2026-05-02"),
                        extra("s9", "purchase_invoice", "supplier_invoice", "SUP-9", document_date="2026-05-03")])
            for pk, number in (("pay", "PV-1"), ("receipt", "RV-1")):
                doc = await db.get(Document, pk)
                doc.extracted_data = {**doc.extracted_data, "document_number": number, "document_date": "2026-05-20"}
            await db.commit()
        guide = await self.api("month_documents", "2026-05")
        items = {i["title"]: i for i in guide["items"]}
        self.assertEqual(list(items), ["1 file could not be read", "Payments: PV-2 is missing", "Invoice OLD-7 is not here",
            "The bank statement is not here yet", "Were there any month-end journals?", "Was anything paid or received in cash?",
            "Did every supplier send their bill?"])
        self.assertEqual(guide["open"], 7)
        self.assertEqual(items["Invoice OLD-7 is not here"]["documents"], [dict(id="pv4", file="pv4.pdf", what="a payment")])
        self.assertEqual(items["The bank statement is not here yet"]["options"], [])
        gap = items["Payments: PV-2 is missing"]["key"]
        for body in (MonthAnswer(key=gap, value="none"), MonthAnswer(key="gap:other", value="unused")):
            with self.assertRaises(HTTPException) as caught:
                await self.api("answer_check", "2026-05", body, user="s")
            self.assertEqual(caught.exception.status_code, 409)
        await self.api("answer_check", "2026-05", MonthAnswer(key=gap, value="unused"), user="s")
        guide = await self.api("month_documents", "2026-05")
        saved = next(i for i in guide["items"] if i["key"] == gap)["answer"]
        self.assertEqual((saved["value"], saved["by"], guide["open"]), ("unused", "staff@example.test", 6))
        await self.api("answer_check", "2026-05", MonthAnswer(key=gap), user="s")
        self.assertEqual((await self.api("month_documents", "2026-05"))["open"], 7)

        await self.api("ask_ca", "2026-05", "broken", MonthQuestion(text=" Which file is right? "), user="s")
        view = await self.api("month_view", "2026-05")
        broken = next(i for i in view["exceptions"] if i["document_id"] == "broken")
        self.assertEqual((broken["asked"]["text"], broken["asked"]["by"], broken["asked"]["reply"]), ("Which file is right?", "staff@example.test", None))
        self.assertEqual(broken["ask"]["title"], "Can you upload a clearer copy?")
        with self.assertRaises(HTTPException) as caught:
            await self.api("reply_to_question", "2026-05", "broken", MonthQuestion(text="Mine"), user="s")
        self.assertEqual(caught.exception.status_code, 403)
        await self.api("reply_to_question", "2026-05", "broken", MonthQuestion(text="Scan it again"))
        with self.assertRaises(HTTPException):
            await self.api("ask_ca", "2026-05", "elsewhere", MonthQuestion(text="Hello"), user="s")
        await self.api("hand_over", "2026-05", HandOver(done=True), user="s")
        view = await self.api("month_view", "2026-05")
        broken = next(i for i in view["exceptions"] if i["document_id"] == "broken")
        # A reply is advice. The document is still held, and nothing became ready to post.
        self.assertEqual((broken["asked"]["reply"], view["ready"]["by"], view["clean"]), ("Scan it again", "staff@example.test", []))
        await self.api("hand_over", "2026-05", HandOver(done=False), user="s")
        async with self.sessions() as db:
            self.assertEqual([n.kind for n in (await db.execute(select(MonthNote))).scalars()], ["question"])

    async def test_a_payment_links_by_the_bill_number_whatever_the_wording(self):
        from app.services.accounting_pipeline import check_settlement_link
        from app.services.document_links import known_settlement
        await self.seed()
        async with self.sessions() as db:
            client, pay, doc = await db.get(Client, "c"), await db.get(Voucher, "v-pay"), await db.get(Document, "pay")
            db.add_all([Document(id="late", tenant_id="t", client_id="c", file_name="late.pdf", status="extracted", content_hash="late",
                                 declared_side="supplier_invoice", extracted_data=dict(document_type="purchase_invoice", document_number="WB-77",
                                 vendor_name=SUPPLIER, buyer_name=OWN, total_amount=900)),
                        Document(id="else", tenant_id="t", client_id="c", file_name="else.pdf", status="extracted", content_hash="else",
                                 declared_side="supplier_invoice", extracted_data=dict(document_type="purchase_invoice", document_number="QQ-88",
                                 vendor_name="Another Supplier LLC", buyer_name=OWN, total_amount=900))])
            await db.flush()
            async def ask(text, amount=3150):
                pay.amount = amount
                doc.extracted_data = dict(document_type="payment_voucher", document_number="PV-1", source_text=text, vendor_name=SUPPLIER)
                return await known_settlement(db, doc, pay, client)
            for text in ("Remittance slip PV-1\nBeing full and final for yours WB-1 of 4 May", "Bills cleared\nWB-1\n3,150.00",
                         "Papers knocked off today: WB-1.", "WB-1", "Zahlung zu Rechnung WB-1", "Paid. Your ref (WB-1)"):
                self.assertEqual(await ask(text), "WB-1", text)
            self.assertEqual(await ask("Knocked off WB-77", 900), "WB-77")          # uploaded, not prepared yet
            self.assertEqual(await ask("Part money towards WB-1", 100), "WB-1")
            for text, amount in (("Knocked off WB-1", 3150.02), ("Knocked off WB-1 and WB-77", 3150), ("Knocked off QQ-88", 900),
                                 ("Knocked off WB-10", 3150), ("Knocked off AWB-1", 3150), ("Our own slip PV-1", 3150), ("", 3150)):
                self.assertIsNone(await ask(text, amount), text)
            # A page that speaks of a bill nobody has uploaded is never offered as a payment on account.
            pay.ledger_entries = [{k: v for k, v in e.items() if k != "bill_ref"} for e in pay.ledger_entries]
            await ask("Bills cleared: ZK-2026/19\nBank account AB-0099\nCheque CHQ-2604-001")
            with self.assertRaises(HTTPException) as caught:
                await check_settlement_link(db, doc, pay, client)
            self.assertIn("names ZK-2026/19 but", caught.exception.detail)
            await ask("Advance for July work. Account AB-0099. Cheque CHQ-2604-001. No invoice yet.")
            await check_settlement_link(db, doc, pay, client)

    def test_an_item_code_may_be_missing_but_never_different(self):
        from app.services.document_links import same_item
        for a, b, same in (("JC-07 Stainless steel whisk", "Stainless steel whisk", True), ("Stainless steel whisk", "Stainless Steel Whisk (JC-07)", True),
                           ("JC-07 Stainless steel whisk", "JC-08 Stainless steel whisk", False), ("Steel whisk", "Stainless steel whisk", False),
                           ("Bottle 500 ml", "Bottle 250 ml", False), ("Bottle 500ml", "Bottle", False), ("JC-07", "JC-08", False), ("", "", True)):
            self.assertEqual(same_item(dict(description=a), b), same, (a, b))
        self.assertFalse(same_item(dict(description="Whisk", sku="JC-08"), "JC-07 Whisk"))

    async def test_an_uploaded_return_note_answers_for_the_credit_note(self):
        from app.services.linked_tally import TallyGateway
        await self.seed()
        trns = f"TRN: {SUPPLIER_TRN}\nTRN: {OWN_TRN}\n"
        async with self.sessions() as db:
            self.purchase(db, "belts", "CF-1", "Drive belt DB-8", "Purchase Account", quantity=10, price=65)
            await db.flush()
            original = await db.get(Voucher, "v-belts")
            original.invoice_subtype = "item_invoice"
            original.stock_items = [dict(name="Drive belt DB-8", quantity="10", per="Pcs", unit_price="65", amount="650",
                                         ledger_name="Purchase Account", godown="Main Location", batch="")]
            self.credit(db, "back", "CF-CN-1", "CF-1", "Drive belt DB-8", 65, supplier=True)
            await db.flush()
            back = await db.get(Document, "back")
            back.extracted_data = {**back.extracted_data, "source_text": back.extracted_data["source_text"] + "\nSupply 25 May 2026 / GR-55 / Dubai"}
            day = back.extracted_data["document_date"]
            # Unfamiliar words throughout. Only the numbers, companies, date and goods can prove it.
            db.add(Document(id="slip", tenant_id="t", client_id="c", file_name="slip.pdf", status="extracted", content_hash="slip",
                document_type="supporting_file", extracted_data=dict(document_type="supporting_file", document_number="GR-55", document_date=day,
                    source_text_method="pdf_text", source_text=f"Outward gate slip\nGR-55\n{trns}Faulty pieces returned with driver. Bought under CF-1.",
                    line_items=[dict(description="DB-8 Drive belt", quantity=1, unit="Pcs")])))
            await db.commit()
        catalog = dict(company=OWN, company_guid="g", synced_at=datetime.utcnow().isoformat() + "+00:00", tracking_enabled=True,
                       stock_items=[dict(name="Drive belt DB-8", unit="Pcs", parent="Belts", batchwise=False)], units=["Pcs"],
                       unit_precision={"Pcs": 0}, godowns=["Main Location"], batches={"Drive belt DB-8": []}, stock_groups=["Belts"],
                       ledger_names=list(LEDGERS), ledger_groups={k.casefold(): v for k, v in LEDGERS.items()})
        async def masters(*args, **kwargs): return copy.deepcopy(catalog)
        async def refresh(*args, **kwargs): return copy.deepcopy(catalog)
        async def none(*args, **kwargs): return []
        async def change(**values):
            async with self.sessions() as db:
                slip = await db.get(Document, "slip")
                slip.extracted_data = {**slip.extracted_data, **values}
                await db.commit()
        async def question():
            view = await self.api("month_view", "2026-05")
            return next((i["decision"]["message"] for i in view["exceptions"] if i["document_id"] == "back" and i.get("decision")), None)
        with patch.object(TallyGateway, "inventory_masters", masters), patch.object(TallyGateway, "availability_issues", none), \
                patch("app.services.company_setup.refresh_company", refresh), \
                patch.object(TallyGateway, "stock", lambda self, items: self._held(items), create=True), \
                patch.object(TallyGateway, "_held", held, create=True):
            tally = Tally()
            view = await self.prepare(tally)
            self.assertIn("back", [i["document_id"] for i in view["clean"]], view["exceptions"])
            good = [dict(description="Drive belt DB-8", quantity=1, unit="Pcs")]
            for wrong, reason in ((dict(line_items=[dict(good[0], quantity=2)]), "different quantity"),
                                  (dict(line_items=good+[dict(description="Oil", quantity=1)]), "different items"),
                                  (dict(document_date="2026-05-01"), "dates"),
                                  (dict(source_text="Outward gate slip\nGR-55\nreturned CF-1 TRN: 100000099999999"), "found no return note")):
                async with self.sessions() as db:
                    before = {k: (await db.get(Document, "slip")).extracted_data.get(k) for k in wrong}
                await change(**wrong)
                self.assertIn(reason, await question())
                await change(**before)
            self.assertIsNone(await question())
            await self.approve(await self.api("month_view", "2026-05"))
            self.assertTrue(await self.work(tally, 300))
            view = await self.api("month_view", "2026-05")
            self.assertEqual((view["run"]["state"], view["run"]["posted"]), ("completed", 6), (view["run"], view["exceptions"]))
        note = tally.vouchers[-1]
        self.assertEqual(note.findtext("VOUCHERTYPENAME"), "Debit Note")
        batch = note.find(".//BATCHALLOCATIONS.LIST")
        self.assertEqual((batch.findtext("GODOWNNAME"), batch.findtext("BATCHNAME")), ("Main Location", "Primary Batch"))

    async def test_the_owners_money_leaves_a_party_draft_and_posts_to_capital(self):
        from tests.test_first_month_setup import CAPITAL
        from app.models.audit_log import AuditLog
        await self.seed()
        text = CAPITAL.replace("Oasis Test Bank - 407", BANK)
        ledgers = {**LEDGERS, "Owner Capital": "Capital Account"}
        async with self.sessions() as db:
            self.add(db, "capital", "Receipt", date(2026, 5, 1), "Owner - Harbor", "RC-1", 25000, 0,
                     [(BANK, 25000, True), ("Owner - Harbor", 25000, False)],
                     dict(currency="AED", document_type="receipt", buyer_name="Owner - Harbor", vendor_name=OWN, bank_account=BANK,
                          source_text=text, source_text_method="pdf_text"), "our_receipt_voucher")
            old = (await db.execute(select(Voucher).where(Voucher.document_id == "capital"))).scalar_one()
            old.bill_ref = None  # As prepared for a receipt that settles no invoice.
            db.add(AuditLog(entity_type="voucher", entity_id=old.id, client_id="c", tenant_id="t", action="created_from_document"))
            client = await db.get(Client, "c")
            client.tally_setup = {**client.tally_setup, "catalog": {**client.tally_setup["catalog"], "ledger_names": list(ledgers),
                                  "ledger_groups": {k.casefold(): v for k, v in ledgers.items()}}}
            await db.commit()
            old = old.id
        tally = Tally()
        with patch.dict(LEDGERS, {"Owner Capital": "Capital Account"}):
            view = await self.prepare(tally)
            entry = next((i for i in view["clean"] if i["document_id"] == "capital"), None)
            self.assertIsNotNone(entry, view["exceptions"])
            self.assertEqual((entry["party"], [(l["ledger"], l["debit"], l["amount"], l["bill"]) for l in entry["lines"]]),
                             ("Owner Capital", [(BANK, True, "25000.00", ""), ("Owner Capital", False, "25000.00", "")]))
            await self.approve(view)
            self.assertTrue(await self.work(tally, 250))
        async with self.sessions() as db:
            rows = (await db.execute(select(Voucher).where(Voucher.document_id == "capital"))).scalars().all()
            self.assertEqual({v.id == old: v.status for v in rows}, {True: "rejected", False: "synced_to_tally"})
            self.assertTrue(next(v for v in rows if v.id != old).tally_verified_at)

    async def test_company_setup_is_named_once_for_the_documents_it_holds(self):
        from app.models.accounting_work import AccountingReview
        await self.seed()
        view = await self.prepare(Tally())
        self.assertIsNone(next(i for i in view["exceptions"] if i["document_id"] == "broken")["setup"])
        missing = lambda name: dict(code="ledger_missing", category="tally_setup", subject=name, fields=["ledger_name"],
                                    message=f"Ledger '{name}' is missing. Review its company master setup")
        vat = dict(code="accounting_decision", category="accounting_decision",
                   message="Verify company tax registration before preparing this document.")
        cases = {
            "rent": ([vat], dict(kind="policy", topic="tax_registration", needs=[])),
            "sale": ([dict(category="tally_setup", message="Match or create Drive belt in company Tally Setup; "
                           "Match or create Oil filter in company Tally Setup")],
                     dict(kind="masters", topic=None, needs=[dict(type="item", name="Drive belt"), dict(type="item", name="Oil filter")])),
            "pay": ([missing(BANK), missing(SUPPLIER), missing(BANK)],
                    dict(kind="masters", topic=None, needs=[dict(type="account", name=BANK), dict(type="account", name=SUPPLIER)])),
            # A second, different problem must never be folded into company setup.
            "receipt": ([missing(BANK), dict(code="party_group_conflict", category="tally_setup", message="Wrong group")], None),
        }
        async with self.sessions() as db:
            for pk, (issues, _) in cases.items():
                review = await db.get(AccountingReview, pk)
                review.state, review.issues = "needs_attention", issues
            await db.commit()
        view = await self.api("month_view", "2026-05")
        found = {i["document_id"]: i["setup"] for i in view["exceptions"]}
        self.assertEqual({pk: found[pk] for pk in cases}, {pk: want for pk, (_, want) in cases.items()})
        self.assertEqual(view["clean"], [])

    async def test_equipment_asks_for_a_decision_before_the_month_is_approved(self):
        from app.api.v1.month_close import AssetDecision
        await self.seed()
        async with self.sessions() as db:
            self.purchase(db, "tools", "SW-1", "Diagnostic scan tool - workshop asset", "Equipment", price=2000)
            await db.commit()
        tally = Tally()
        view = await self.prepare(tally)
        found = {i["document_id"]: i for i in view["exceptions"]}
        self.assertIn("tools", found, view["clean"])
        self.assertNotIn("tools", [i["document_id"] for i in view["clean"]])
        question = found["tools"]["decision"]
        self.assertEqual((question["kind"], question["suggested"], question["capitalize"]), ("asset", "Equipment", ["Equipment"]))
        self.assertEqual(question["expense"], ["Rent Expense", "Repairs"])
        from app.core import tally_routing
        from app.core.tally_tunnel import tunnel_manager
        body = AssetDecision(seen=question["seen"], treatment="capitalize", ledger="Equipment", reason="Long-term workshop use")
        with patch.object(tally_routing, "_dispatch", tally.dispatch), patch.object(tunnel_manager, "is_connected", return_value=True):
            with self.assertRaises(HTTPException):
                await self.api("decide_asset", "tools", body.model_copy(update={"ledger": "Repairs"}))
            await self.api("decide_asset", "tools", body)
        self.assertTrue(await self.work(tally))
        view = await self.api("month_view", "2026-05")
        self.assertIn("tools", [i["document_id"] for i in view["clean"]], view["exceptions"])
        await self.approve(view)
        self.assertTrue(await self.work(tally, 250))
        view = await self.api("month_view", "2026-05")
        self.assertEqual((view["run"]["state"], view["run"]["posted"]), ("completed", 5), view["run"])

    async def test_a_price_only_credit_note_posts_without_stock(self):
        from app.api.v1.month_close import ReturnDecision
        await self.seed()
        async with self.sessions() as db:
            self.credit(db, "allowance", "CN-9", "SI-1", "Oil filter OF-220", 35, supplier=False)
            await db.commit()
        tally = Tally()
        view = await self.prepare(tally)
        question = next(i for i in view["exceptions"] if i["document_id"] == "allowance")["decision"]
        self.assertEqual((question["kind"], question["supplier"], question["original"]), ("return", False, "SI-1"))
        with self.assertRaises(HTTPException) as stale:
            await self.api("decide_return", "allowance", ReturnDecision(seen="2020-01-01", moved=False))
        self.assertEqual(stale.exception.status_code, 409)
        with self.assertRaises(HTTPException) as unknown:
            await self.api("decide_return", "allowance", ReturnDecision(seen=question["seen"], moved=True))
        self.assertIn("does not show where", unknown.exception.detail)
        await self.api("decide_return", "allowance", ReturnDecision(seen=question["seen"], moved=False))
        self.assertTrue(await self.work(tally))
        view = await self.api("month_view", "2026-05")
        self.assertIn("allowance", [i["document_id"] for i in view["clean"]], view["exceptions"])
        await self.approve(view)
        self.assertTrue(await self.work(tally, 250))
        view = await self.api("month_view", "2026-05")
        self.assertEqual((view["run"]["state"], view["run"]["posted"]), ("completed", 5), view["run"])
        self.assertEqual(tally.order[-1], "Credit Note")
        self.assertEqual(tally.vouchers[-1].findall(".//ALLINVENTORYENTRIES.LIST"), [])

    async def test_a_confirmed_supplier_return_uses_the_original_warehouse_and_continues_the_month(self):
        """Approved with the month, stopped for the missing note, answered, then posted without a second approval."""
        from app.api.v1.month_close import ReturnDecision
        from app.services.linked_tally import TallyGateway
        await self.seed()
        async with self.sessions() as db:
            self.purchase(db, "belts", "CF-1", "Drive belt DB-8", "Purchase Account", quantity=10, price=65)
            await db.flush()
            original = await db.get(Voucher, "v-belts")
            original.invoice_subtype = "item_invoice"
            original.stock_items = [dict(name="Drive belt DB-8", quantity="10", per="Pcs", unit_price="65", amount="650",
                                         ledger_name="Purchase Account", godown="Main Location", batch="")]
            self.credit(db, "back", "CF-CN-1", "CF-1", "Drive belt DB-8", 65, supplier=True)
            await db.commit()
        catalog = dict(company=OWN, company_guid="g", synced_at=datetime.utcnow().isoformat() + "+00:00", tracking_enabled=True,
                       stock_items=[dict(name="Drive belt DB-8", unit="Pcs", parent="Belts", batchwise=False)], units=["Pcs"],
                       unit_precision={"Pcs": 0}, godowns=["Main Location"], batches={"Drive belt DB-8": []}, stock_groups=["Belts"],
                       ledger_names=list(LEDGERS), ledger_groups={k.casefold(): v for k, v in LEDGERS.items()})
        async def masters(*args, **kwargs): return copy.deepcopy(catalog)
        async def refresh(*args, **kwargs): return copy.deepcopy(catalog)
        async def none(*args, **kwargs): return []
        with patch.object(TallyGateway, "inventory_masters", masters), patch.object(TallyGateway, "availability_issues", none), \
                patch("app.services.company_setup.refresh_company", refresh), \
                patch.object(TallyGateway, "stock", lambda self, items: self._held(items), create=True), \
                patch.object(TallyGateway, "_held", held, create=True):
            tally = Tally()
            view = await self.prepare(tally)
            question = next(i for i in view["exceptions"] if i["document_id"] == "back")["decision"]
            self.assertEqual(question["lines"][0]["places"], [dict(godown="Main Location", batch="Primary Batch")])
            # As in the earlier release: the credit note was already approved with the month.
            from app.services import month_close
            async def silent(*args): return None
            with patch.object(month_close, "return_question", silent):
                await self.approve(await self.api("month_view", "2026-05"))
            self.assertTrue(await self.work(tally, 300))
            view = await self.api("month_view", "2026-05")
            self.assertEqual({i["document_id"]: i["state"] for i in view["run"]["items"]}, {"back": "waiting"}, view["run"])
            question = next(i for i in view["exceptions"] if i["document_id"] == "back")["decision"]
            result = await self.api("decide_return", "back", ReturnDecision(seen=question["seen"], moved=True))
            self.assertIn("already approved", result["message"])
            self.assertTrue(await self.work(tally, 300))
            view = await self.api("month_view", "2026-05")
            self.assertEqual((view["run"]["state"], view["run"]["posted"]), ("completed", 6), (view["run"], view["exceptions"]))
        note = tally.vouchers[-1]
        self.assertEqual(note.findtext("VOUCHERTYPENAME"), "Debit Note")
        batch = note.find(".//BATCHALLOCATIONS.LIST")
        self.assertEqual((batch.findtext("GODOWNNAME"), batch.findtext("BATCHNAME")), ("Main Location", "Primary Batch"))

    async def test_a_sale_with_dispatch_text_is_verified_and_an_earlier_stop_is_resolved(self):
        """The narration sent to Tally carries the dispatch line, so the read-back must expect it."""
        await self.seed()
        async with self.sessions() as db:
            (await db.get(Voucher, "v-sale")).dispatch_details = "Vehicle fleet batch JC-6.  Engine service completed."
            await db.commit()
        tally = Tally()
        view = await self.prepare(tally)
        await self.approve(view)
        # The earlier release compared the bare narration, although Tally held the right entry.
        with patch("app.api.v1.tally._apply_dispatch", side_effect=self.bare_after_posting()):
            self.assertTrue(await self.work(tally, 250))
        view = await self.api("month_view", "2026-05")
        states = {i["document_id"]: i for i in view["run"]["items"]}
        self.assertEqual({k: i["state"] for k, i in states.items()}, {"sale": "failed", "receipt": "waiting"}, view["run"])
        self.assertIn("details differ from the approved entry: narration", states["sale"]["message"])
        self.assertEqual(tally.order.count("Sales"), 1)
        await self.api("resume_month", "2026-05")
        self.assertTrue(await self.work(tally, 250))
        view = await self.api("month_view", "2026-05")
        self.assertEqual((view["run"]["state"], view["run"]["posted"]), ("completed", 4), view["run"])
        self.assertEqual(tally.order.count("Sales"), 1)
        sale = next(v for v in tally.vouchers if v.findtext("VOUCHERTYPENAME") == "Sales")
        self.assertIn("Dispatch: Vehicle fleet batch", sale.findtext("NARRATION"))

    @staticmethod
    def bare_after_posting():
        import inspect
        from app.api.v1.tally import _apply_dispatch as real
        def apply(narration, dispatch):
            reading = any(f.function == "_verify_tally_voucher" for f in inspect.stack()[:6])
            return (narration, "") if reading else real(narration, dispatch)
        return apply

    async def test_stop_and_access(self):
        tally, view = await self.ready()
        with self.assertRaises(HTTPException) as denied:
            from app.api.v1.month_close import MonthApproval
            await self.api("approve_month", "2026-05", MonthApproval(reviewed=True, version=view["version"]), user="s")
        self.assertEqual(denied.exception.status_code, 403)
        await self.approve(view)
        await self.api("stop_month", "2026-05")
        await self.work(tally, 60)
        self.assertEqual(tally.vouchers, [])
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(PostingRun.state)), "stopped")
        self.assertEqual(len((await self.api("month_view", "2026-05"))["clean"]), 4)


if __name__ == "__main__":
    unittest.main()
