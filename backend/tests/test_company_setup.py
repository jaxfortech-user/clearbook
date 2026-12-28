"""Safety boundaries for company setup, master recovery and dated readiness."""
import unittest
from contextlib import asynccontextmanager
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree as ET
from fastapi import HTTPException
from app.services.linked_tally import TallyGateway, inventory_reviews, xml_root, LinkedPostingError
from app.services.company_setup import execute_master_job, refresh_company
from app.services.inventory_opening import opening_xml, opening_signature, expected_signature, signature_equal
from app.core.tally_access import tally_access

@asynccontextmanager
async def unlocked(*args):
    yield

def catalog():
    return {"company_guid":"guid", "company":"Company", "tracking_enabled":False,
        "godowns":["Main Location"], "stock_items":[], "stock_groups":["Primary"],
        "units":[], "batches":{}, "master_warnings":[], "synced_at":datetime.utcnow().isoformat()}

class SetupTests(unittest.IsolatedAsyncioTestCase):
    async def test_all_master_blockers_are_reported_together(self):
        gateway = TallyGateway(None,"Company",date(2026,1,1),date(2026,1,2))
        result = await gateway.readiness([{"number":"D1", "items":[{"name":"Pipe","per":"Metre","godown":"Missing","batch":""}]}],catalog())
        self.assertFalse(result["ready"])
        self.assertEqual({row["code"] for row in result["issues"]},{"tracking_disabled","godown_missing","item_missing"})

    async def test_nonbatch_item_does_not_need_a_user_batch(self):
        data=catalog(); data["tracking_enabled"]=True
        data["stock_items"]=[{"name":"Pipe","unit":"Metre","batchwise":False}]
        gateway=TallyGateway(None,"Company",date.today(),date.today())
        result=await gateway.readiness([{"number":"D1","items":[{"name":"Pipe","per":"Metre","godown":"Main Location","batch":""}]}],data)
        self.assertTrue(result["ready"])

    async def test_company_guid_change_does_not_replace_binding(self):
        client=SimpleNamespace(tenant_id="t",id="c",connector_id="pc",tally_company="Company",tally_setup={"company_guid":"original"})
        db=SimpleNamespace(commit=AsyncMock())
        with patch.object(TallyGateway,"inventory_masters",AsyncMock(return_value=catalog())):
            with self.assertRaises(HTTPException) as error: await refresh_company(db,client)
        self.assertEqual(error.exception.status_code,409)
        self.assertEqual(client.tally_setup["company_guid"],"original")
        db.commit.assert_not_awaited()

    async def test_resuming_partial_setup_does_not_repeat_unit_write(self):
        client=SimpleNamespace(id="c",tenant_id="t",tally_company="Company")
        job=SimpleNamespace(id="j",company_guid="guid",payload={"items":[{"name":"Pipe","unit":"Metre","parent_group":"Primary"}]},
            progress={"pipe":{"state":"creating_item"}},state="needs_attention",updated_at=datetime.utcnow())
        data=catalog(); data["units"]=["Metre"]
        complete=catalog(); complete["units"]=["Metre"]
        complete["stock_items"]=[{"name":"Pipe","unit":"Metre","parent":""}]
        db=SimpleNamespace(commit=AsyncMock())
        with patch("app.services.company_setup.company_post_lock",unlocked), patch("app.services.company_setup.refresh_company",AsyncMock(side_effect=[data,complete])), patch("app.services.company_setup.route_tally_xml",AsyncMock(return_value="<RESPONSE><CREATED>1</CREATED></RESPONSE>")) as write, patch("app.services.company_setup.audit_log",AsyncMock()):
            result=await execute_master_job(db,client,job,"reviewer")
        self.assertEqual(result["state"],"verified")
        self.assertEqual(write.await_count,1)
        self.assertIn("<STOCKITEM",write.await_args.args[1])
        self.assertEqual(ET.fromstring(write.await_args.args[1]).findtext(".//STOCKITEM/PARENT"), "")
        self.assertEqual(result["progress"]["pipe"]["parent_group"], "Primary")

    async def test_verified_root_item_is_not_created_again_on_resume(self):
        client=SimpleNamespace(id="c",tenant_id="t",tally_company="Company")
        job=SimpleNamespace(id="j",company_guid="guid",payload={"items":[{"name":"Pipe","unit":"Metre","parent_group":"Primary"}]},
            progress={"pipe":{"state":"verified"},"error":"Old rejected request"},state="needs_attention",updated_at=datetime.utcnow())
        data=catalog(); data["stock_items"]=[{"name":"Pipe","unit":"Metre","parent":""}]
        with patch("app.services.company_setup.company_post_lock",unlocked), patch("app.services.company_setup.refresh_company",AsyncMock(return_value=data)), patch("app.services.company_setup.route_tally_xml",AsyncMock()) as write, patch("app.services.company_setup.audit_log",AsyncMock()):
            result=await execute_master_job(SimpleNamespace(commit=AsyncMock()),client,job,"reviewer")
        self.assertEqual(result["state"],"verified")
        self.assertNotIn("error", result["progress"])
        write.assert_not_awaited()

    async def test_custom_group_mismatch_remains_blocked(self):
        data=catalog(); data["stock_items"]=[{"name":"Pipe","unit":"Metre","parent":"Plumbing"}]
        job=SimpleNamespace(id="j",company_guid="guid",payload={"items":[{"name":"Pipe","unit":"Metre","parent_group":"Primary"}]},progress={},state="prepared",updated_at=datetime.utcnow())
        client=SimpleNamespace(id="c",tenant_id="t",tally_company="Company")
        with patch("app.services.company_setup.company_post_lock",unlocked), patch("app.services.company_setup.refresh_company",AsyncMock(return_value=data)), patch("app.services.company_setup.route_tally_xml",AsyncMock()) as write:
            result=await execute_master_job(SimpleNamespace(commit=AsyncMock()),client,job,"reviewer")
        self.assertEqual(result["state"],"needs_attention")
        write.assert_not_awaited()

    async def test_existing_conflicting_item_is_never_altered(self):
        data=catalog(); data["stock_items"]=[{"name":"Pipe","unit":"Pcs","parent":"Primary"}]
        job=SimpleNamespace(id="j",company_guid="guid",payload={"items":[{"name":"Pipe","unit":"Metre","parent_group":"Primary"}]},progress={},state="prepared",updated_at=datetime.utcnow())
        client=SimpleNamespace(id="c",tenant_id="t",tally_company="Company")
        with patch("app.services.company_setup.company_post_lock",unlocked), patch("app.services.company_setup.refresh_company",AsyncMock(return_value=data)), patch("app.services.company_setup.route_tally_xml",AsyncMock()) as write:
            result=await execute_master_job(SimpleNamespace(commit=AsyncMock()),client,job,"reviewer")
        self.assertEqual(result["state"],"needs_attention")
        write.assert_not_awaited()

    async def test_settings_scope_filters_other_tenants(self):
        result=SimpleNamespace(scalar_one_or_none=lambda:None)
        db=SimpleNamespace(execute=AsyncMock(return_value=result))
        request=SimpleNamespace(path_params={"client_id":"foreign"},query_params={},method="GET")
        with self.assertRaises(HTTPException) as error:
            await tally_access(request,db,SimpleNamespace(role="ca_staff",tenant_id="my-tenant"))
        self.assertEqual(error.exception.status_code,404)
        self.assertIn("tenant_id",str(db.execute.await_args.args[0]))

class AvailabilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_empty_company_reports_insufficient_stock_without_any_write(self):
        gateway=TallyGateway(None,"Company",date(2026,1,1),date(2026,1,2))
        gateway.collection=AsyncMock(return_value=[ET.fromstring('<STOCKITEM NAME="Pipe"><OPENINGBALANCE>0 Metre</OPENINGBALANCE></STOCKITEM>')])
        gateway._vouchers=AsyncMock(return_value=[])
        gateway.stock=AsyncMock(return_value={"Pipe":"0"})
        snapshot=[]
        issues=await gateway.availability_issues([{"number":"D1","voucher_type":"Delivery Note","details":{"date":"2026-01-01"},
            "items":[{"name":"Pipe","godown":"Main Location","batch":"","quantity":"10","per":"Metre"}]}],stock_snapshot=snapshot)
        self.assertEqual(snapshot,[dict(day='20260101', key=['Pipe','Main Location','Primary Batch','Metre'],
                                        quantity='10', available='0')])
        self.assertEqual(issues[0]["code"],"insufficient_stock")

    async def test_partial_detail_export_blocks_stock_availability(self):
        gateway=TallyGateway(None,"Company",date(2026,1,1),date(2026,1,2))
        gateway.collection=AsyncMock(return_value=[ET.fromstring('<STOCKITEM NAME="Pipe"><OPENINGBALANCE>0 Metre</OPENINGBALANCE></STOCKITEM>')])
        gateway._vouchers=AsyncMock(return_value=[])
        gateway.stock=AsyncMock(return_value={"Pipe":"100"})
        with self.assertRaisesRegex(LinkedPostingError,"does not reconcile"):
            await gateway.availability_issues([{"number":"D1","voucher_type":"Delivery Note","details":{"date":"2026-01-01"},
                "items":[{"name":"Pipe","godown":"Main Location","batch":"","quantity":"10","per":"Metre"}]}])

class AuthenticationTests(unittest.IsolatedAsyncioTestCase):
    async def test_tally_administration_rejects_unauthenticated_requests(self):
        import httpx
        from app.main import app
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test") as client:
            for method,path in [("GET","/api/v1/tally/settings/foreign"),("PATCH","/api/v1/tally/settings/foreign"),
                                ("GET","/api/v1/tally/test/foreign"),("GET","/api/v1/clients/foreign/tally-setup")]:
                response=await client.request(method,path,json={} if method=="PATCH" else None)
                self.assertIn(response.status_code,(401,403),path)

class OpeningRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def opening_job(self, progress=None):
        return SimpleNamespace(id="opening",company_guid="guid",payload={"kind":"inventory_opening","books_begin":"2026-01-01",
            "source_document_id":"source","lines":[{"name":"Pipe","unit":"Metre","godown":"Main Location","batch":"","quantity":"2.5","value":"25.00"}]},
            progress=progress or {},state="prepared",updated_at=datetime.utcnow())
    async def test_opening_retry_adopts_verified_readback_without_a_second_write(self):
        from app.services.inventory_opening import execute_opening_job
        job=self.opening_job({"Pipe":{"state":"sending"}})
        data=catalog(); data["books_begin"]="20260101"; data["stock_items"]=[{"name":"Pipe","unit":"Metre","batchwise":False}]
        node=ET.fromstring(opening_xml("Company","Pipe","Metre",job.payload["lines"])).find(".//STOCKITEM")
        gateway=SimpleNamespace(_vouchers=AsyncMock(return_value=[]),object=AsyncMock(return_value=node))
        client=SimpleNamespace(id="c",tenant_id="t",tally_company="Company")
        with patch("app.services.inventory_opening.company_post_lock",unlocked),patch("app.services.inventory_opening.refresh_company",AsyncMock(return_value=data)),patch("app.services.inventory_opening.TallyGateway",return_value=gateway),patch("app.services.inventory_opening.route_tally_xml",AsyncMock()) as write,patch("app.services.inventory_opening.audit_log",AsyncMock()):
            result=await execute_opening_job(SimpleNamespace(commit=AsyncMock()),client,job,"reviewer")
        self.assertEqual(result["state"],"verified"); write.assert_not_awaited()

    async def test_used_item_is_blocked_before_opening_write(self):
        from app.services.inventory_opening import execute_opening_job
        job=self.opening_job()
        data=catalog();data["books_begin"]="20260101";data["stock_items"]=[{"name":"Pipe","unit":"Metre","batchwise":False}]
        history=ET.fromstring("<VOUCHER><ALLINVENTORYENTRIES.LIST><STOCKITEMNAME>Pipe</STOCKITEMNAME></ALLINVENTORYENTRIES.LIST></VOUCHER>")
        gateway=SimpleNamespace(_vouchers=AsyncMock(return_value=[history]),object=AsyncMock(return_value=ET.fromstring("<STOCKITEM/>")))
        client=SimpleNamespace(id="c",tenant_id="t",tally_company="Company")
        with patch("app.services.inventory_opening.company_post_lock",unlocked),patch("app.services.inventory_opening.refresh_company",AsyncMock(return_value=data)),patch("app.services.inventory_opening.TallyGateway",return_value=gateway),patch("app.services.inventory_opening.route_tally_xml",AsyncMock()) as write:
            result=await execute_opening_job(SimpleNamespace(commit=AsyncMock()),client,job,"reviewer")
        self.assertEqual(result["state"],"needs_attention"); write.assert_not_awaited()

class OpeningTests(unittest.TestCase):
    def test_stock_xml_uses_empty_root_but_preserves_named_groups(self):
        from app.api.v1.tally import _create_stock_item_xml
        for group, expected in [("Primary", ""), ("Pipes & Fittings", "Pipes & Fittings")]:
            node=ET.fromstring(_create_stock_item_xml("Company", "Pipe & elbow", "Pcs", group, True)).find(".//STOCKITEM")
            self.assertEqual(node.findtext("PARENT"), expected)
            self.assertEqual(node.findtext("ISBATCHWISEON"), "Yes")
            self.assertEqual(node.get("NAME"), "Pipe & elbow")

    def test_opening_allocations_preserve_values_locations_and_xml_escaping(self):
        rows=[{"godown":"Main & Store","batch":"","quantity":"2.5","value":"25.00"}]
        root=ET.fromstring(opening_xml("A & B","Pipe & fittings","Metre",rows))
        node=root.find(".//STOCKITEM")
        self.assertEqual(node.get("ACTION"),"Alter")
        self.assertEqual(node.findtext("OPENINGBALANCE"),"2.5 Metre")
        self.assertTrue(signature_equal(opening_signature(node),expected_signature(rows)))

    def test_tally_error_response_never_proves_success(self):
        with self.assertRaises(LinkedPostingError): xml_root("<ERRORMSG>Not found</ERRORMSG>")

    def test_uncertain_name_is_a_suggestion_not_a_match(self):
        data=catalog(); data["stock_items"]=[{"name":"PVC pipe 25 mm","unit":"Metre"}]
        result=inventory_reviews([{"name":"PVC pipe 25mm","per":"Metre"}],[],data,{})
        self.assertFalse(result["items"][0]["matched"])
        self.assertEqual(result["items"][0]["suggestion"],"PVC pipe 25 mm")

if __name__=="__main__": unittest.main()
