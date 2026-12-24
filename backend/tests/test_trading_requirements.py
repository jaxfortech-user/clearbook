"""Contract checks for requirements that must never rely on visual review alone."""
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from datetime import date
from types import SimpleNamespace
from xml.etree import ElementTree as ET
from pydantic import ValidationError
from app.services.trading_details import TradingDetails, normalize_delivery_notes, normalize_stock_items, verify_stock_readback
from app.api.v1.parties import PartyInput, party_xml
from app.api.v1.tally import _build_voucher_xml, _dispatch_payload


class TradingRequirementsTests(unittest.TestCase):
    def stock(self, **changes):
        return dict(name="Steel & bolts", quantity="1.125", unit_price="8", per="Kg", amount="9.00", ledger_name="Purchase Account", cost_centre="Operations", **changes)

    def test_invalid_quantity_amount_and_mode_are_rejected(self):
        for data in [dict(invoice_subtype="item_invoice", stock_items=[]), dict(invoice_subtype="as_voucher", stock_items=[self.stock()]), dict(invoice_subtype="item_invoice", stock_items=[{**self.stock(), "amount": "99"}])]:
            with self.assertRaises(ValidationError):
                TradingDetails.model_validate(data)

    def test_duplicate_delivery_number_is_rejected(self):
        with self.assertRaises(ValidationError):
            TradingDetails(invoice_subtype="accounting_invoice", delivery_notes=[dict(delivery_note_no="DN1", date="2026-04-03"), dict(delivery_note_no="dn1", date="2026-04-09")])

    def test_legacy_delivery_alias_preserves_transport(self):
        self.assertEqual(normalize_delivery_notes([{"number": "DN1", "date": "2026-04-03", "carrier_name": "A & B"}])[0], {"delivery_note_no": "DN1", "date": "2026-04-03", "carrier_name": "A & B"})

    def test_legacy_extracted_stock_lines_normalize_for_linked_tally(self):
        rows = normalize_stock_items([{"name": "PVC pressure pipe 25 mm", "quantity": 100,
                                       "unit_price": 13, "unit": "Metre", "amount": 1300,
                                       "vat_rate": 5}], "sales")
        details = TradingDetails.model_validate({"invoice_subtype": "item_invoice", "stock_items": rows})
        self.assertEqual(details.stock_items[0].per, "Metre")
        self.assertEqual(details.stock_items[0].ledger_name, "Sales Account")
        self.assertNotIn("unit", rows[0])
        self.assertNotIn("vat_rate", rows[0])

    def test_party_validation_and_xml_escaping(self):
        with self.assertRaises(ValidationError):
            PartyInput(name="X", kind="supplier", address="A", city="Dubai", trn="123")
        p = SimpleNamespace(**PartyInput(name='A & "B"', kind="supplier", address="Road <1>", city="Dubai").model_dump())
        ledger = ET.fromstring(party_xml(p, "Test & Co", "Create")).find(".//LEDGER")
        self.assertEqual(ledger.get("NAME"), p.name)
        self.assertEqual(ledger.findtext("ISBILLWISEON"), "Yes")

    def test_three_dated_deliveries_survive_xml(self):
        notes = [dict(delivery_note_no=f"DN-{n}", date=d, destination="Dubai") for n, d in enumerate(["2026-04-03", "2026-04-09", "2026-04-17"], 1)]
        raw = _build_voucher_xml("Test", "Sales", date(2026, 4, 17), "Delivery test", [dict(ledger_name="Sales", amount=9, is_debit=False), dict(ledger_name="Customer", amount=9, is_debit=True)], invoice_subtype="accounting_invoice", dispatch=_dispatch_payload(notes))
        root = ET.fromstring(raw)
        rows = root.findall(".//BASICSHIPDELIVERYNOTE.LIST")
        self.assertEqual([(r.findtext("BASICSHIPDELIVERYNOTE"), r.findtext("BASICSHIPPINGDATE")) for r in rows], [(n["delivery_note_no"], n["date"].replace("-", "")) for n in notes])

    def test_modes_and_precision(self):
        for mode in ("accounting_invoice", "as_voucher", "item_invoice"):
            raw = _build_voucher_xml("Test", "Purchase", date(2026, 4, 15), "", [dict(ledger_name="Purchase Account", amount=9, is_debit=True, cost_centre="Operations"), dict(ledger_name="Supplier", amount=9, is_debit=False)], invoice_subtype=mode, stock_items=[self.stock()] if mode == "item_invoice" else [])
            root = ET.fromstring(raw)
            self.assertEqual(root.findtext(".//ISINVOICE") == "Yes", mode != "as_voucher")
            if mode == "item_invoice":
                self.assertEqual(root.findtext(".//BILLEDQTY"), "1.125000 Kg")
                self.assertEqual(root.findtext(".//ACCOUNTINGALLOCATIONS.LIST/LEDGERNAME"), "Purchase Account")

    def test_readback_rejects_wrong_stock_cost_centre_and_quantity(self):
        item = self.stock()
        root = ET.fromstring(_build_voucher_xml("Test", "Purchase", date(2026, 4, 15), "", [dict(ledger_name="Purchase Account", amount=9, is_debit=True, cost_centre="Operations"), dict(ledger_name="Supplier", amount=9, is_debit=False)], invoice_subtype="item_invoice", stock_items=[item]))
        self.assertTrue(verify_stock_readback(root, [item]))
        cc = root.find(".//ALLINVENTORYENTRIES.LIST//COSTCENTREALLOCATIONS.LIST/NAME")
        cc.text = "Wrong department"
        self.assertFalse(verify_stock_readback(root, [item]))

        cc.text = "Operations"
        root.find(".//BILLEDQTY").text = "1.12 Kg"
        self.assertFalse(verify_stock_readback(root, [item]))

    def test_distinct_bill_and_cost_centre_allocations_are_not_collapsed(self):
        entries = [dict(ledger_name="Service Charges", amount=10, is_debit=True, cost_centre="A"), dict(ledger_name="Service Charges", amount=20, is_debit=True, cost_centre="B"), dict(ledger_name="Supplier", amount=10, is_debit=False, bill_ref="INV1"), dict(ledger_name="Supplier", amount=20, is_debit=False, bill_ref="INV2")]
        root = ET.fromstring(_build_voucher_xml("Test", "Purchase", date(2026, 4, 15), "", entries, invoice_subtype="accounting_invoice"))
        self.assertEqual(len(root.findall(".//LEDGERENTRIES.LIST")), 4)
        self.assertEqual(root.findall(".//ALLLEDGERENTRIES.LIST"), [])
        self.assertEqual({n.text for n in root.findall(".//BILLALLOCATIONS.LIST/NAME")}, {"INV1", "INV2"})
        self.assertEqual({n.text for n in root.findall(".//COSTCENTREALLOCATIONS.LIST/NAME")}, {"A", "B"})


