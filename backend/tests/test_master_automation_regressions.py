"""Cross-company regressions from the extraction and master workflow audit."""
import unittest
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree as ET

from app.services.ai_extraction_service import suggest_voucher_entries
from app.services.expense_selection import select_service_expense
from app.services.line_classification import canonical_unit, line_kind, physical_unit
from app.services.master_proposals import propose
from app.services.trading_details import StockLine, normalize_stock_items, stock_ledger_remainders
from app.api.v1.tally import _build_voucher_xml
from tests.test_linked_tally import voucher, MemoryStore, SimulatedTally
from app.services.linked_tally import run_workflow, LinkedPostingError


class MasterAutomationRegressions(unittest.IsolatedAsyncioTestCase):
    async def test_mixed_discounted_linked_workflow_recovers_without_duplicate_stock_or_invoice(self):
        for purchase in (False, True):
            v = voucher(purchase)
            data = self.invoice("Test Company", purchase)
            if purchase:
                data["line_items"][1]["ledger_name"] = "Service Charges"
            result = suggest_voucher_entries(data, "Test Company")
            v.stock_items = normalize_stock_items(result["stock_items"], result["voucher_type"])
            v.approved_entries = result["entries"]
            v.party_name = "External Supplier" if purchase else "External Customer"
            notes = v.receipt_notes if purchase else v.delivery_notes
            notes[:] = notes[:1]
            notes[0]["allocations"][0]["quantity"] = "1"
            store = MemoryStore()
            gateway = SimulatedTally(store)
            gateway.fail_at = 2  # Tally accepted the invoice but its response was lost.
            with self.assertRaises(ConnectionError):
                await run_workflow(v, "Test Company", gateway, store)
            result = await run_workflow(v, "Test Company", gateway, store)
            self.assertTrue(result["verified"])
            self.assertEqual(len(gateway.writes), 2)
            self.assertEqual(gateway.balance, 101 if purchase else 99)
            repeated = await run_workflow(v, "Test Company", gateway, store)
            self.assertTrue(repeated["verified"])
            self.assertEqual(len(gateway.writes), 2)
            v.approved_entries[-1]["amount"] += 1
            with self.assertRaises(LinkedPostingError):
                await run_workflow(v, "Test Company", gateway, store)

    def test_master_changes_do_not_close_configured_public_signup(self):
        from app.services import signup
        with patch.object(signup.settings, "SIGNUP_ENABLED", True), \
                patch.object(signup.settings, "SIGNUP_TURNSTILE_SECRET", "test"), \
                patch.object(signup.settings, "SIGNUP_HOSTNAME", "example.test"), \
                patch.object(signup, "email_ready", return_value=True):
            self.assertIsNone(signup.enabled())
            suggest_voucher_entries(self.invoice(), "Company One")
            self.assertTrue(signup.settings.SIGNUP_ENABLED)
            self.assertIsNone(signup.enabled())

    def invoice(self, name="Company One", purchase=False):
        return dict(document_type="purchase_invoice" if purchase else "sales_invoice",
            invoice_subtype="item_invoice", expense_type="service", vat_rate=5,
            vendor_name="External Supplier" if purchase else name, buyer_name=name if purchase else "External Customer",
            subtotal=350, total_amount=367.5, vat_amount=17.5,
            line_items=[dict(description="Repair kit", quantity=1, unit="Set", unit_price=160,
                             discount_amount=10, amount=150),
                        dict(description="Installation labour", quantity=1, unit="Job", unit_price=200, amount=200)])

    def test_mixed_discounted_invoices_reconcile_through_xml_across_companies(self):
        for name, unit in (("Company One", "Set"), ("Company Two", "Pack"), ("Company Three", "Ream"),
                           ("Company Four", "Metre"), ("Company Five", "Ltr")):
            for purchase in (False, True):
                with self.subTest(company=name, unit=unit, purchase=purchase):
                    data = self.invoice(name, purchase)
                    data["line_items"][0]["unit"] = unit
                    if purchase:
                        data["line_items"][1]["ledger_name"] = "Service Charges"
                    result = suggest_voucher_entries(data, name)
                    self.assertFalse(result.get("needs_review"))
                    self.assertEqual(len(result["stock_items"]), 1)
                    self.assertEqual(data["line_items"][0]["unit_price"], 160)
                    self.assertEqual(data["line_items"][0]["discount_amount"], 10)
                    stock = StockLine.model_validate(normalize_stock_items(result["stock_items"], result["voucher_type"])[0])
                    self.assertEqual(stock.unit_price, Decimal(150))
                    self.assertEqual(sum(Decimal(str(e["amount"])) * (1 if e["is_debit"] else -1) for e in result["entries"]), 0)
                    xml = ET.fromstring(_build_voucher_xml(name, result["voucher_type"], date(2026, 5, 9), "",
                        result["entries"], stock_items=[stock.model_dump(mode="json")], invoice_subtype="item_invoice"))
                    voucher = xml.find(".//VOUCHER")
                    direct = voucher.findall("LEDGERENTRIES.LIST")
                    allocation = voucher.findall("ALLINVENTORYENTRIES.LIST/ACCOUNTINGALLOCATIONS.LIST")
                    self.assertEqual(len(voucher.findall("ALLINVENTORYENTRIES.LIST")), 1)
                    self.assertEqual(sum(Decimal(e.findtext("AMOUNT")) for e in direct + allocation), 0)
                    ledger = "Service Charges" if purchase else "Sales Account"
                    residual = sum(abs(Decimal(e.findtext("AMOUNT"))) for e in direct if e.findtext("LEDGERNAME") == ledger)
                    self.assertEqual(residual, 200)

    def test_unit_aliases_and_product_names_do_not_create_service_stock(self):
        for unit in ("sets", "packs", "reams", "metres", "kilograms", "litres"):
            self.assertTrue(physical_unit(unit))
            self.assertEqual(canonical_unit(canonical_unit(unit)), canonical_unit(unit))
        for unit in ("Job", "Month", "Hour", "visit"):
            self.assertFalse(physical_unit(unit))
            self.assertEqual(line_kind(dict(description="Work", unit=unit)), "service")
        self.assertEqual(line_kind(dict(description="Service kit", unit="Set")), "stock")
        self.assertEqual(line_kind(dict(description="Vehicle service labour", unit="Pcs")), "service")
        self.assertEqual(line_kind(dict(description="Diagnostic tool - workshop asset", unit="Pcs")), "asset")
        self.assertEqual(line_kind(dict(description="Laptop", unit="Pcs")), "stock")

    def test_unknown_line_is_reviewed_instead_of_silently_allocated(self):
        data = self.invoice()
        data["line_items"][1] = dict(description="Unclear charge", quantity=1, unit="Unclear", amount=200)
        result = suggest_voucher_entries(data, "Company One")
        self.assertTrue(result["needs_review"])
        self.assertFalse(result["entries"])

    def test_discount_must_reconcile_and_never_changes_the_source(self):
        raw = dict(name="Part", quantity=1, unit_price=160, per="Set", amount=150, discount_amount=10)
        self.assertEqual(StockLine.model_validate(normalize_stock_items([raw], "Sales")[0]).unit_price, 150)
        self.assertEqual(raw["unit_price"], 160)
        for invalid in (-1, 11, "NaN"):
            with self.assertRaises(ValueError):
                normalize_stock_items([{**raw, "discount_amount": invalid}], "Sales")

    def test_stock_allocations_cannot_consume_another_cost_centre_or_bill(self):
        stock = [dict(name="Part", amount=150, ledger_name="Sales Account", cost_centre="Workshop")]
        entry = dict(ledger_name="Sales Account", is_debit=False, amount=350, cost_centre="Workshop")
        self.assertEqual(stock_ledger_remainders([entry], stock, "Sales")[0]["amount"], "200")
        for changes in ({"cost_centre": "Other"}, {"is_debit": True}, {"bill_ref": "Bill"}, {"amount": 149}):
            with self.assertRaises(ValueError):
                stock_ledger_remainders([{**entry, **changes}], stock, "Sales")

    def test_proposals_exclude_labour_assets_and_use_company_categories(self):
        for index in range(5):
            own, group = f"Company {index}", f"Company category {index}"
            client = NS(id=f"client-{index}", name=own, tally_company=own, trn="100000000000001", tally_inventory_mappings={})
            data = self.invoice(own, True)
            data.update(source_text=f"External Supplier\nTRN: 100000000000002\nBill to: {own}\nTRN: 100000000000001",
                inventory_categories=[dict(description="Repair kit", group=group, confidence="high")])
            data["line_items"].append(dict(description="Diagnostic tool - workshop asset", unit="Pcs", quantity=1, amount=500))
            doc = NS(id=f"doc-{index}", client_id=f"client-{index}", file_name="source.pdf", declared_side="supplier_invoice",
                     document_type="purchase_invoice", confidence_score=.96, extracted_data=data)
            catalog = dict(company_guid=f"guid-{index}", units=[], unit_precision={}, stock_items=[], stock_groups=["Primary"])
            self.assertFalse(propose(client, catalog, {}, {}, [], [doc], [], [])["items"][0]["selected"])
            from app.services.document_intelligence import assess
            printed = "Repair kit 1 Set 160 10 150"
            data["source_text"] += "\n" + printed
            data["intelligence"] = assess(data, {}, [
                dict(page=1, text=line) for line in data["source_text"].splitlines()
            ])
            result = propose(client, catalog, {}, {}, [], [doc], [], [])
            self.assertEqual([r["name"] for r in result["items"]], ["Repair kit"])
            self.assertEqual(result["items"][0]["parent_group"], group)
            self.assertTrue(result["items"][0]["selected"])
            self.assertIn("Equipment", {r["name"] for r in result["ledgers"]})
            self.assertIn("Service Charges", {r["name"] for r in result["ledgers"]})

    async def test_mixed_purchase_selects_existing_expense_without_losing_goods(self):
        data = self.invoice(purchase=True)
        company = ET.fromstring("<COMPANY><GUID>guid</GUID></COMPANY>")
        ledger = ET.fromstring('<LEDGER NAME="Workshop Service Charges"><PARENT>Indirect Expenses</PARENT></LEDGER>')
        gateway = NS(object=AsyncMock(return_value=company), collection=AsyncMock(return_value=[ledger]))
        db = NS(execute=AsyncMock(return_value=NS(scalars=lambda: NS(all=lambda: []))), add=lambda r: None, flush=AsyncMock())
        client = NS(id="c", tenant_id="t", tally_company="Company One", tally_setup={"company_guid": "guid"})
        with patch("app.services.expense_selection.TallyGateway", return_value=gateway):
            chosen = await select_service_expense(db, client, data)
        self.assertEqual(chosen["line_items"][1]["ledger_name"], "Workshop Service Charges")
        result = suggest_voucher_entries(chosen, "Company One")
        self.assertEqual(len(result["stock_items"]), 1)
        self.assertTrue(any(e["ledger_name"] == "Workshop Service Charges" for e in result["entries"]))
        self.assertNotIn("ledger_name", data["line_items"][1])
