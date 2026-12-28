import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch
from xml.etree import ElementTree as ET

from fastapi import HTTPException

from app.api.v1 import company_setup as api
from app.services import master_proposals as service
from app.services.ledger_import import parse_chart


class GeneratedMastersTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.user = NS(role="ca_admin", email="test@example.org")
        self.client = NS(id="one", tenant_id="tenant", name="Example", tally_company="Example",
                         tally_setup={"company_guid": "g"}, tally_inventory_mappings={}, trn="100000000000001")
        self.catalog = dict(company="Example", company_guid="g", units=["Pcs"], unit_precision={"Pcs": 0},
                            stock_groups=["Primary"], stock_items=[])
        self.nodes = {"cash": ET.fromstring('<LEDGER NAME="Cash"><PARENT>Cash-in-Hand</PARENT></LEDGER>')}
        self.db = NS(execute=AsyncMock(), commit=AsyncMock(), add=MagicMock())
        result = MagicMock()
        result.scalars.return_value.all.return_value = []
        result.scalar_one_or_none.return_value = None
        self.db.execute.return_value = result
        self.enterContext(patch.object(api, "scoped_client", AsyncMock(return_value=self.client)))
        self.inventory = self.enterContext(patch.object(service.TallyGateway, "inventory_masters",
                                                       AsyncMock(return_value=self.catalog)))
        self.enterContext(patch.object(service.chart, "live", AsyncMock(return_value=self.nodes)))
        self.enterContext(patch.object(service, "requirements", AsyncMock(return_value=[])))

    def propose(self, **kwargs):
        inputs = dict(saved={}, parties=[], documents=[], banks=[], pending=[])
        inputs.update(kwargs)
        return service.propose(self.client, self.catalog, self.nodes, **inputs)

    def invoice(self, unit="pcs"):
        return NS(id="doc", client_id="one", file_name="Invoice.pdf", declared_side="our_sales_invoice",
                  document_type="sales_invoice", extracted_data=dict(invoice_subtype="item_invoice",
                  source_text="Example\nTRN: 100000000000001\nBill to: Lemon LLC\nTRN: 100000000000002",
                  line_items=[dict(description="Paper", per=unit, quantity=2)]))

    async def test_read_only_starters_and_scope(self):
        result = await api.generate_masters("one", self.db, self.user)
        rows = {r["name"]: r for r in result["ledgers"]}
        self.assertEqual(rows["Cash"]["action"], "Verify")
        self.assertEqual(rows[""]["group"], "Bank Accounts")
        for name in ("Owner Capital", "Sales Account", "Purchase Account", "Input VAT 5%", "Output VAT 5%",
                     "Advertising Expense", "Accumulated Depreciation", "Office Equipment", "Accrued Utilities",
                     "Provision for Doubtful Debts"):
            self.assertFalse(rows[name]["selected"])
            parse_chart(f"Ledger name,Group,Opening AED,Bill-wise\n{name},{rows[name]['group']},0,No")
        for call in self.db.execute.await_args_list:
            params = call.args[0].compile().params.values()
            self.assertIn("one", params)
            self.assertIn("tenant", params)
        self.db.commit.assert_not_awaited()
        self.db.add.assert_not_called()

    def test_invoice_dedup_and_unit_conflict(self):
        result = self.propose(documents=[self.invoice(), self.invoice()], banks=["Bank - 123"])
        self.assertEqual(len(result["parties"]), 1)
        self.assertEqual(result["parties"][0]["data"]["name"], "Lemon LLC")
        self.assertEqual(result["items"][0]["unit"], "Pcs")
        self.assertEqual([r["name"] for r in result["ledgers"] if r["group"] == "Bank Accounts"], ["Bank - 123"])
        result = self.propose(documents=[self.invoice(), self.invoice("Box")])
        self.assertFalse(result["items"])
        self.assertTrue(result["warnings"])

    def test_wrong_invoice_side_no_party_or_stock(self):
        doc = self.invoice()
        doc.declared_side = "supplier_invoice"
        result = self.propose(documents=[doc])
        self.assertFalse(result["parties"] or result["items"])
        self.assertTrue(result["warnings"])

    def test_stored_invoice_resolves_from_source_without_a_declaration(self):
        doc = self.invoice()
        doc.declared_side = None
        doc.confidence_score = .96
        doc.extracted_data.update(document_type="sales_invoice",
            invoice_direction_review="Previously unresolved",
            source_text=("From / Issuer\nTo / Recipient\nExample\nTRN 100000000000001\n"
                         "Lemon LLC\nOffice 4, Dubai\nDubai, UAE\nTRN 100000000000002"))
        result = self.propose(documents=[doc])
        self.assertEqual(result["parties"][0]["data"]["name"], "Lemon LLC")
        self.assertEqual(result["items"][0]["name"], "Paper")
        self.assertIsNone(doc.declared_side)
        self.assertIn("invoice_direction_review", doc.extracted_data)
        doc.extracted_data["source_evidence_review"] = "Unreadable source"
        held = self.propose(documents=[doc])
        self.assertFalse(held["parties"] or held["items"])

    def add_printed_evidence(self, doc):
        data = doc.extracted_data
        line = data["line_items"][0]
        printed = f"{line['description']} {line['quantity']} {line.get('unit') or line.get('per')}"
        data["source_text"] += "\n" + printed
        fields = data.setdefault("intelligence", {}).setdefault("fields", [])
        for name, text in (("buyer_name", "Bill to: Lemon LLC"), ("buyer_trn", "TRN: 100000000000002"),
                           ("line_items.0.description", printed), ("line_items.0.quantity", printed),
                           ("line_items.0.unit" if line.get("unit") else "line_items.0.per", printed)):
            if text not in data["source_text"]:
                continue
            check = next((r for r in fields if r["field"] == name), None)
            if check is None:
                check = dict(field=name, strength=100)
                fields.append(check)
            if check["strength"] >= 85:
                if name.startswith("buyer_"):
                    check["value"] = text.split(": ", 1)[1]
                check["evidence"] = dict(page=1, text=text)

    def test_new_industry_and_conflicting_classification(self):
        doc = self.invoice("pieces")
        doc.confidence_score = .96
        line = doc.extracted_data["line_items"][0]
        line["description"] = "Optical prism"
        hints = [dict(description="Optical prism", group="Laboratory optics", confidence="high")]
        doc.extracted_data["inventory_categories"] = hints
        self.assertFalse(self.propose(documents=[doc])["items"][0]["selected"])
        self.add_printed_evidence(doc)
        row = self.propose(documents=[doc])["items"][0]
        self.assertEqual(row["parent_group"], "Laboratory optics")
        self.assertTrue(row["selected"])
        hints.append(dict(description="Optical prism", group="Art supplies", confidence="high"))
        self.assertFalse(self.propose(documents=[doc])["items"][0]["selected"])
        hints.clear()
        self.assertFalse(self.propose(documents=[doc])["items"][0]["selected"])

    def test_automatic_side_grouping_and_precision(self):
        doc = self.invoice("pieces")
        doc.declared_side = None
        doc.confidence_score = .96
        doc.extracted_data.update(verified_declared_side="our_sales_invoice",
            inventory_categories=[dict(description="Kraft mailer", group="Packaging", confidence="high")], line_items=[
            dict(description="Kraft mailer", per="pieces", quantity=2),
            dict(description="Cable", per="kilograms", quantity="1.25"),
            dict(description="Bolts", per="kg", quantity=1)])
        result = self.propose(documents=[doc])
        self.assertEqual(result["parties"][0]["data"]["kind"], "customer")
        self.assertIsNone(doc.declared_side)
        self.assertEqual(result["items"][0]["unit"], "Pcs")
        self.assertEqual(result["items"][0]["parent_group"], "Packaging")
        self.assertEqual([i["decimal_places"] for i in result["items"]], [0, 2, 2])
        self.assertLess(result["items"][1]["confidence"], result["items"][0]["confidence"])

    def test_trn_spelling_variants_are_blocked_in_documents_and_tally(self):
        first = self.invoice()
        second = self.invoice()
        second.id = "second"
        second.extracted_data["source_text"] = first.extracted_data["source_text"].replace("Lemon LLC", "Lemon L.L.C.")
        result = self.propose(documents=[first, second])
        self.assertTrue(all(p["conflict"] for p in result["parties"]))
        self.assertTrue(any("multiple names" in w for w in result["warnings"]))
        self.nodes["lemon trading"] = ET.fromstring('<LEDGER NAME="Lemon Trading"><PARENT>Sundry Debtors</PARENT><VATTINNUMBER>100000000000002</VATTINNUMBER></LEDGER>')
        result = self.propose(documents=[first])
        self.assertTrue(result["parties"][0]["conflict"])

    def test_multiple_document_evidence_and_incomplete_sources(self):
        a, b = self.invoice(), self.invoice()
        b.file_name = "Second.pdf"
        b.extracted_data["buyer_city"] = "Dubai"
        result = self.propose(documents=[a, b])
        self.assertEqual(len(result["parties"]), 1)
        self.assertEqual(result["parties"][0]["sources"], ["Invoice.pdf", "Second.pdf"])
        self.assertEqual(result["parties"][0]["data"]["city"], "Dubai")
        b.extracted_data["source_evidence_review"] = "Missing pages"
        self.assertFalse(self.propose(documents=[b])["parties"])

    def test_preselect_supported_masters_and_ignore_pending_score(self):
        doc = self.invoice("pieces")
        doc.confidence_score = .95
        data = doc.extracted_data
        data.update(buyer_address="Shop 4", buyer_city="Dubai", buyer_country="UAE",
                    vat_amount=5, vat_rate=5)
        data["source_text"] += "\nTerms: 30 days."
        data["line_items"][0]["description"] = "Corrugated carton small"
        data["inventory_categories"] = [dict(description="Corrugated carton small", group="Packaging", confidence="high")]
        pending = [dict(name="Corrugated carton small", unit="Pcs", status="missing")]
        self.add_printed_evidence(doc)
        result = self.propose(documents=[doc], pending=pending)
        self.assertTrue(result["parties"][0]["selected"])
        self.assertEqual(result["parties"][0]["data"]["credit_days"], 30)
        self.assertTrue(result["items"][0]["selected"])
        self.assertEqual(result["items"][0]["confidence"], 90)
        self.assertEqual({r["name"] for r in result["ledgers"] if r["selected"]},
                         {"Cash", "Sales Account"})
        self.assertFalse(next(r for r in result["ledgers"] if r["name"]=="Output VAT 5%")["selected"])
        self.assertTrue(any("Bank account pending" in w for w in result["warnings"]))
        self.assertFalse(self.propose(pending=pending)["items"][0]["selected"])
        doc.confidence_score = .70
        result = self.propose(documents=[doc])
        self.assertFalse(result["parties"][0]["selected"])
        self.assertFalse(result["items"][0]["selected"])
        self.assertEqual([r["name"] for r in result["ledgers"] if r["selected"]], ["Cash"])

    def test_unrelated_line_amount_warning_does_not_hold_verified_party_or_item(self):
        doc = self.invoice("pieces")
        doc.confidence_score = .95
        data = doc.extracted_data
        data.update(buyer_address="Shop 4", buyer_city="Dubai", buyer_country="UAE")
        data["line_items"][0]["description"] = "Corrugated carton small"
        data["inventory_categories"] = [dict(description="Corrugated carton small", group="Packaging", confidence="high")]
        data["intelligence"] = dict(fields=[
            dict(field="buyer_name", strength=100),
            dict(field="buyer_trn", strength=100),
            dict(field="line_items.0.description", strength=100),
            dict(field="line_items.0.quantity", strength=100),
            dict(field="line_items.0.unit_price", strength=100),
            dict(field="line_items.0.amount", strength=0, reason="No exact source match"),
        ], issues=["line_items.0.amount: No exact source match"])

        self.add_printed_evidence(doc)
        result = self.propose(documents=[doc])

        self.assertTrue(result["parties"][0]["selected"])
        self.assertTrue(result["items"][0]["selected"])
        self.assertTrue(next(row for row in result["ledgers"] if row["name"] == "Sales Account")["selected"])
        self.assertTrue(any("Review source field checks" in warning for warning in result["warnings"]))

    def test_unresolved_line_description_holds_only_line_dependent_masters(self):
        doc = self.invoice("pieces")
        doc.confidence_score = .95
        data = doc.extracted_data
        data.update(buyer_address="Shop 4", buyer_city="Dubai", buyer_country="UAE")
        data["line_items"][0]["description"] = "Corrugated carton small"
        data["inventory_categories"] = [dict(description="Corrugated carton small", group="Packaging", confidence="high")]
        data["intelligence"] = dict(fields=[
            dict(field="buyer_name", strength=100),
            dict(field="buyer_trn", strength=100),
            dict(field="line_items.0.description", strength=0, reason="No exact source match"),
            dict(field="line_items.0.quantity", strength=100),
            dict(field="line_items.0.unit_price", strength=100),
        ], issues=["line_items.0.description: No exact source match"])

        self.add_printed_evidence(doc)
        result = self.propose(documents=[doc])

        self.assertTrue(result["parties"][0]["selected"])
        self.assertFalse(result["items"][0]["selected"])
        self.assertFalse(next(row for row in result["ledgers"] if row["name"] == "Sales Account")["selected"])

    def test_conflicting_terms_and_unknown_or_batch_units_are_not_selected(self):
        docs = [self.invoice() for _ in range(2)]
        for index, doc in enumerate(docs):
            doc.confidence_score = 98
            doc.extracted_data["source_text"] += f"\nTerms: {30 + index} days"
            doc.extracted_data.update(buyer_address="Shop 4", buyer_city="Dubai", buyer_country="UAE",
                line_items=[dict(description="Mailer", unit="Job", quantity=1),
                            dict(description="Gift box", unit="Pcs", quantity=2, batch="A"),
                            dict(description="Carton", unit="Pcs", quantity="0")])
        result = self.propose(documents=docs)
        self.assertFalse(result["parties"][0]["selected"])
        self.assertTrue(any("payment terms" in w for w in result["warnings"]))
        self.assertFalse(any(i["selected"] for i in result["items"]))

    def test_nonstock_equipment_and_one_freight_ledger(self):
        docs = [self.invoice() for _ in range(2)]
        for doc, label in zip(docs, ["Office Equipment", "Delivery Expense"]):
            doc.confidence_score = .96
            doc.declared_side = "supplier_invoice"
            doc.extracted_data.update(source_text="Supplier LLC\nTRN: 100000000000002\nBill to: Example\nTRN: 100000000000001",
                expense_type="goods" if label == "Office Equipment" else "service",
                line_items=[dict(description=label, unit="Job", quantity=1)])
            doc.file_name = label + ".pdf"
            doc.id = label
            self.add_printed_evidence(doc)
        name = "Freight & Delivery Expenses"
        result = self.propose(documents=docs, pending=[dict(name="Office Equipment", unit="Job", status="missing")],
                              saved={name.lower(): NS(tally_name=name, group="Indirect Expenses")})
        self.assertFalse(result["items"])
        ledgers = {r["name"]: r for r in result["ledgers"]}
        self.assertTrue(ledgers["Office Equipment"]["selected"])
        self.assertEqual(ledgers["Office Equipment"]["group"], "Fixed Assets")
        self.assertTrue(ledgers[name]["selected"])
        self.assertNotIn("Delivery Expense", ledgers)
        self.nodes["delivery expense"] = ET.fromstring('<LEDGER NAME="Delivery Expense"><PARENT>Indirect Expenses</PARENT></LEDGER>')
        result = self.propose(documents=docs)
        # Reuse the uniquely matching live expense account rather than
        # offering a duplicate under the default freight account name.
        ledgers = {r["name"]: r for r in result["ledgers"]}
        self.assertNotIn(name, ledgers)
        self.assertTrue(ledgers["Delivery Expense"]["selected"])

    def test_expense_and_bank_evidence_never_uses_supplier_bank(self):
        invoice = self.invoice()
        invoice.declared_side = "supplier_invoice"
        invoice.extracted_data.update(source_text="Supplier LLC\nTRN: 100000000000002\nBill to: Example\nTRN: 100000000000001",
            expense_type="service", bank_account="Supplier Bank", vat_rate=5,
            line_items=[dict(description="Warehouse rent")])
        bank = NS(declared_side="our_payment_voucher", document_type="payment_voucher",
                  file_name="Payment.pdf", extracted_data=dict(bank_account="Company Bank - 123"))
        rows = self.propose(documents=[invoice, bank])
        self.assertEqual(rows["parties"][0]["data"]["kind"], "supplier")
        self.assertFalse(rows["items"])
        ledgers = {r["name"]: r for r in rows["ledgers"]}
        self.assertNotIn("Supplier Bank", ledgers)
        self.assertEqual(ledgers["Company Bank - 123"]["source"], "Payment.pdf")
        self.assertEqual(ledgers["Warehouse Rent"]["source"], "Invoice.pdf")
        self.assertFalse(ledgers["Input VAT 5%"]["selected"])

    async def test_party_only_approval_pins_source_and_trn(self):
        proposal = self.propose(documents=[self.invoice()])
        proposal["generation_key"] = "a" * 64
        party = proposal["parties"][0]
        body = api.GeneratedSelection(generation_key=proposal["generation_key"], items=[],
            parties=[dict(party["data"], address="Office 1", city="Dubai", country="United Arab Emirates")])
        with patch.object(service, "generate", AsyncMock(return_value=(proposal, self.catalog, self.nodes, {}))), patch(
                "app.services.master_import.reserve_import", AsyncMock()) as reserve:
            plan = await api.generated_import("one", body, self.db, self.user)
            reserve.assert_not_awaited()
            body.review_key = plan["review_key"]
            await api.generated_import("one", body, self.db, self.user)
            sources = reserve.await_args.kwargs["sources"]
            self.assertEqual(sources["Lemon LLC"]["source_document_id"], "doc")
            body.parties[0].trn = "123456789012345"
            with self.assertRaises(HTTPException):
                await api.generated_import("one", body, self.db, self.user)
            reserve.assert_awaited_once()

    async def test_read_rejects_staff_and_company_change(self):
        with self.assertRaises(HTTPException) as err:
            await api.generate_masters("one", self.db, NS(role="staff"))
        self.assertEqual(err.exception.status_code, 403)
        self.inventory.assert_not_awaited()
        self.catalog["company_guid"] = "different"
        with self.assertRaises(HTTPException) as err:
            await api.generate_masters("one", self.db, self.user)
        self.assertEqual(err.exception.status_code, 409)

    async def test_changed_chart_blocks_approval(self):
        proposal = await api.generate_masters("one", self.db, self.user)
        body = api.ChartRequest(generation_key=proposal["generation_key"],
            ledger_csv="Ledger name,Group,Opening AED,Bill-wise\nOwner Capital,Capital Account,0,No")
        plan = await api.import_ledgers("one", body, self.db, self.user)
        body.review_key = plan["review_key"]
        self.nodes["new"] = ET.fromstring('<LEDGER NAME="New"><PARENT>Bank Accounts</PARENT></LEDGER>')
        with self.assertRaises(HTTPException) as err:
            await api.import_ledgers("one", body, self.db, self.user)
        self.assertEqual(err.exception.status_code, 409)
        self.db.commit.assert_not_awaited()

    async def test_inventory_only_preview_and_approval(self):
        with patch.object(service, "requirements", AsyncMock(return_value=[
                dict(name="Paper", unit="Pcs", status="missing")])), patch(
                "app.services.master_import.reserve_import", AsyncMock()) as reserve:
            proposal = await api.generate_masters("one", self.db, self.user)
            body = api.GeneratedSelection(generation_key=proposal["generation_key"], parties=[],
                items=[dict(name="Paper", unit="Pcs", parent_group="Packaging", decimal_places=0)])
            plan = await api.generated_import("one", body, self.db, self.user)
            reserve.assert_not_awaited()
            self.assertEqual(plan["groups"], ["Packaging"])
            body.review_key = plan["review_key"]
            await api.generated_import("one", body, self.db, self.user)
            reserve.assert_awaited_once()

            body.items[0].name = "Other"
            with self.assertRaises(HTTPException):
                await api.generated_import("one", body, self.db, self.user)
            reserve.assert_awaited_once()

    def test_service_account_ambiguity_does_not_create_another_default(self):
        invoice = self.invoice()
        invoice.declared_side = "supplier_invoice"
        invoice.extracted_data.update(source_text="Supplier LLC\nTRN: 100000000000002\nBill to: Example\nTRN: 100000000000001",
            expense_type="service", line_items=[dict(description="Premises rental", unit="Month", quantity=1)])
        for name in ("Office Rent", "Warehouse Rental"):
            self.nodes[name.casefold()] = ET.fromstring(f'<LEDGER NAME="{name}"><PARENT>Indirect Expenses</PARENT></LEDGER>')
        result = self.propose(documents=[invoice])
        self.assertNotIn("Rent Expense", {row["name"] for row in result["ledgers"]})
        self.assertTrue(any("Choose one" in warning for warning in result["warnings"]))
        self.nodes["office rent"].find("PARENT").text = "Operating expenses"
        result = self.propose(documents=[invoice])
        self.assertNotIn("Rent Expense", {row["name"] for row in result["ledgers"]})
        self.assertTrue(any("Review the expense group" in warning for warning in result["warnings"]))

    def test_bank_and_journal_masters_do_not_wait_for_manual_side_selection(self):
        bank=NS(id='b',client_id='one',file_name='advice.pdf',declared_side=None,
            document_type='other',extracted_data=dict(document_type='other',
            source_text='BANK INTEREST ADVICE\nBank ledger: Example Current Bank',bank_account='Example Current Bank'))
        journal=NS(id='j',client_id='one',file_name='journal.pdf',declared_side=None,
            document_type='journal_voucher',extracted_data=dict(document_type='journal_voucher',
            journal_entries=[dict(ledger_name='Accrued Utilities',debit=0,credit=100)]))
        result=self.propose(documents=[bank,journal])
        names={r['name'] for r in result['ledgers']}
        self.assertIn('Example Current Bank',names)
        self.assertIn('Bank Interest Received',names)
        self.assertIn('Accrued Utilities',names)
        self.assertIsNone(bank.declared_side)
