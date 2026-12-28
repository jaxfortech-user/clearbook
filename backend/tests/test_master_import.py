import unittest
from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch
from xml.etree import ElementTree as ET

from fastapi import HTTPException

from app.api.v1.company_setup import CombinedImport, master_import
from app.api.v1.parties import parse_party_csv, sync_party
from app.services.master_import import advance_import, check_inventory, plan_import
from app.services.linked_tally import TallyGateway


@asynccontextmanager
async def unlocked(*args):
    yield


class MasterImportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.csv = "name,kind,address,city\nExample,customer,Street,Dubai\n"
        self.row = parse_party_csv(self.csv.encode())["rows"][0]
        self.body = CombinedImport(party_csv=self.csv, items=[
            dict(name="Paper", unit="Box", parent_group="Stationery", decimal_places=0)])
        self.items = [r.model_dump() for r in self.body.items]
        self.catalog = dict(company_guid="g", company="Test", stock_items=[], stock_groups=["Primary"],
                            units=[], unit_precision={}, synced_at="2026-11-01")
        self.client = NS(id="c", tenant_id="t", connector_id="pc", is_active=True, tally_company="Test", tally_setup={"company_guid": "g"})
        self.user = NS(role="ca_admin", email="admin@example.org")
        self.db = NS(execute=AsyncMock(), commit=AsyncMock(), refresh=AsyncMock())
        self.job = NS(id="j", company_guid="g", state="pending", progress={}, updated_at=datetime.now(),
                      payload=dict(kind="master_import", company="Test", groups=["Stationery"], units=["Box"],
                                   existing_items=[], existing_parties=[], items=self.items,
                                   parties=[dict(id="p", name="Example", version=1)]))

    def test_conflicts_block_writes(self):
        for items, catalog in [
            (self.items * 2, self.catalog),
            (self.items, dict(self.catalog, master_warnings=["incomplete"])),
            (self.items, dict(self.catalog, units=["Box"], unit_precision={"Box": 2})),
            (self.items, dict(self.catalog, stock_items=[dict(name="Paper", unit="Roll")]))]:
            with self.assertRaises(HTTPException):
                check_inventory(items, catalog)

    async def test_preview_rejects_duplicate_parties(self):
        with self.assertRaises(HTTPException):
            await plan_import(self.db, self.client, [self.row] * 2, self.items, self.catalog)
        self.db.execute.assert_not_awaited()

    async def test_review_bound_to_client_and_file_contents(self):
        self.db.execute.return_value = MagicMock()
        self.db.execute.return_value.scalars.return_value.all.return_value = []
        with patch("app.api.v1.company_setup.scoped_client", AsyncMock(return_value=self.client)), \
             patch.object(TallyGateway, "inventory_masters", AsyncMock(return_value=self.catalog)), \
             patch.object(TallyGateway, "collection", AsyncMock(return_value=[])), \
             patch("app.services.master_import.reserve_import", AsyncMock()) as reserve:
            plan = await master_import("c", self.body, self.db, self.user)
            self.assertEqual(plan["groups"], ["Stationery"])
            self.assertEqual(plan["units"], ["Box"])
            self.body.review_key = plan["review_key"]
            self.body.items[0].name = "Changed"
            with self.assertRaises(HTTPException) as error:
                await master_import("c", self.body, self.db, self.user)
            self.assertEqual(error.exception.status_code, 409)
            reserve.assert_not_awaited()

    async def test_wrong_company_or_role_cannot_resume(self):
        for role, guid in [("staff", "g"), ("ca_admin", "other")]:
            self.user.role, self.job.company_guid = role, guid
            with self.assertRaises(HTTPException):
                await advance_import(self.db, self.client, self.job, self.user)
        self.db.commit.assert_not_awaited()

    async def test_retry_reads_existing_party_without_writing(self):
        party = NS(**self.row, id="p", version=1, synced_at=None, synced_company=None, source_document_id=None)
        self.db.execute.return_value = MagicMock()
        self.db.execute.return_value.scalar_one_or_none.return_value = party
        ledger = """<LEDGER NAME="Example"><PARENT>Sundry Debtors</PARENT><ISBILLWISEON>Yes</ISBILLWISEON>
        <ADDRESS.LIST><ADDRESS>Street</ADDRESS><ADDRESS>Dubai</ADDRESS></ADDRESS.LIST>
        <COUNTRYOFRESIDENCE>United Arab Emirates</COUNTRYOFRESIDENCE></LEDGER>"""
        company = ET.fromstring("<COMPANY><GUID>g</GUID><BOOKSFROM>20261101</BOOKSFROM></COMPANY>")
        with patch("app.api.v1.parties.client_for", AsyncMock(return_value=self.client)), \
             patch("app.api.v1.parties.log", AsyncMock()), \
             patch.object(TallyGateway, "collection", AsyncMock(return_value=[ET.fromstring(ledger)])), \
             patch.object(TallyGateway, "object", AsyncMock(return_value=company)), \
             patch("app.api.v1.parties.route_tally_xml", AsyncMock(return_value=ledger)) as send:
            result = await sync_party("c", "p", False, self.db, self.user, setup_guid="g")
            self.assertEqual(result["sync_status"], "verified")
            send.assert_awaited_once()
            self.assertIn("Export", send.await_args.args[1])
            send.return_value = ledger.replace("Street", "Different")
            with self.assertRaises(HTTPException):
                await sync_party("c", "p", False, self.db, self.user, setup_guid="g")
            self.assertEqual(send.await_count, 2)

    async def test_pause_then_resume_party_and_create_group_once(self):
        with patch("app.services.master_import.company_post_lock", unlocked), \
             patch("app.services.company_setup.company_post_lock", unlocked), \
             patch("app.api.v1.parties.sync_party", AsyncMock(side_effect=[HTTPException(503, "timeout"), {}])) as sync, \
             patch("app.services.company_setup.refresh_company", AsyncMock(side_effect=[
                 self.catalog, dict(self.catalog, stock_groups=["Primary", "Stationery"])])), \
             patch("app.services.company_setup.route_tally_xml", AsyncMock(return_value="<RESPONSE/>")) as send:
            async def step():
                return await advance_import(self.db, self.client, self.job, self.user)
            self.assertEqual((await step())["state"], "needs_attention")
            self.assertEqual((await step())["progress"]["party_import"]["count"], 1)
            self.assertEqual((await step())["state"], "pending")
            self.assertEqual(sync.await_count, 2)
            send.assert_awaited_once()
            self.assertIn('STOCKGROUP NAME="Stationery" ACTION="Create"', send.await_args.args[1])
