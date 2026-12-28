"""Phase 1A negative controls. No Tally process or network required."""
from datetime import date, datetime
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch
from xml.etree.ElementTree import fromstring

from fastapi import HTTPException

from app.core import tally_routing as routing
from app.services import posting_controls as controls
from app.services.linked_tally import LinkedPostingError, xml_root
from app.models.client import Client
from app.models.voucher import Voucher
from app.api.v1 import vouchers


class FinancialWriteTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = Client(id="c", tenant_id="t", name="Review", is_active=True,
            tally_company="Alpha & Co", connector_id="pc", tally_setup={"company_guid":"G"})
        self.v = Voucher(id="v", client_id="c", tenant_id="t", amount=12, currency="GBP",
            approved_at=datetime(2026,1,2), voucher_type="Journal", voucher_date=date(2026,1,1),
            ledger_entries=[], approved_entries=[{"ledger_name":"test","amount":12,"is_debit":True}])
        self.xml = ('<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>'
            '<BODY><IMPORTDATA><REQUESTDESC><STATICVARIABLES><SVCURRENTCOMPANY>Alpha &amp; Co</SVCURRENTCOMPANY>'
            '</STATICVARIABLES></REQUESTDESC><REQUESTDATA><TALLYMESSAGE><VOUCHER ACTION="Create" REMOTEID="v">'
            '<GUID>v</GUID><DATE>20260101</DATE></VOUCHER></TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>')
        self.identity = '<ENVELOPE><COMPANY NAME="Alpha &amp; Co"><GUID>G</GUID></COMPANY></ENVELOPE>'

    def test_failed_or_ambiguous_status_even_with_plausible_data(self):
        for bad in ("<STATUS>0</STATUS>", "<HEADER><STATUS>0</STATUS></HEADER>",
                    "<HEADER><STATUS>1</STATUS><STATUS>0</STATUS></HEADER>",
                    "<ERRORS>1</ERRORS>", "<STATUS/>", "<EXCEPTIONS>1</EXCEPTIONS>"):
            with self.subTest(bad=bad), self.assertRaises(LinkedPostingError):
                xml_root("<ENVELOPE>"+bad+"<COLLECTION><VOUCHER/></COLLECTION></ENVELOPE>")
        self.assertEqual(xml_root("<RESPONSE><CREATED>1</CREATED></RESPONSE>").tag,"RESPONSE")
        self.assertEqual(xml_root("<ENVELOPE><HEADER><STATUS>1</STATUS></HEADER></ENVELOPE>").tag,"ENVELOPE")

    def test_debug_transport_never_imports(self):
        from app.api.v1.tally import _post_tally_xml
        with patch("app.api.v1.tally.httpx.Client") as transport:
            with self.assertRaises(ValueError):
                _post_tally_xml("unused", 0, self.xml)
            transport.assert_not_called()

    def test_master_cannot_bypass_opening_controls(self):
        controls.guard_master_values(fromstring('<STOCKITEM ACTION="Create"><OPENINGBALANCE>0 kg</OPENINGBALANCE></STOCKITEM>'))
        for xml in ('<LEDGER><OPENINGBALANCE>20</OPENINGBALANCE></LEDGER>',
                    '<LEDGER ACTION="Alter"><OPENINGBALANCE>0</OPENINGBALANCE></LEDGER>',
                    '<COMPANY><BOOKSFROM>20250101</BOOKSFROM></COMPANY>'):
            with self.assertRaises(HTTPException):
                controls.guard_master_values(fromstring(xml))
            with controls.intent("opening", "job", "actor", {}):
                controls.guard_master_values(fromstring(xml))

    def test_authority_is_firm_and_role_bound(self):
        for tenant,role,active in (("other","ca_admin",True),("t","ca_staff",True),("t","ca_admin",False)):
            with self.assertRaises(HTTPException):
                controls.require_actor(NS(tenant_id=tenant,role=role,is_active=active),"t")

    def test_fingerprint_tracks_business_changes_and_ignores_transport_state(self):
        def stamp():
            return controls.digest(self.v,self.client,None,None,"actor")
        expected=stamp()
        self.v.status="queued_for_tally"
        self.v.updated_at=datetime.utcnow()
        self.assertEqual(stamp(),expected)
        for obj,field,value in ((self.client,"connector_id","other"),(self.client,"tally_setup",{"company_guid":"B"}),
                (self.v,"currency","SGD"),(self.v,"narration","changed"),(self.v,"approved_entries",[])):
            saved=getattr(obj,field)
            setattr(obj,field,value)
            self.assertNotEqual(expected,stamp())
            setattr(obj,field,saved)
        policy=NS(id="p",revision=1,policy={})
        self.assertNotEqual(expected,controls.digest(self.v,self.client,None,policy,"actor"))

    async def test_local_lock_includes_boundary_and_linked_dates(self):
        self.client.period_locked_until=date(2026,1,1)
        with self.assertRaises(HTTPException):
            await controls.periods(None,self.client,[date(2026,1,2),date(2026,1,1)])
        await controls.periods(None,self.client,[date(2026,1,2)])

    async def test_no_write_without_persisted_intent_or_live_identity(self):
        for identity in (self.identity,self.identity.replace(">G<",">X<")):
            with patch.object(routing,"_dispatch",AsyncMock(return_value=identity)) as send:
                with self.assertRaises((HTTPException,LinkedPostingError)):
                    await routing._import_scoped(self.client,self.xml,NS(id="pc"),"pc")
                self.assertEqual(send.await_count,1)
                self.assertIn("Export",send.await_args.args[1])

    async def test_every_master_reaches_the_verified_company_despite_tally_counters(self):
        from contextlib import asynccontextmanager
        from app.api.v1.parties import party_xml
        from app.api.v1.tally import _create_stock_group_xml, _create_stock_item_xml, _create_unit_xml
        from app.services import ledger_import, warehouse_review
        company = self.client.tally_company
        party = NS(kind="supplier", name="Courier & Co", address="Office 2", city="Dubai", country="UAE",
                   trn="100000000000007", email=None, phone=None, maintain_billwise=True, credit_days=0)
        masters = [party_xml(party, company, "Create", "20260101"),
                   warehouse_review.create_xml(company, "Main Warehouse"),
                   _create_stock_group_xml(company, "Electrical Supplies"),
                   _create_unit_xml(company, "Pcs", 0),
                   _create_stock_item_xml(company, "Cable reel", "Pcs", "Electrical Supplies", True),
                   ledger_import.create_xml(company, {"name":"Rent Expense","group":"Indirect Expenses","rate":""}),
                   ledger_import.create_xml(company, {"name":"Input VAT 5%","group":"Duties & Taxes","rate":"5"})]
        row = ('<COMPANY NAME="Alpha &amp; Co" RESERVEDNAME=""><GUID TYPE="String">G</GUID>'
               '<NAME TYPE="String">Alpha &amp; Co</NAME></COMPANY>')
        reply = ('<ENVELOPE><HEADER><VERSION>1</VERSION><STATUS>1</STATUS></HEADER><BODY><DESC><CMPINFO>'
                 '<COMPANY>0</COMPANY><LEDGER>2</LEDGER></CMPINFO></DESC><DATA><TALLYMESSAGE>%s</TALLYMESSAGE>'
                 '</DATA></BODY></ENVELOPE>')
        ack = '<RESPONSE><CREATED>1</CREATED><ERRORS>0</ERRORS></RESPONSE>'
        @asynccontextmanager
        async def fence(*args):
            yield
        with patch("app.services.posting_controls.dispatch_fence", fence):
            for xml in masters:
                with patch.object(routing,"_dispatch",AsyncMock(side_effect=[reply % row,ack])) as send:
                    self.assertEqual(await routing._import_scoped(self.client,xml,NS(id="pc"),"pc"),ack)
                    self.assertEqual(send.await_count,2)
            for bad in ("", row+row, row.replace("Alpha","Other"),
                        row.replace(">G<",">X<"), row.replace(">G<","><"),
                        row.replace("</GUID>","</GUID><GUID>X</GUID>")):
                with self.subTest(bad=bad), patch.object(routing,"_dispatch",AsyncMock(return_value=reply % bad)) as send:
                    with self.assertRaises(LinkedPostingError):
                        await routing._import_scoped(self.client,masters[0],NS(id="pc"),"pc")
                    self.assertEqual(send.await_count,1)

    async def test_wrong_destination_and_alter_never_reach_transport(self):
        for body in (self.xml.replace("Alpha","Other"),self.xml.replace("Create","Alter")):
            with patch.object(routing,"_dispatch",AsyncMock()) as send:
                with self.assertRaises(LinkedPostingError):
                    await routing._import_scoped(self.client,body,NS(id="pc"),"pc")
                send.assert_not_awaited()

    async def test_recovery_without_collection_is_not_proof_of_absence(self):
        for result in ("<ENVELOPE/>","<ENVELOPE><HEADER><STATUS>0</STATUS></HEADER><COLLECTION/></ENVELOPE>"):
            with patch.object(routing,"route_tally_xml",AsyncMock(return_value=result)):
                proof=await vouchers._verify_tally_voucher(self.client,self.client.tally_company,"v",self.v.voucher_date)
                self.assertFalse(proof["verified"])
                self.assertNotEqual(proof["reason"],"No exported Tally voucher with the Clearbook remote ID")

    async def test_ambiguous_and_missing_request_are_never_dispatched(self):
        with patch.object(routing,"_connector_for_client",AsyncMock(return_value=NS(id="pc"))), \
                patch.object(routing,"_dispatch",AsyncMock()) as send:
            for xml in ("<X/>", self.xml.replace("</HEADER>", "<TALLYREQUEST>Export</TALLYREQUEST></HEADER>"),
                        self.xml.replace("Import Data","Unexpected")):
                with self.assertRaises(ValueError):
                    await routing.route_tally_xml(self.client,xml)
            send.assert_not_awaited()

    async def test_intent_is_reset_when_worker_exits(self):
        with self.assertRaises(RuntimeError):
            with controls.intent("voucher","v","actor","claim"):
                raise RuntimeError("stop")
        with self.assertRaises(HTTPException):
            async with controls.dispatch_fence(self.client,fromstring("<VOUCHER/>")):
                self.fail("Leaked authority")
