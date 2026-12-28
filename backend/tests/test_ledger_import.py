import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS
from unittest.mock import patch, AsyncMock
from xml.etree import ElementTree as ET

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.models.client import Client
from app.models.ledger import Ledger
from app.models.audit_log import AuditLog
from app.models.tally_setup_job import TallySetupJob
from app.models.company_policy import CompanyPolicy
from app.services import ledger_import as service

HEADER = "Ledger name,Group,Opening AED,Bill-wise\n"
CSV = HEADER + "Cash,Cash-in-Hand,0,No\nRent,Indirect Expenses,0,No\nInput VAT 5%,Duties & Taxes,0,No\n"


@asynccontextmanager
async def lock(*args):
    yield


class ChartTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        for model in (Client, Ledger, TallySetupJob, AuditLog, CompanyPolicy):
            model.__table__.create(engine)
        self.session = Session(engine, expire_on_commit=False)
        self.addCleanup(self.session.close)
        self.db = NS(add=self.session.add, execute=AsyncMock(side_effect=self.session.execute),
                     flush=AsyncMock(side_effect=self.session.flush), commit=AsyncMock(side_effect=self.session.commit))
        self.client = NS(id="one", tenant_id="tenant", name="Example", tally_company="Example",
                         tally_setup={"company_guid": "guid"})
        self.user = NS(role="ca_admin", email="admin@example.org")
        self.nodes = [ET.fromstring('<LEDGER NAME="Cash"><PARENT>Cash-in-Hand</PARENT></LEDGER>')]
        self.writes = []
        self.lost = False
        self.company = ET.fromstring('<COMPANY NAME="Example"><GUID>guid</GUID></COMPANY>')
        for mock in (patch.object(service, "company_post_lock", lock),
                     patch.object(service.TallyGateway, "object", AsyncMock(return_value=self.company)),
                     patch.object(service.TallyGateway, "collection", AsyncMock(return_value=self.nodes)),
                     patch.object(service, "route_tally_xml", self.send)):
            mock.start()
            self.addCleanup(mock.stop)

    async def send(self, client, xml):
        root = ET.fromstring(xml)
        self.assertEqual(root.findtext(".//SVCURRENTCOMPANY"), self.client.tally_company)
        node = root.find(".//LEDGER")
        self.assertEqual(node.get("ACTION"), "Create")
        self.assertIsNone(node.find("OPENINGBALANCE"))
        self.nodes.append(node)
        self.writes.append(node.get("NAME"))
        if self.lost:
            self.lost = False
            raise TimeoutError("Lost response")
        return "<RESPONSE><CREATED>1</CREATED></RESPONSE>"

    async def review(self, source=CSV, key=None):
        return await service.review(self.db, self.client, self.user, source, key)

    async def approve(self, source=CSV):
        preview = await self.review(source)
        data = await self.review(source, preview["review_key"])
        return self.session.get(TallySetupJob, data["id"])

    async def step(self, job):
        return await service.advance(self.db, self.client, self.user, job)

    async def test_full_run_and_repeat(self):
        for other in (None, "other"):
            self.session.add(Ledger(client_id=other, tenant_id="tenant", name="Rent",
                                    tally_name="Rent", group="Sundry Debtors"))
        job = await self.approve()
        self.assertFalse(self.writes)
        for _ in range(3):
            await self.step(job)
        self.assertEqual(job.state, "verified")
        self.assertEqual(self.nodes[-1].findtext("TAXTYPE"), "VAT")
        self.assertEqual(self.nodes[-1].findtext("RATEOFTAXCALCULATION"), "5")
        second = await self.approve()
        self.assertEqual((await self.step(second))["state"], "verified")
        self.assertEqual(self.writes, ["Rent", "Input VAT 5%"])
        self.assertEqual(len(self.session.scalars(select(Ledger).where(Ledger.client_id == "one")).all()), 3)
        self.assertIn("ledger_import_verified", self.session.scalars(select(AuditLog.action)).all())

    async def test_recover_lost_write(self):
        job = await self.approve()
        self.lost = True
        self.assertEqual((await self.step(job))["state"], "needs_attention")
        await self.step(job)
        self.assertEqual((await self.step(job))["state"], "verified")
        self.assertEqual(self.writes.count("Rent"), 1)

    async def test_changed_plan_and_wrong_company(self):
        preview = await self.review()
        with self.assertRaises(HTTPException):
            await self.review(CSV.replace("Rent", "Utilities"), preview["review_key"])
        job = await self.approve()
        self.company.find("GUID").text = "another"
        self.assertEqual((await self.step(job))["state"], "needs_attention")
        self.client.name = "Another"
        with self.assertRaises(HTTPException):
            await self.review()
        self.assertFalse(self.writes)

    async def test_refuse_conflicts_and_unverified_tax(self):
        for field in ("<TAXTYPE>Other</TAXTYPE>", "<TAXTYPE>VAT</TAXTYPE><RATEOFTAXCALCULATION>4</RATEOFTAXCALCULATION>"):
            self.nodes[1:] = [ET.fromstring('<LEDGER NAME="Input VAT 5%"><PARENT>Duties &amp; Taxes</PARENT>' + field + '</LEDGER>')]
            self.assertEqual((await self.review())["rows"][-1]["action"], "Conflict")
        self.nodes[1:] = [ET.fromstring('<LEDGER NAME="Rent"><PARENT>Fixed Assets</PARENT></LEDGER>')]
        with self.assertRaises(HTTPException):
            await self.approve()
        self.nodes[0].append(ET.fromstring("<OPENINGBALANCE>500</OPENINGBALANCE>"))
        self.assertEqual((await self.review())["rows"][0]["action"], "Conflict")
        self.assertFalse(self.writes)

    async def test_role_and_reserved_rows(self):
        self.user.role = "staff"
        with self.assertRaises(HTTPException):
            await self.review()
        self.user.role = "ca_admin"
        with self.assertRaises(HTTPException):
            await self.approve(CSV + "Buyer,Sundry Debtors,0,Yes\n")
        for extra in ("rent,Indirect Expenses,0,No", "Tax,Duties & Taxes,0,No",
                      "Capital,Capital Account,100,No", "Test,Unknown,0,No"):
            with self.assertRaises(HTTPException):
                service.parse_chart(CSV + extra)

    async def test_client_chart_access_and_archiving(self):
        from app.api.v1.ledgers import list_ledgers, delete_ledger
        self.user.tenant_id = "tenant"
        for key, tenant in [("one", "tenant"), ("two", "tenant"), ("three", "other")]:
            self.session.add(Client(id=key, name=key, tenant_id=tenant))
            self.session.add(Ledger(id=key, client_id=key, tenant_id=tenant, name="Bank", tally_name="Bank"))
        self.session.commit()
        chart = await list_ledgers("one", self.db, self.user)
        self.assertEqual([x["id"] for x in chart], ["one"])
        with self.assertRaises(HTTPException):
            await list_ledgers("three", self.db, self.user)
        with self.assertRaises(HTTPException):
            await delete_ledger("two", "one", self.db, self.user)
        self.client.is_active = False
        with self.assertRaises(HTTPException):
            await self.review()

    async def test_changed_existing_ledger_stops_next_write(self):
        job = await self.approve()
        await self.step(job)
        self.nodes.pop()
        self.assertEqual((await self.step(job))["state"], "needs_attention")
        self.assertEqual(self.writes, ["Rent"])

    async def test_missing_cash_rejects_incomplete_export(self):
        self.nodes.clear()
        with self.assertRaises(HTTPException):
            await self.review()
        self.assertFalse(self.writes)
