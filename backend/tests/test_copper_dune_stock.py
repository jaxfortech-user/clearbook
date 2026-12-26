"""Replay the existing Copper Dune stock tables through master and voucher preparation."""
import re
import unittest
from pathlib import Path
from types import SimpleNamespace

import pymupdf
from app.services.ai_extraction_service import suggest_voucher_entries
from app.services.master_proposals import propose
from app.services.document_intelligence import assess, inspect_source
from app.services.party_resolution import classify_invoice_direction


class CopperDuneStockTests(unittest.TestCase):
    def test_existing_stock_documents(self):
        folder = Path(__file__).resolve().parents[2] / "output/pdf/Copper_Dune_June_2026_Trial/02_Individual_Documents"
        if not folder.exists():
            corrected = folder.parents[1] / "Copper_Dune_June_2026_Trial_Corrected"
            folder = next(corrected.rglob("02_Individual_Documents"), folder)
        if not folder.exists():
            self.skipTest("Copper Dune trial pack unavailable")
        company = "Copper Dune Workshop Supplies LLC"
        client = SimpleNamespace(id="trial", name=company, tally_company=company,
                                 trn="100000000004728", tally_inventory_mappings={})
        docs = []
        for num in ("SI-001", "SI-002", "PI-001", "CN-001", "SCN-001"):
            path = folder / f"CD-{num}.pdf"
            with pymupdf.open(path) as pdf:
                raw = pdf[0].get_text()
            text = " ".join(raw.split())
            rows = [dict(description=label, unit="Pcs", quantity=int(q), unit_price=float(rate), vat_rate=int(vat),
                         amount=float(net.replace(",", ""))) for label, q, rate, vat, net in re.findall(
                r"(CD-(?:C40 cable reel|K80 tool kit) / Pcs / batch [\w-]+) (\d+) ([\d.]+) (\d+) ([\d,.]+)", text)]
            def money(label):
                return float(re.search(label + r" AED ([\d,.]+)", text)[1].replace(",", ""))
            data = classify_invoice_direction(dict(document_type="credit_note" if "CN" in num else "tax_invoice",
                source_text=raw, line_items=rows, subtotal=money("Subtotal"), vat_amount=money("VAT"),
                total_amount=money("Total (?:payable|credit)"), currency="AED"), client.trn, company)
            data["source_text_method"] = "pdf_text"
            data["intelligence"] = assess(data, *inspect_source(str(path)))
            docs.append(SimpleNamespace(id=num, file_name=path.name, client_id=client.id,
                document_type=data["document_type"], extracted_data=data, declared_side=None, confidence_score=.96))
            proposal = suggest_voucher_entries(data, company)
            self.assertTrue(rows)
            self.assertEqual(len(proposal["stock_items"]), len(rows), (num, proposal))
            for original, stock in zip(rows, proposal["stock_items"]):
                self.assertEqual(original["description"], f"{stock['name']} / {stock['per']} / batch {stock['batch']}")
                self.assertEqual(stock["amount"], original["amount"])
        catalog = dict(company_guid="trial", units=["Pcs"], unit_precision={"Pcs":0}, stock_groups=[], stock_items=[])
        items = propose(client, catalog, {}, {}, [], docs, [], [])["items"]
        self.assertEqual(len(items), 2)
        self.assertTrue(all(i["batchwise"] and not i["selected"] for i in items))
        # Exercise a separate company catalog with explicit evidence for each group.
        for doc in docs:
            doc.extracted_data["inventory_categories"] = [
                dict(description=r["description"], group="Workshop Supplies", confidence="high")
                for r in doc.extracted_data["line_items"]]
        items = propose(client, catalog, {}, {}, [], docs, [], [])["items"]
        if any(i["warehouses"] for i in items):
            self.assertTrue(all(not i["selected"] for i in items if i["warehouses"]))
            catalog["godowns"] = ["Main Warehouse"]
            items = propose(client, catalog, {}, {}, [], docs, [], [])["items"]
        self.assertEqual(sum(i["selected"] for i in items), 2)
