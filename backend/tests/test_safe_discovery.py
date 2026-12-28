import asyncio
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from xml.etree.ElementTree import fromstring

from app.core import tally_routing as routing
from app.core.tally_guard import validate_export
from app.core.tally_tunnel import TallyTunnelManager
from app.services.autonomous_policy import (discover_facts, document_rates, effective_policy,
                                            policy_diagnostics, suggestions, tally_facts)
from app.services.linked_tally import LinkedPostingError
from app.services.master_catalog import build_setup


class DiscoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = NS(id="client", tally_company="River", connector_id="pc", trn="1234567",
                         tally_setup={"company_guid": "g"})
        self.company = fromstring("<COMPANY><GUID>g</GUID><CURRENCYNAME>?</CURRENCYNAME></COMPANY>")

    async def test_connector_capability_is_connection_scoped(self):
        manager = TallyTunnelManager()
        socket = object()
        manager.register("pc",socket)
        xml = ("<ENVELOPE><HEADER><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Object</TYPE><SUBTYPE>Company</SUBTYPE><ID>River</ID></HEADER>"
               "<BODY><DESC><FETCHLIST><FETCH>GUID</FETCH><FETCH>BaseCurrencyCode</FETCH>"
               "</FETCHLIST></DESC></BODY></ENVELOPE>")
        dispatch = AsyncMock(return_value="ok")
        with patch.object(routing,"tunnel_manager",manager), patch.object(routing,"_dispatch",dispatch), patch.object(
                routing,"_connector_for_client",AsyncMock(return_value=NS(id="pc"))):
            await routing.route_tally_xml(self.client,xml)
            self.assertNotIn("BaseCurrencyCode",dispatch.await_args.args[1])
            manager.set_policy_scalars("pc",True)
            await routing.route_tally_xml(self.client,xml)
            self.assertEqual(dispatch.await_args.args[1],xml)
            manager.deregister("pc",socket)
            self.assertFalse(manager.supports_policy_scalars("pc"))

    def test_reject_unsafe_exports(self):
        header = "<HEADER><TYPE>Object</TYPE><SUBTYPE>Company</SUBTYPE><ID>River</ID></HEADER>"
        for fields in ("", "<FETCH>*</FETCH>", "<FETCH>All</FETCH>", "<FETCH>VAT.*</FETCH>"):
            with self.assertRaises(ValueError):
                validate_export(f"<ENVELOPE>{header}<BODY><DESC><FETCHLIST>{fields}</FETCHLIST></DESC></BODY></ENVELOPE>")
        with self.assertRaises(ValueError):
            validate_export("<COLLECTION><TYPE>Company</TYPE></COLLECTION>")
        validate_export(f"<ENVELOPE>{header}<BODY><DESC><FETCHLIST><FETCH>GUID</FETCH></FETCHLIST></DESC></BODY></ENVELOPE>")

    async def test_catalog_requests_with_offline_transport(self):
        from datetime import date
        from app.services.linked_tally import TallyGateway
        requests = []

        async def reply(client, xml):
            validate_export(xml)
            requests.append(xml)
            if "<SUBTYPE>Company" in xml:
                return ("<COMPANY NAME='River'><GUID>g</GUID><CURRENCYNAME>?</CURRENCYNAME>"
                        "<ISVATENABLED>Yes</ISVATENABLED><TRN>1234567</TRN>"
                        "<VATREGDATE>20200101</VATREGDATE><VATSTANDARDRATE>13</VATSTANDARDRATE></COMPANY>")
            if "<TYPE>Currency" in xml:
                return ("<COLLECTION><CURRENCY NAME='kr'><ISBASECURRENCY>Yes</ISBASECURRENCY>"
                        "<FORMALNAME>Swedish Krona</FORMALNAME></CURRENCY></COLLECTION>")
            return "<COLLECTION/>"

        gateway = TallyGateway(self.client, "River", date.today(), date.today())
        with patch("app.services.linked_tally.route_tally_xml", reply):
            catalog = await gateway.inventory_masters()
        self.assertIn("<FETCH>VATRegDate</FETCH>", requests[0])
        self.assertEqual(catalog["policy_facts"], {"currency":"SEK","tax_registered":True,"vat_rate":13})
        self.assertTrue(all("<SVCURRENTCOMPANY>River</SVCURRENTCOMPANY>" in r for r in requests))

    async def test_targeted_currency_and_identity(self):
        base = fromstring("<CURRENCY><ISBASECURRENCY>Yes</ISBASECURRENCY><FORMALNAME>Swiss Franc</FORMALNAME></CURRENCY>")
        other = fromstring("<CURRENCY NAME='?'><FORMALNAME>Euro</FORMALNAME></CURRENCY>")
        gateway = NS(collection=AsyncMock(return_value=[other]), object=AsyncMock(return_value=self.company))
        self.assertEqual(await discover_facts(gateway,self.company,self.client), {})
        gateway.collection.return_value = [base, other]
        self.assertEqual(await discover_facts(gateway,self.company,self.client), {"currency":"CHF"})
        gateway.collection.return_value = [base, base]
        self.assertTrue((await discover_facts(gateway,self.company,self.client))["currency_evidence_conflict"])
        gateway.object.return_value = fromstring("<COMPANY><GUID>g2</GUID></COMPANY>")
        with self.assertRaises(LinkedPostingError):
            await discover_facts(gateway,self.company,self.client)

    def test_registration_needs_explicit_evidence(self):
        fields = "<ISVATENABLED>Yes</ISVATENABLED><TRN>1234567</TRN>"
        self.assertEqual(tally_facts(fromstring(f"<COMPANY>{fields}</COMPANY>"), "1234567"), {})
        company = fromstring(f"<COMPANY>{fields}<VATREGDATE>20200101</VATREGDATE></COMPANY>")
        self.assertEqual(tally_facts(company,"1234567"), {"tax_registered":True})
        self.assertEqual(tally_facts(company,"7654321"), {"tax_identity_mismatch":True})
        company.find("VATREGDATE").text = "29990101"
        self.assertEqual(tally_facts(company,"1234567"), {})

    def test_no_currency_default_or_conflict_as_policy(self):
        self.assertEqual(tally_facts(fromstring("<COMPANY><CURRENCYNAME>Dhs</CURRENCYNAME></COMPANY>")), {})
        conflict = tally_facts(fromstring("<COMPANY><CURRENCYNAME>GBP</CURRENCYNAME><BASECURRENCYNAME>EUR</BASECURRENCYNAME></COMPANY>"))
        self.assertTrue(conflict["currency_evidence_conflict"])
        self.assertEqual(effective_policy({}, conflict), {})

    def test_rate_labels_do_not_infer_rates_from_amounts(self):
        data = dict(source_text_method="pdf_text",
                    source_text="TRN 123 4567\nVAT @ 12,5% / 8% VAT\nVAT amount 25.00\nDiscount 9%")
        self.assertEqual(document_rates(data,"1234567"), [8,12.5])
        self.assertEqual(document_rates(data,"123456"), [])

    def test_history_only_same_binding(self):
        catalog = dict(company="River",company_guid="g",synced_at=datetime.now(timezone.utc).isoformat(),
                       stock_items=[], policy_facts={"currency":"EUR"})
        client = self.client
        client.tally_setup = build_setup(client,catalog)
        client.tally_setup = build_setup(client,dict(catalog,policy_facts={}))
        self.assertEqual(suggestions(client),{})
        history = policy_diagnostics(client,["currency"],{})["previous"]
        self.assertEqual(history["currency"]["value"],"EUR")
        client.connector_id = "other"
        self.assertEqual(policy_diagnostics(client,["currency"],{})["previous"],{})

    async def test_serialized_on_shared_connector(self):
        active = 0
        async def dispatch(*args):
            nonlocal active
            active += 1
            await asyncio.sleep(0.01)
            self.assertEqual(active,1)
            active -= 1
            return "ok"
        with patch.object(routing,"_connector_for_client",AsyncMock(return_value=NS(id="pc"))), \
             patch.object(routing,"_dispatch",dispatch):
            await asyncio.gather(*(routing.route_tally_xml(self.client,"<ENVELOPE><HEADER><TALLYREQUEST>Export</TALLYREQUEST></HEADER></ENVELOPE>") for _ in range(3)))

    async def test_stale_heartbeat_does_not_probe(self):
        manager = TallyTunnelManager()
        manager.register("pc",object())
        self.assertFalse(manager.tally_alive("pc"))
        with patch("app.core.tally_tunnel.monotonic",return_value=0):
            manager.set_tally_alive("pc",True)
        with patch("app.core.tally_tunnel.monotonic",return_value=51), \
             patch.object(routing,"tunnel_manager",manager), \
             patch.object(routing,"_connector_for_client",AsyncMock(return_value=NS(id="pc"))):
            self.assertFalse(manager.tally_alive("pc"))
            self.assertEqual((await routing.discovery_health(self.client))["connector"],"stale")
            self.assertFalse(manager.has_pending_request("pc"))
