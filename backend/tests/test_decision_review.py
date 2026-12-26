import unittest
from contextlib import nullcontext
from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree as ET

from fastapi import HTTPException

from app.api.v1.company_setup import recheck_verified
from app.services import company_setup as setup
from app.services import warehouse_review as warehouses
from app.services.batch_review import analyze_batch
from app.services.document_intelligence import assess, repair_wrapped_fields, wrapped_descriptions
from app.services.ledger_import import plan
from app.services.source_recovery import statement_from_text


def doc(name, kind, total, **values):
    data = dict(document_type=kind, document_number=name, total_amount=total, currency="AED",
                vendor_name="Example Co")
    return NS(id=name,file_name=name+".pdf",document_type=kind,extracted_data={**data,**values})


class DecisionReviewTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = NS(id="company",tenant_id="tenant",tally_company="Shop & Co",
                         tally_setup={"company_guid":"guid"},tally_inventory_mappings={})
        self.catalog = dict(company_guid="guid",godowns=["Main"],stock_items=[],stock_groups=["Primary"],units=[])
        self.warehouse = dict(source="North & East",target="North & East",create=True)

    def test_wrapped_unit_needs_a_printed_cell(self):
        data = dict(document_type="purchase_invoice", source_text_method="pdf_text",
                    source_text="Bolt / Pcs /\nbatch B-01\n2\n10.00",
                    line_items=[dict(description="Bolt / Pcs / batch B-01", quantity=2, unit_price=10, unit="Pcs")])
        key = "line_items.0.unit"
        fresh = assess(data, {}, [])
        self.assertTrue(any(r["field"] == key and r["strength"] == 100 for r in fresh["fields"]))
        data["intelligence"] = {**fresh, "fields":[r for r in fresh["fields"] if r["field"] != key]}
        self.assertTrue(any(r["field"] == key for r in repair_wrapped_fields(data)["intelligence"]["fields"]))
        data["line_items"][0]["unit"] = "Box"
        self.assertIs(repair_wrapped_fields(data), data)

    def test_repair_only_exact_adjacent_description(self):
        source = "Industrial press /\nfixed asset\n1\n2,500.00\n5\n2,500.00"
        data = dict(document_type="purchase_invoice",source_text_method="pdf_text",source_text=source,
                    line_items=[dict(description="Industrial press / fixed asset",quantity=1,unit_price=2500)])
        key = "line_items.0.description"
        fresh = assess(data,{},[])
        row = next(r for r in fresh["fields"] if r["field"]==key)
        self.assertEqual(row["strength"],100)
        data["intelligence"]=dict(fields=[{**row,"reason":"No exact source match","strength":0,"evidence":None}],
                                  issues=[key+": No exact source match","Check tax"],blocked=False)
        patched = repair_wrapped_fields(data)
        self.assertEqual(patched["intelligence"]["issues"],["Check tax"])
        self.assertEqual(patched["intelligence"]["fields"][0]["strength"],100)
        self.assertEqual(repair_wrapped_fields(patched),patched)
        for changes in [dict(corrected_fields=["line_items"]),dict(source_text_method="ocr"),
                        dict(source_text=source.replace("2,500","2,400")),dict(source_text=source+"\n"+source),
                        dict(uncertain_fields=[key])]:
            original={**data,**changes}
            self.assertEqual(repair_wrapped_fields(original),original)
        self.assertFalse(wrapped_descriptions(data,[dict(page=i,text=t) for i,t in enumerate(source.splitlines())]))

    def test_warehouse_choices_are_bound_to_approved_sources(self):
        items = {"North & East":{"Goods.pdf"}}
        proposal = dict(warehouses=warehouses.proposals(items,self.catalog,{}))
        warehouses.validate([self.warehouse],proposal,self.catalog)
        mapping = dict(source="North & East",target="Main",create=False)
        warehouses.validate([mapping],proposal,self.catalog)
        for bad in [[self.warehouse,mapping],[{**mapping,"target":"Other"}],[{**self.warehouse,"source":"Other"}]]:
            with self.assertRaises(HTTPException):
                warehouses.validate(bad,proposal,self.catalog)
        with self.assertRaises(ValueError):
            warehouses.verify_target(mapping,self.catalog,"other-guid")
        self.assertEqual(warehouses.proposals(items,self.catalog,{"north & east":"Main"})[0]["target"],"Main")

    async def test_verified_warehouse_creation_requires_readback_and_retry_is_create_only(self):
        job=NS(id="job",company_guid="guid",updated_at=datetime.utcnow(),state="pending",progress={},
               payload=dict(kind="master_import",items=[],groups=[],units=[],existing_items=[],
                            company=self.client.tally_company,warehouses=[self.warehouse]))
        db=NS(commit=AsyncMock(),refresh=AsyncMock())
        live={**self.catalog,"godowns":["Main","North & East"]}
        with patch.object(setup,"company_post_lock",return_value=nullcontext()), \
             patch.object(setup,"refresh_company",AsyncMock(side_effect=[self.catalog,self.catalog,live])), \
             patch.object(setup,"audit_log",AsyncMock()), \
             patch.object(setup,"route_tally_xml",AsyncMock(return_value="<RESPONSE/>")) as send:
            result=await setup.execute_master_job(db,self.client,job,"reviewer")
            self.assertEqual(result["state"],"needs_attention")
            xml=ET.fromstring(send.await_args.args[1])
            self.assertEqual(xml.findtext(".//SVCURRENTCOMPANY"),self.client.tally_company)
            self.assertEqual(xml.find(".//GODOWN").get("ACTION"),"Create")
            self.assertEqual(xml.findtext(".//GODOWN/NAME"),"North & East")
            result=await setup.execute_master_job(db,self.client,job,"reviewer")
            self.assertEqual(result["state"],"verified")
            self.assertEqual(send.await_count,1)

    async def test_scoped_rechecks_only_after_verification(self):
        db=NS(commit=AsyncMock())
        user=NS(id="ca",tenant_id="tenant")
        with patch("app.services.accounting_jobs.enqueue_company_preparation",AsyncMock()) as queue:
            for state in ("pending","needs_attention","verified"):
                await recheck_verified(db,self.client,user,dict(id="setup",state=state,updated_at="2026"))
            queue.assert_awaited_once()
            self.assertEqual(queue.await_args.args[1:4],("company","tenant","ca"))

    def test_overlapping_ledger_creation_rejected(self):
        rows=[dict(name=s,group="Indirect Expenses",rate=None) for s in ("Warehouse Rent","Rent Expense")]
        self.assertEqual([r["action"] for r in plan(self.client,"guid",rows,{}, {})["rows"]],["Conflict"]*2)

    def test_refund_chain_keeps_pending_separate(self):
        documents=[doc("PI-1","purchase_invoice",200),doc("PAY-1","payment_voucher",200,settles_invoice_number="PI-1"),
                   doc("CN-1","supplier_credit_note",25,related_invoice_number="PI-1"),
                   doc("RF-1","receipt",25,settles_invoice_number="CN-1",currency=None)]
        chain=analyze_batch(documents)["settlement_chains"][0]
        self.assertEqual(chain["remaining"],"-25.00")
        self.assertEqual([x["source"]["id"] for x in chain["legs"] if not x["included"]],["RF-1"])
        result=analyze_batch(documents,{("refund_credit","RF-1","CN-1",""):"confirmed"})
        self.assertEqual(result["settlement_chains"][0]["remaining"],"-25.00")
        documents[-1].extracted_data.update(currency="AED")
        result=analyze_batch(documents,{("refund_credit","RF-1","CN-1",""):"confirmed"})
        self.assertEqual(result["settlement_chains"][0]["remaining"],"0.00")
        documents[-1].extracted_data.update(total_amount=30,currency="AED")
        self.assertTrue(any(f["status"]=="conflict" for f in analyze_batch(documents)["findings"]))

    def test_bank_corroboration_needs_independent_unique_evidence(self):
        text=("Bank ledger: West Bank\nPeriod: 2026-04-01 to 2026-04-30\nOpening balance AED 100.00\n"
              "Date Reference Credit Debit Balance\nApr 02 PAY-1 0.00 40.00 60.00\nClosing balance AED 60.00")
        statement=doc("B","bank_statement",None,source_text=text,source_text_method="pdf_text",**statement_from_text(text))
        payment=doc("PAY-1","payment_voucher",40,document_date="2026-04-02",bank_account="West Bank",
                    source_text_method="pdf_text",source_text="PAY-1 2026-04-02\nWest Bank\nAED 40.00")
        def movements(*docs):
            return analyze_batch(docs)["bank_movements"]
        row=movements(statement,payment)[0]
        self.assertTrue(row["corroborated"])
        self.assertEqual(row["status"],"pending")
        other=NS(**{**vars(statement),"id":"B2"})
        self.assertFalse(any(r["corroborated"] for r in movements(statement,payment,other)))
        payment.extracted_data["source_text"]="PAY-10 2026-04-02\nWest Bank\nAED 40.00"
        self.assertFalse(movements(statement,payment)[0]["corroborated"])
