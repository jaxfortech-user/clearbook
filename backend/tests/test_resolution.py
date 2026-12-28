import unittest
from datetime import datetime
from types import SimpleNamespace
from collections import Counter
from unittest.mock import AsyncMock, MagicMock, patch
from fastapi import HTTPException

from app.services.resolution import company_view, invalid_party, printed_journal
from app.services.resolution_actions import consolidate, review_actions
from app.services.relationship_sync import _analyze
from scripts.repair_party_labels import label_pair

OWN="123456789012345"
THEIR="987654321012345"


def source(ref,kind,flip=False,**values):
    left,right=(OWN,THEIR) if flip else (THEIR,OWN)
    names={OWN:"Example Traders Ltd",THEIR:"Supply Co Ltd"}
    text=f"FROM / ISSUER\nTO / RECIPIENT\n{names[left]}\nTRN: {left}\n{names[right]}\nTRN: {right}\n"
    data=dict(document_type=kind,document_number=ref,source_text_method="pdf_text",
              source_text=text,vendor_name="TO / RECIPIENT",buyer_name="Warehouse 9, Dubai, UAE",
              vendor_trn=left,buyer_trn=right,total_amount="25",currency="EUR")
    return SimpleNamespace(id=ref,file_name=ref+".pdf",extracted_data={**data,**values},
                           status="extracted",declared_side=None,corrections=None,document_type=kind)


