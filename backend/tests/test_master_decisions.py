import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree as ET

from fastapi import HTTPException

from app.services import ledger_import as chart
from app.services.ai_extraction_service import suggest_voucher_entries
from app.services.expense_selection import nonstock_account, reuse_standard_account
from app.services.logistics_extraction import normalize_logistics_locations
from app.services.master_proposals import propose
from app.services.source_decisions import account_table, journal_proof


class MasterDecisionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = NS(id="a", tenant_id="t", name="Example", trn="100000000000001",
                         tally_company="Example", tally_setup={"company_guid":"g"}, tally_inventory_mappings={})
        self.catalog = dict(company_guid="g", stock_items=[], units=["Pcs"], unit_precision={"Pcs":0},
                            stock_groups=["Primary"], godowns=["West Depot"])
        self.transfer = "Cash withdrawal\nFrom\nTo\nAmount AED\nNorth Bank\nPetty Cash West\n55.00"
        self.journal = "Ledger\nDebit AED\nCredit AED\nDepreciation Expense\n55.00\n-\nAccumulated Depreciation\n-\n55.00"

    def doc(self, kind, text, ref="1", side=None, **extra):
        data = dict(document_type=kind, source_text=text, source_text_method="pdf_text", currency="AED",
                    total_amount=55)
        data.update(extra)
        return NS(id=ref, client_id="a", tenant_id="t", file_name=ref+".pdf", document_type=kind,
                  extracted_data=data, declared_side=side, confidence_score=.95)

    def generate(self, *docs):
        return propose(self.client, self.catalog, {}, {}, [], docs, [], [])

    def ledgers(self, *docs):
        return {r["name"]:r for r in self.generate(*docs)["ledgers"]}

    def test_two_companies_and_named_cash(self):
        doc = self.doc("contra_voucher", self.transfer)
        other = self.doc("contra_voucher", self.transfer.replace("North", "South"), "2")
        other.client_id = "b"
        fee = self.doc("bank_charges_voucher", "Account\nCharge AED\nNorth Bank\n55", "3")
        rows = self.ledgers(doc, other, fee)
        self.assertNotIn("South Bank", rows)
        self.assertEqual(rows["North Bank"]["source_count"], 2)
        self.assertFalse(rows["North Bank"]["selected"])
        cash = rows["Petty Cash West"]
        self.assertEqual(cash["action"], "Create")
        self.assertFalse(cash["selected"])
        self.assertTrue(cash["review_reasons"])
        self.assertEqual(chart.compare(dict(name="Cash",group="Cash-in-Hand"), {}, {})[0], "Conflict")
        entries = suggest_voucher_entries(doc.extracted_data)["entries"]
        self.assertEqual([(e["ledger_name"],e["is_debit"]) for e in entries],
                         [("Petty Cash West",True), ("North Bank",False)])
        self.assertEqual(account_table(fee.extracted_data)["bank_account"], "North Bank")

    def test_bank_mismatch_and_untrusted_table(self):
        data = self.doc("contra_voucher", self.transfer).extracted_data
        for changes in [dict(total_amount=60), dict(currency="USD"), dict(bank_account="Other Bank"),
                        dict(source_text=self.transfer+"\n60"), dict(source_text=self.transfer.replace("withdrawal","deposit"))]:
            self.assertTrue(suggest_voucher_entries({**data, **changes})["needs_review"])
        result = account_table({**data, "source_text_method":"ocr", "account_evidence":"fake"})
        self.assertNotIn("account_evidence", result)

    def test_cash_without_independent_proof_and_explicit_deposit(self):
        payment = self.doc("payment_voucher", "Payment", bank_account="Cash Box East",payment_method="cash")
        self.assertEqual(self.ledgers(payment)["Cash Box East"]["action"], "Conflict")
        data = self.doc("contra_voucher", "From\nTo\nAmount AED\nCash Box East\nWest Bank\n55.00").extracted_data
        result = suggest_voucher_entries(data)
        self.assertEqual([(r["ledger_name"],r["is_debit"]) for r in result["entries"]],
                         [("West Bank",True), ("Cash Box East",False)])
        self.assertEqual(account_table(account_table(data)),account_table(data))

    def test_scoring_counts_files_once_with_no_cross_tenant_support(self):
        doc = self.doc("contra_voucher",self.transfer)
        other = self.doc("contra_voucher",self.transfer,"2")
        other.tenant_id = "other"
        row = self.ledgers(doc,doc,other)["North Bank"]
        self.assertEqual((row["source_count"],row["evidence_score"]),(1,95))
        self.assertFalse(row["selected"])

    def test_balanced_journal_only(self):
        doc = self.doc("journal_voucher", self.journal, journal_entries=[
            dict(ledger_name="Depreciation Expense", debit=55), dict(ledger_name="Accumulated Depreciation", credit=55)])
        self.assertEqual(len(journal_proof(doc.extracted_data)), 2)
        self.assertTrue(self.ledgers(doc)["Depreciation Expense"]["selected"])
        doc.extracted_data["journal_entries"][1]["credit"] = 54
        self.assertFalse(journal_proof(doc.extracted_data))
        self.assertFalse(self.ledgers(doc)["Depreciation Expense"]["selected"])

    def test_stock_and_logistics(self):
        note = self.doc("receipt_note", "Warehouse: West Depot\nItem\nReceived\nBatch\nAX-20 cable reel\n2\nX7",
                        line_items=[dict(description="AX-20 cable reel",quantity=2)])
        clean = normalize_logistics_locations(note.extracted_data)
        self.assertEqual(clean["line_items"][0]["batch"], "X7")
        self.assertNotIn("batch", note.extracted_data["line_items"][0])
        invoice = self.doc("sales_invoice", "Example\nTRN: 100000000000001\nBill to: Lemon LLC\nTRN: 100000000000002\nAX-20 cable reel",
                           "2", "our_sales_invoice", invoice_subtype="item_invoice",
                           line_items=[dict(description="AX-20 cable reel",quantity=2,unit="Pcs")])
        item = self.generate(invoice,note)["items"][0]
        self.assertEqual(item["parent_group"], "Electrical Supplies")
        self.assertEqual(item["warehouses"],[dict(name="West Depot", verified=True)])
        self.assertEqual(item["batches"],[dict(name="X7", verified=False)])
        self.assertFalse(item["selected"])
        self.catalog["stock_groups"] = ["Electrical Components"]
        self.catalog["godowns"] = ["West Warehouse"]
        plan = self.generate(invoice,note)
        self.assertEqual(plan["items"][0]["parent_group"], "Electrical Components")
        self.assertFalse(plan["items"][0]["selected"])
        for kind in ("items", "warehouses"):
            self.assertEqual(sum(e["kind"] == kind for e in plan["exceptions"]), 1)
        self.assertFalse(any("Optional starter" in w for w in plan["warnings"]))
        self.catalog["stock_groups"].append("Electrical Parts")
        self.assertEqual(self.generate(invoice,note)["items"][0]["parent_group"], "Primary")
        self.catalog["godowns"] = ["West Depot"]
        self.catalog["stock_items"] = [dict(name="AX-20 cable reel",unit="Pcs",parent="Primary",batchwise=True)]
        self.catalog["batches"] = {"Another item":["X7"]}
        self.assertFalse(self.generate(note)["items"][0]["batches"][0]["verified"])
        self.catalog["batches"]["AX-20 cable reel"] = ["X7"]
        self.assertTrue(self.generate(note)["items"][0]["batches"][0]["verified"])
        for change in (dict(batch="Y8"),dict(godown="Other")):
            self.assertTrue(normalize_logistics_locations({**note.extracted_data,**change})["location_review"])

    def test_asset_requires_explicit_use(self):
        self.assertEqual(nonstock_account(dict(description="Laptop / fixed asset")), ("Computer Equipment","Fixed Assets"))
        self.assertIsNone(nonstock_account(dict(description="Laptop", unit="Pcs")))

    def test_both_return_directions(self):
        for side, vendor, buyer, label in [
            ("our_credit_note","Example","Lemon LLC","Sales Return"),
            ("supplier_credit_note","Lemon LLC","Example","Purchase Return")]:
            trn = {"Example":self.client.trn,"Lemon LLC":"100000000000002"}
            doc = self.doc("credit_note", f"{vendor}\nTRN: {trn[vendor]}\nBill to: {buyer}\nTRN: {trn[buyer]}",
                           side=side, vendor_name=vendor,buyer_name=buyer,vendor_trn=trn[vendor],buyer_trn=trn[buyer])
            row = self.ledgers(doc)[label]
            self.assertFalse(row["selected"])
            self.assertIn(doc.file_name,row["sources"])

    async def test_custom_mapped_ledger_needs_unique_live_match(self):
        group = "Sales Accounts"
        node = ET.fromstring('<LEDGER NAME="Regional reversals"><PARENT>Sales Accounts</PARENT></LEDGER>')
        live = {"regional reversals":node}
        local = {"regional reversals":NS(name="Sales Return", tally_name="Regional reversals", group=group)}
        with patch.object(chart,"local",AsyncMock(return_value=local)), patch.object(chart,"live",AsyncMock(return_value=live)):
            def draft():
                return dict(voucher_type="Credit Note",entries=[dict(ledger_name="Sales Return",is_debit=True)])
            result = draft()
            await reuse_standard_account(None,self.client,result,{})
            self.assertEqual(result["entries"][0]["ledger_name"], "Regional reversals")
            live["sales return"] = node
            with self.assertRaises(HTTPException):
                await reuse_standard_account(None,self.client,draft(),{})

    async def test_equivalent_live_ledger_and_stock_move_together(self):
        group = "Sales Accounts"
        node = ET.fromstring('<LEDGER NAME="Sales Returns"><PARENT>Sales Accounts</PARENT></LEDGER>')
        live = {"sales returns":node}
        local = {"sales returns":NS(tally_name="Sales Returns", group=group)}
        self.assertEqual(chart.compare(dict(name="Sales Return",group=group),live,{})[0],"Conflict")
        with patch.object(chart,"local",AsyncMock(return_value=local)), patch.object(chart,"live",AsyncMock(return_value=live)):
            def draft():
                return dict(voucher_type="Credit Note",entries=[dict(ledger_name="Sales Return",is_debit=True)],
                            stock_items=[dict(name="Lamp")])
            result = draft()
            await reuse_standard_account(None,self.client,result,{})
            for key in ("entries","stock_items"):
                self.assertEqual(result[key][0]["ledger_name"], "Sales Returns")
            live["sales return"] = node
            with self.assertRaises(HTTPException):
                await reuse_standard_account(None,self.client,draft(),{})