class ReadbackIdentityTests(unittest.IsolatedAsyncioTestCase):
    async def test_unrelated_voucher_with_no_remote_id_cannot_verify(self):
        from app.api.v1.vouchers import _verify_tally_voucher
        response = "<ENVELOPE><VOUCHER><DATE>20260415</DATE><NARRATION>same text</NARRATION></VOUCHER></ENVELOPE>"
        with patch("app.core.tally_routing.route_tally_xml", new=AsyncMock(return_value=response)):
            result = await _verify_tally_voucher(SimpleNamespace(), "Test", "our-stable-id", date(2026, 4, 15), narration="same text")
        self.assertFalse(result["verified"])
        self.assertIn("remote ID", result["reason"])

    async def test_import_collision_rolls_back_the_entire_batch(self):
        from fastapi import HTTPException
        from sqlalchemy.exc import IntegrityError
        from app.api.v1.parties import commit_import, ImportRows
        db = SimpleNamespace(add=MagicMock(), flush=AsyncMock(side_effect=IntegrityError("insert", {}, Exception("duplicate"))), rollback=AsyncMock(), commit=AsyncMock())
        rows = ImportRows(rows=[PartyInput(name="A", kind="supplier", address="Street", city="Dubai"), PartyInput(name="B", kind="customer", address="Street", city="Dubai")])
        with patch("app.api.v1.parties.client_for", new=AsyncMock(return_value=SimpleNamespace(tenant_id="tenant"))), patch("app.api.v1.parties.ensure_unique", new=AsyncMock()):
            with self.assertRaises(HTTPException) as caught:
                await commit_import("client", rows, db, SimpleNamespace(email="maker@example.invalid"))
        self.assertEqual(caught.exception.status_code, 409)
        db.rollback.assert_awaited_once()
        db.commit.assert_not_awaited()

    async def test_party_client_lookup_is_tenant_scoped(self):
        from fastapi import HTTPException
        from app.api.v1.parties import client_for
        result = MagicMock()
        result.scalar_one_or_none.return_value = None
        db = SimpleNamespace(execute=AsyncMock(return_value=result))
        with self.assertRaises(HTTPException) as caught:
            await client_for(db, SimpleNamespace(role="ca_staff", tenant_id="our-tenant"), "foreign-client")
        self.assertEqual(caught.exception.status_code, 404)
        query = db.execute.await_args.args[0]
        self.assertIn("our-tenant", query.compile().params.values())


if __name__ == "__main__":
    unittest.main()
