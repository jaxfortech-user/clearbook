"""Approve, post, read back and resume one entry on PostgreSQL. Only Tally itself is simulated."""
import copy
import importlib
import pkgutil
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

from sqlalchemy import select, text

import test_accounting_queue_postgres as base
from app.models.accounting_work import AccountingJob
from app.models.client import Client
from app.models.document import Document
from app.models.voucher import Voucher

OWN = "Harbor Test Garage LLC"
SUPPLIER = "Willow Test Properties LLC"
SOURCE = f"""{SUPPLIER}
Office 4, Al Barsha, Dubai, UAE
TRN 100000057260503
TAX INVOICE
Reference WB-1 | Date 04 May 2026
Customer / recipient
{OWN}
Workshop 12, Al Quoz, Dubai, UAE | TRN 100000057260500
Workshop rent - May 2026 1 Month 3,000.00 3,000.00
Subtotal AED 3,000.00
VAT 5% AED 150.00
Total AED 3,150.00
"""
LEDGERS = {"Rent Expense": "Indirect Expenses", "Input VAT 5%": "Duties & Taxes", SUPPLIER: "Sundry Creditors"}


class Tally:
    """Keeps what was written, so a read-back returns the real sent entry."""
    def __init__(self):
        self.vouchers = []

    async def dispatch(self, client, xml, connector, key):
        root = ET.fromstring(xml)
        if root.findtext(".//TALLYREQUEST", "").startswith("Import"):
            node = copy.deepcopy(root.find(".//VOUCHER"))
            ET.SubElement(node, "MASTERID").text = str(len(self.vouchers) + 1)
            self.vouchers.append(node)
            return (f"<RESPONSE><CREATED>1</CREATED><ALTERED>0</ALTERED>"
                    f"<LASTVCHID>{len(self.vouchers)}</LASTVCHID></RESPONSE>")
        if root.findtext(".//SUBTYPE") == "Company":
            return f'<ENVELOPE><COMPANY NAME="{escape(OWN)}"><GUID>g</GUID><BOOKSFROM>20260501</BOOKSFROM></COMPANY></ENVELOPE>'
        if root.findtext(".//COLLECTION/TYPE") == "Ledger":
            rows = "".join(f'<LEDGER NAME="{escape(n)}"><PARENT>{escape(g)}</PARENT><TAXTYPE>VAT</TAXTYPE>'
                           f'<RATEOFTAXCALCULATION>5</RATEOFTAXCALCULATION></LEDGER>' for n, g in LEDGERS.items())
            return f"<ENVELOPE><COLLECTION>{rows}</COLLECTION></ENVELOPE>"
        rows = "".join(ET.tostring(v, encoding="unicode") for v in self.vouchers)
        return f"<ENVELOPE><COLLECTION>{rows}</COLLECTION></ENVELOPE>"


class StoredTime(unittest.TestCase):
    def test_a_time_zone_column_does_not_look_like_a_change(self):
        from app.services.posting_controls import stored_value
        saved = datetime(2026, 5, 4, 10, 30, 1, 123456)
        dubai = timezone(timedelta(hours=4))
        self.assertEqual(stored_value(saved), str(saved))
        self.assertEqual(stored_value(saved.replace(tzinfo=timezone.utc)), str(saved))
        self.assertEqual(stored_value(saved.replace(tzinfo=timezone.utc).astimezone(dubai)), str(saved))
        self.assertNotEqual(stored_value(saved.replace(tzinfo=dubai)), str(saved))