class Resolution(unittest.TestCase):
    def test_reversed_refund_and_credit_chain(self):
        bill=source("AB-1","purchase_invoice")
        payment=source("PM-7","payment_voucher",True,settles_invoice_number="AB-1")
        note=source("CN-3","supplier_credit_note",total_amount="10")
        note.extracted_data["source_text"]+="Original invoice AB-1\n"
        refund=source("RC-2","receipt",True,total_amount="10")
        refund.extracted_data["source_text"]+="Refund received against CN-3. Account: Main bank"
        docs=[bill,payment,note,refund]
        chain=_analyze(docs,{},OWN)["settlement_chains"][0]
        self.assertEqual((chain["remaining"],len(chain["legs"])),("0.00",3))
        self.assertEqual(refund.extracted_data["vendor_name"],"TO / RECIPIENT")
        refund.extracted_data["party_trn"]=OWN
        result=_analyze(docs,{},OWN)
        self.assertIn("refund_credit_conflict",{x["code"] for x in result["findings"]})
        self.assertEqual(result["settlement_chains"][0]["remaining"],"-10.00")

    def test_cash_and_conflicting_allocations(self):
        pay=source("PV-5","petty_cash",True)
        pay.extracted_data["source_text"]+="Petty cash payment voucher\nAmount EUR\nCash\n25.00\nAgainst document: Q9\nAccount: Petty Cash"
        result=company_view(pay,OWN).extracted_data
        self.assertTrue(result["petty_cash_verified"])
        self.assertEqual(result["settles_invoice_number"],"Q9")
        pay.extracted_data["settles_invoice_number"]="Q8"
        self.assertIn("settlement_reference_review",company_view(pay,OWN).extracted_data)
        pay.corrections={"vendor_name":"abc"}
        self.assertEqual(company_view(pay,OWN).extracted_data["vendor_name"],"TO / RECIPIENT")

    def test_labels_and_unrelated_company(self):
        d=source("A","sales_invoice")
        self.assertTrue(company_view(d,OWN).extracted_data["resolution_hold"])
        self.assertTrue(company_view(d,"333333333333333").extracted_data["resolution_hold"])
        self.assertTrue(invalid_party("To / Recipient"))
        self.assertTrue(invalid_party("Office 7, Dubai, UAE"))
        self.assertFalse(invalid_party("Office 7 LLC"))
        self.assertEqual(label_pair(d.extracted_data["source_text"])[THEIR],"Supply Co Ltd")
        self.assertFalse(label_pair(d.extracted_data["source_text"]+"\nOther\nTRN: "+OWN))

    def test_journal_balance_and_bad_direction(self):
        data=dict(document_type="journal_voucher",source_text_method="pdf_text",currency="EUR",
                  source_text="Ledger\nDebit EUR\nCredit EUR\nOperating\n25.00\n-\nCapital\n-\n25.00")
        self.assertEqual(len(printed_journal(data)["journal_entries"]),2)
        self.assertNotIn("journal_entries",printed_journal({**data,"total_amount":26}))

    def test_grouping_keeps_sources(self):
        base=dict(code="ledger_missing",severity="review",area="Masters",message="Check cash",
                  fields=["ledger_name"])
        rows=[dict(base,voucher=i,documents=[dict(id=i)]) for i in ("a","b")]
        result=consolidate(rows)
        self.assertEqual(len(result),1)
        self.assertEqual(result[0]["occurrences"],2)
        self.assertEqual(result[0]["vouchers"],["a","b"])
        self.assertEqual(len(result[0]["documents"]),2)

    def test_only_newer_exact_unique_ledger_clears(self):
        doc=source("x","receipt")
        review=SimpleNamespace(document_id="x",state="needs_attention",updated_at=datetime(2026,1,2),
            issues=[dict(message="Ledger 'Cash' is missing. Review its company master setup")])
        for names,dt,cleared in [(["Cash"],"2026-01-03",1),(["Cash","CASH"],"2026-01-03",0),
                                 (["Cash"],"2026-01-01",0),(["Cash reserve"],"2026-01-03",0)]:
            checks=Counter()
            review_actions([review],{"x":doc},{},lambda *a,**kw:None,checks,
                           dict(ledger_names=names,synced_at=dt))
            self.assertEqual(checks["ledger_rechecked"],cleared)
            self.assertEqual(checks["without_voucher"],1)

    def test_split_one_cent_and_duplicate_reference(self):
        bill=source("Q1","purchase_invoice")
        pay=source("P1","payment_voucher",True,
                   settlement_allocations=[dict(reference="Q1",amount="24.99")])
        self.assertIn("allocation_total",{r["code"] for r in _analyze([bill,pay],{},OWN)["findings"]})
        pay.extracted_data["settlement_allocations"][0]["amount"]="25.00"
        other=source("Q2","purchase_invoice",invoice_number="Q1")
        batch=_analyze([bill,other,pay],{},OWN)
        self.assertIn("ambiguous_link",{r["code"] for r in batch["findings"]})
        self.assertTrue(all(not chain["legs"] for chain in batch["settlement_chains"]))

    def test_catalog_and_warehouse_aliases_are_guid_bound(self):
        from app.models.client import Client
        from app.models.voucher import Voucher
        from app.services.continuous_checks import assess
        catalog=dict(company_guid="g",company="Local",stock_items=[dict(name="Cable",unit="Each")],
                     godowns=["Home","Remote"],unit_precision={"Each":0})
        client=Client(id="c",tenant_id="t",tally_company="Local",
                      tally_setup={"company_guid":"g","catalog":catalog},
                      tally_inventory_mappings={"g":{"stock_items":{"wire":"Cable"},
                           "units":{"count":"Each"},"godowns":{"base":"Home"}}})
        v=Voucher(id="v",client_id="c",tenant_id="t",status="draft",voucher_type="Purchase",
            stock_items=[dict(name="Wire",quantity=2,amount=10,unit_price=5,per="Count",godown="Base")])
        def run():
            return assess(client,[],[v],[],[],[],[])
        self.assertEqual(run()["checks"]["stock_matches"],1)
        v.stock_items[0]["quantity"]=1.5
        self.assertNotIn("stock_matches",run()["checks"])
        v.stock_items[0]["quantity"]=2
        client.tally_inventory_mappings={"other":client.tally_inventory_mappings["g"]}
        self.assertIn("stock_master",{f["code"] for f in run()["findings"]})
        # A linked invoice's warehouse is on its note, so a blank line is not unassigned.
        client.tally_inventory_mappings={}
        def note(*places):
            return [dict(receipt_note_no="N",allocations=[
                dict(stock_line_index=0,quantity=1,godown=p) for p in places])]
        v.stock_items=[dict(name="Cable",quantity=2,amount=10,unit_price=5,per="Each")]
        for places,ok in ((("Remote",),True),(("Home","Remote"),True),(("Unknown",),False),
                          (("Home","Unknown"),False),(("",),False),((),False)):
            v.receipt_notes=note(*places) if places else []
            with self.subTest(places=places):
                self.assertEqual("stock_master" not in {f["code"] for f in run()["findings"]},ok)


class Discovery(unittest.IsolatedAsyncioTestCase):
    async def test_only_bound_live_exports_update_company(self):
        from app.services import master_workflow
        db=AsyncMock()
        client=SimpleNamespace(is_active=True,tenant_id="t",tally_company="Local",tally_setup={"company_guid":"g"})
        response=MagicMock()
        response.scalar_one_or_none.return_value=client
        db.execute.return_value=response
        work=SimpleNamespace(action="master_discovery",client_id="c",tenant_id="t")
        catalog=dict(company_guid="g",company="Local",synced_at="2026-06-01T00:00:00")
        plan=dict(parties=[],items=[],warnings=[],generation_key="key")
        with patch("app.services.autonomous_setup.valid_grant",AsyncMock(return_value=None)), \
             patch.object(master_workflow,"generate",AsyncMock(return_value=(plan,catalog,{"cash":1},{}))):
            await master_workflow.process(db,work,None)
            self.assertEqual(client.tally_setup["catalog"]["ledger_names"],["cash"])
            await master_workflow.process(db,work,None)
            client.tally_company="Other"
            with self.assertRaises(HTTPException):
                await master_workflow.process(db,work,None)
            db.commit.assert_awaited_once()
