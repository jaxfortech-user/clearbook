import unittest
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from xml.etree import ElementTree as ET
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from app.api.v1.parties import document_party_draft, document_for_party, create_document_party, DocumentPartyCreate, PartyInput
from app.api.v1.tally import _build_voucher_xml, _dispatch_payload
from app.services.trading_details import TradingDetails, linked_note_plan, normalize_receipt_notes, verify_dispatch_readback, validate_note_direction


class DocumentPartyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = SimpleNamespace(id="client", tenant_id="tenant", name="Our LLC", tally_company="Our LLC", trn="100000000000001")
        self.doc = SimpleNamespace(id="doc", client_id="client", tenant_id="tenant", status="extracted", declared_side="supplier_invoice",
            extracted_data={"vendor_name": "Supplier LLC", "vendor_address": "Street", "vendor_trn": "100000000000002", "buyer_name": "Our LLC", "source_text": "Supplier LLC\nTRN: 100000000000002\nBill To\nOur LLC\nTRN: 100000000000001"})
        self.user = SimpleNamespace(role="ca_staff", tenant_id="tenant", email="maker@example.invalid")

    def test_correct_counterparty_and_no_invented_address_details(self):
        result = document_party_draft(self.doc, self.client)
        self.assertEqual(result["draft"]["name"], "Supplier LLC")
        self.assertEqual(result["draft"]["kind"], "supplier")
        self.assertEqual(result["draft"]["country"], "")
        self.assertIn("city", result["missing_fields"])
        self.doc.declared_side = "our_sales_invoice"
        with self.assertRaises(HTTPException): document_party_draft(self.doc, self.client)

    def test_side_and_corrected_extraction_invalidate_review(self):
        first = document_party_draft(self.doc, self.client)["source_hash"]
        self.doc.extracted_data["vendor_address"] = "Corrected street"
        second = document_party_draft(self.doc, self.client)["source_hash"]
        self.assertNotEqual(first, second)
        self.doc.declared_side = "supplier_credit_note"
        self.assertNotEqual(second, document_party_draft(self.doc, self.client)["source_hash"])

    async def test_document_lookup_enforces_client_and_tenant(self):
        result = MagicMock(); result.scalar_one_or_none.return_value = None
        db = SimpleNamespace(execute=AsyncMock(return_value=result))
        with patch("app.api.v1.parties.client_for", new=AsyncMock(return_value=self.client)):
            with self.assertRaises(HTTPException) as error:
                await document_for_party(db, self.user, "client", "foreign-doc", lock=True)
        self.assertEqual(error.exception.status_code, 404)
        query = db.execute.await_args.args[0]
        self.assertEqual(set(query.compile().params.values()), {"foreign-doc", "client", "tenant"})
        self.assertIn("FOR UPDATE", str(query))

    def body(self, **changes):
        data = {"expected_source_hash": document_party_draft(self.doc, self.client)["source_hash"], "reviewed": True,
                "party": PartyInput(name="Supplier LLC", kind="supplier", address="Reviewed street", city="Dubai")}
        return DocumentPartyCreate(**{**data, **changes})

    async def test_stale_review_does_not_write(self):
        db = SimpleNamespace(add=MagicMock(), commit=AsyncMock())
        body = self.body(expected_source_hash="0" * 64)
        with patch("app.api.v1.parties.document_for_party", new=AsyncMock(return_value=(self.client, self.doc))):
            with self.assertRaises(HTTPException) as error:
                await create_document_party("client", "doc", body, db, self.user)
        self.assertEqual(error.exception.status_code, 409)
        db.add.assert_not_called(); db.commit.assert_not_awaited()

    async def test_duplicate_creation_rolls_back(self):
        result = MagicMock(); result.scalar_one_or_none.return_value = None
        db = SimpleNamespace(execute=AsyncMock(return_value=result), add=MagicMock(), flush=AsyncMock(side_effect=IntegrityError("insert", {}, Exception())), rollback=AsyncMock(), commit=AsyncMock())
        with patch("app.api.v1.parties.document_for_party", new=AsyncMock(return_value=(self.client, self.doc))), patch("app.api.v1.parties.ensure_unique", new=AsyncMock()):
            with self.assertRaises(HTTPException) as error:
                await create_document_party("client", "doc", self.body(), db, self.user)
        self.assertEqual(error.exception.status_code, 409)
        db.rollback.assert_awaited_once(); db.commit.assert_not_awaited()

    async def test_reviewed_fields_and_provenance_are_audited_without_tally_write(self):
        result = MagicMock(); result.scalar_one_or_none.return_value = None
        def assign_id():
            db.add.call_args.args[0].id = "new-party"
        db = SimpleNamespace(execute=AsyncMock(return_value=result), add=MagicMock(), flush=AsyncMock(side_effect=assign_id), commit=AsyncMock())
        with patch("app.api.v1.parties.document_for_party", new=AsyncMock(return_value=(self.client, self.doc))), patch("app.api.v1.parties.ensure_unique", new=AsyncMock()), patch("app.api.v1.parties.log", new=AsyncMock()) as audit, patch("app.api.v1.parties.route_tally_xml", new=AsyncMock()) as tally:
            await create_document_party("client", "doc", self.body(), db, self.user)
        p = db.add.call_args.args[0]
        self.assertEqual(p.source_document_id, "doc")
        self.assertEqual(p.address, "Reviewed street")
        self.assertEqual(audit.await_args.kwargs["details"]["extracted_draft"]["address"], "Street")
        tally.assert_not_awaited(); db.commit.assert_awaited_once()