@unittest.skipUnless(base.TEST_URL, "Requires an explicitly configured isolated PostgreSQL test database")
class PostingEndToEnd(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = base.PostgreSQLQueueTests.asyncTearDown

    async def asyncSetUp(self):
        await base.PostgreSQLQueueTests.asyncSetUp(self)
        from app.core import database
        import app.core
        import app.services
        # Load every module first, so none can keep this test's temporary session.
        for package in (app.core, app.services):
            for found in pkgutil.iter_modules(package.__path__, package.__name__ + "."):
                importlib.import_module(found.name)
        importlib.import_module("app.main")
        for name, module in list(sys.modules.items()):
            if name.startswith("app."):
                for key, value in (("AsyncSessionLocal", self.sessions), ("engine", self.engine)):
                    if getattr(module, key, None) is getattr(database, key) and module is not database:
                        self.enterContext(patch.object(module, key, value))
        self.enterContext(patch.object(database, "engine", self.engine))
        self.enterContext(patch.object(database, "AsyncSessionLocal", self.sessions))

    async def seed(self):
        from app.models.company_policy import CompanyPolicy
        from app.models.party import Party
        from app.models.tally_connector import TallyConnector
        from app.models.tenant import Tenant
        from app.models.user import User
        from app.services.accounting_pipeline import set_review
        data = dict(document_type="purchase_invoice", document_number="WB-1", invoice_number="WB-1",
                    document_date="2026-05-04", vendor_name=SUPPLIER, vendor_trn="100000057260503", buyer_name=OWN,
                    buyer_trn="100000057260500", currency="AED", subtotal=3000, vat_amount=150, total_amount=3150,
                    vendor_address="Office 4, Al Barsha", vendor_city="Dubai", vendor_country="United Arab Emirates",
                    source_text=SOURCE, source_text_method="pdf_text",
                    line_items=[dict(description="Workshop rent - May 2026", quantity=1, unit="Month",
                                     unit_price=3000, amount=3000, vat_rate=5)])
        entries = [dict(ledger_name="Rent Expense", amount=3000.0, is_debit=True),
                   dict(ledger_name="Input VAT 5%", amount=150.0, is_debit=True),
                   dict(ledger_name=SUPPLIER, amount=3150.0, is_debit=False)]
        async with self.sessions() as db:
            client = Client(id="c", tenant_id="t", name=OWN, trn="100000057260500", connector_id="pc",
                            tally_company=OWN, tally_host="localhost", tally_port=9000,
                            tally_setup=dict(company=OWN, company_guid="g", catalog=dict(company=OWN, company_guid="g")))
            db.add_all([client, Tenant(id="t", name="Firm", slug="firm"),
                        User(id="u", tenant_id="t", email="ca@example.test", role="ca_admin", hashed_password="unused"),
                        TallyConnector(id="pc", tenant_id="t", name="PC", api_key="unused"),
                        CompanyPolicy(tenant_id="t", client_id="c", company_guid="g", verified_by="u",
                                      policy=dict(base_currency="AED", tax_registered=True, vat_rate=5)),
                        Party(id="p", tenant_id="t", client_id="c", name=SUPPLIER, name_key=SUPPLIER.casefold(),
                              kind="supplier", address="Office 4, Al Barsha", city="Dubai", country="United Arab Emirates",
                              trn="100000057260503", sync_status="verified", synced_company=OWN)])
            await db.flush()
            doc = Document(id="d", tenant_id="t", client_id="c", file_name="rent.pdf", status="voucher_created",
                           confidence_score=.95, extracted_data=data, document_type="purchase_invoice",
                           declared_side="supplier_invoice", content_hash="a" * 64)
            db.add(doc)
            await db.flush()
            voucher = Voucher(id="v", tenant_id="t", client_id="c", document_id="d", voucher_type="Purchase",
                              status="draft", voucher_date=date(2026, 5, 4), party_name=SUPPLIER, amount=3150,
                              tax_amount=150, bill_ref="WB-1", invoice_subtype="accounting_invoice", created_by="u",
                              narration="Workshop rent", ledger_entries=entries)
            db.add(voucher)
            await db.commit()
            return (await set_review(db, doc, "ready_for_review", [], voucher, client)).fingerprint

    async def approve(self, fingerprint):
        from app.api.v1 import accounting_review as review
        from app.models.user import User
        async with self.sessions() as db:
            return await review.approve_batch("c", review.BatchApproval(
                items=[dict(document_id="d", fingerprint=fingerprint)], reviewed=True), db, await db.get(User, "u"))

    async def post(self, tally):
        from app.core.tally_tunnel import tunnel_manager
        with patch("app.core.tally_routing._dispatch", tally.dispatch), \
                patch.object(tunnel_manager, "is_connected", return_value=True), \
                patch.object(tunnel_manager, "tally_alive", return_value=True):
            await base.jobs.work_once()
        async with self.sessions() as db:
            job = (await db.execute(select(AccountingJob).filter_by(action="post")
                                    .order_by(AccountingJob.created_at.desc()))).scalars().first()
            return job, await db.get(Voucher, "v")

    async def test_older_time_zone_column_posts_once_and_resumes_the_saved_approval(self):
        from app.api.v1 import accounting_review as review
        from app.models.user import User
        async with self.engine.begin() as connection:
            await connection.execute(text(f'ALTER TABLE "{self.schema}".vouchers '
                                          "ALTER approved_at TYPE timestamptz, ALTER approved_entries TYPE jsonb"))
        tally = Tally()
        self.assertEqual((await self.approve(await self.seed()))["results"][0]["status"], "queued")
        # The earlier release compared the column's text and refused every approval.
        with patch("app.services.posting_controls.stored_value", str):
            job, voucher = await self.post(tally)
        self.assertEqual((job.state, voucher.status), ("needs_attention", "approved"))
        self.assertIn("Source, policy, accounting or destination changed", job.result["message"])
        self.assertEqual(tally.vouchers, [])
        async with self.sessions() as db:
            await review.recover_posting("c", "v", db, await db.get(User, "u"))
        job, voucher = await self.post(tally)
        self.assertEqual((job.state, voucher.status), ("done", "synced_to_tally"), job.result)
        self.assertTrue(voucher.tally_verified_at)
        self.assertEqual(len(tally.vouchers), 1)
        self.assertEqual(tally.vouchers[0].findtext("DATE"), "20260504")
        self.assertIn("WB-1", [n.findtext("NAME") for n in tally.vouchers[0].iter("BILLALLOCATIONS.LIST")])

    async def test_a_real_change_after_approval_is_still_refused(self):
        tally = Tally()
        await self.approve(await self.seed())
        async with self.sessions() as db:
            (await db.get(Voucher, "v")).voucher_number = "changed"
            await db.commit()
        job, voucher = await self.post(tally)
        self.assertEqual(job.state, "needs_attention")
        self.assertIn("changed", job.result["message"])
        self.assertEqual(tally.vouchers, [])


if __name__ == "__main__":
    unittest.main()