class LogisticsTests(unittest.TestCase):
    def details(self, **changes):
        data = {"invoice_subtype": "item_invoice", "logistics_mode": "linked_notes",
            "stock_items": [{"name": "Item", "quantity": "3", "unit_price": "10", "per": "Pcs", "amount": "30", "ledger_name": "Sales"}],
            "delivery_notes": [{"delivery_note_no": f"DN-{i}", "date": f"2026-04-{i:02d}", "motor_vehicle_no": f"CAR-{i}",
                "consignee_name": f"Consignee {i}", "allocations": [{"stock_line_index": 0, "quantity": "1", "godown": "Main Location", "batch": "Primary Batch"}]} for i in (1, 2, 3)]}
        return TradingDetails.model_validate({**data, **changes})

    def test_three_separate_movements_have_stable_distinct_tracking_and_correct_amounts(self):
        details = self.details()
        plan = linked_note_plan("invoice-1", details)
        self.assertEqual(plan, linked_note_plan("invoice-1", details))
        self.assertEqual(len({n["tracking_number"] for n in plan}), 3)
        self.assertEqual([n["details"]["motor_vehicle_no"] for n in plan], ["CAR-1", "CAR-2", "CAR-3"])
        self.assertEqual(sum(Decimal(n["items"][0]["amount"]) for n in plan), Decimal("30"))
        self.assertNotEqual(plan[0]["remote_id"], linked_note_plan("another-invoice", details)[0]["remote_id"])

    def test_under_over_or_missing_allocation_is_rejected(self):
        for quantity in ("0.5", "2"):
            data = self.details().model_dump(mode="json")
            data["delivery_notes"][0]["allocations"][0]["quantity"] = quantity
            with self.assertRaises(ValidationError): TradingDetails.model_validate(data)
        data = self.details().model_dump(mode="json")
        data["delivery_notes"][0]["allocations"][0]["stock_line_index"] = 4
        with self.assertRaises(ValidationError): TradingDetails.model_validate(data)

    def test_purchase_receipt_fields_and_legacy_conversion(self):
        notes = normalize_receipt_notes([{"delivery_note_no": "GRN-1", "date": "2026-04-01", "bill_of_lading_date": "2026-03-30", "carrier_name": "Carrier", "consignee_country": "UAE"}])
        details = TradingDetails(invoice_subtype="accounting_invoice", receipt_notes=notes)
        validate_note_direction(details, "Purchase")
        self.assertEqual(details.receipt_notes[0].bill_of_lading_date, date(2026, 3, 30))
        with self.assertRaises(ValueError): validate_note_direction(details, "Sales")
        self.assertNotIn("delivery_note_no", notes[0])

    def test_conflicting_or_unmapped_native_headers_never_silently_export(self):
        notes = [{"delivery_note_no": "DN1", "date": "2026-04-01", "motor_vehicle_no": "CAR1"}, {"delivery_note_no": "DN2", "date": "2026-04-02", "motor_vehicle_no": "CAR2"}]
        with self.assertRaises(ValueError): _dispatch_payload(notes)
        with self.assertRaises(ValueError): _dispatch_payload([{**notes[0], "consignee_name": "Another consignee"}])

    def test_receipt_native_reference_readback_detects_changed_transport(self):
        notes = [{"receipt_note_no": "GRN-1", "date": "2026-04-01", "dispatch_doc_no": "DOC-1", "destination": "Dubai"}]
        raw = _build_voucher_xml("Test", "Purchase", date(2026, 4, 1), "Receipt", [], dispatch=_dispatch_payload(receipt_notes=notes))
        node = ET.fromstring(raw).find(".//VOUCHER")
        self.assertTrue(verify_dispatch_readback(node, receipt_notes=notes))
        node.find("BASICSHIPDOCUMENTNO").text = "Wrong document"
        self.assertFalse(verify_dispatch_readback(node, receipt_notes=notes))

    def test_linked_posting_without_persisted_claim_sends_no_xml(self):
        from app.api.v1.vouchers import _post_to_tally_sync
        import asyncio
        with patch("app.core.tally_routing.route_tally_xml", new=AsyncMock()) as tally:
            result = asyncio.run(_post_to_tally_sync(SimpleNamespace(logistics_mode="linked_notes"), "Test", "localhost", 9000))
        self.assertFalse(result["success"])
        self.assertIn("persisted posting claim",result["error"])
        tally.assert_not_awaited()


class ReleaseReadinessTests(unittest.IsolatedAsyncioTestCase):
    async def test_current_schema_is_ready_and_old_schema_is_rejected(self):
        from app.core.health import readiness
        from alembic.config import Config
        from alembic.script import ScriptDirectory
        from pathlib import Path
        head = ScriptDirectory.from_config(Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))).get_current_head()
        for revision, ready in ((head, True), ("022_document_parties_receipts", False)):
            result = MagicMock(); result.scalars.return_value.all.return_value = [revision]
            db = AsyncMock(); db.execute.return_value = result
            context = MagicMock(); context.__aenter__ = AsyncMock(return_value=db); context.__aexit__ = AsyncMock(return_value=False)
            with patch("app.core.health.AsyncSessionLocal", return_value=context):
                if ready:
                    self.assertEqual((await readiness())["database_revision"], revision)
                else:
                    with self.assertRaises(HTTPException) as error:
                        await readiness()
                    self.assertEqual(error.exception.status_code, 503)


if __name__ == "__main__":
    unittest.main()
