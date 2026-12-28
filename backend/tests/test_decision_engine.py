import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from xml.etree.ElementTree import fromstring

from fastapi import HTTPException

from app.services.company_setup import refresh_company
from app.services.decision_engine import (
    field_review, graph, group_actions, lifecycle, return_candidate, source_hold, source_version
)
from app.services.decision_jobs import refresh_due
from app.services.source_decisions import account_table
from collections import Counter


def source(key):
    return NS(id=key, tenant_id="firm",client_id="shop",status="extracted",
              extracted_data={"document_number":key,"currency":"USD","document_type":"sales_invoice"})


def company():
    return NS(id="shop",tenant_id="firm",trn=None,tally_company="Shop",connector_id="conn",is_active=True,
              tally_setup={"company_guid":"g","company":"Shop"})


def link(a,b,kind,state="suggested"):
    return dict(documents=[{"id":a},{"id":b}],kind=kind,review_status=state,status="candidate")


class Decisions(unittest.TestCase):
    def test_workspace_alias_preserves_printed_credit_identity(self):
        from app.api.v1.documents import _write_back_resolution
        doc = source("credit")
        doc.declared_side = "our_credit_note"
        doc.corrections = None
        doc.extracted_data.update(source_text_method="pdf_text",source_text=(
            "FROM / ISSUER\nTO / RECIPIENT\nExample Manufacturing LLC\nTRN: 100000000000091\n"
            "North Retail LLC\nTRN: 100000000000003\n"))
        client = NS(name="EM",tally_company=None,trn="100000000000091")
        with patch("app.api.v1.documents.resolve_side",return_value=dict(
                role="issuer",counterparty_trn="100000000000003",counterparty_name="North Retail LLC")):
            self.assertTrue(_write_back_resolution(doc,client))
        self.assertEqual(doc.extracted_data["vendor_name"],"Example Manufacturing LLC")

    def test_compact_return_rejects_conflicting_evidence(self):
        from app.services.return_stock import compact_return
        header="FROM / ISSUER\nTO / RECIPIENT\nExample Manufacturing LLC\nTRN: 100000000000091\nNorth Retail LLC\nTRN: 100000000000003\n"
        credit=dict(source_text_method="pdf_text",source_text=header+"Pcs / batch X1\n",line_items=[{}])
        note=dict(source_text_method="pdf_text",source_text=header+
                  "Reference: R1\nItem\nReturned\nBatch\nPart\n1\nX1\nOriginal I1. Goods received into Store.\n",
                  line_items=[dict(description="Part",quantity=1)])
        def check(row):
            return compact_return(credit,row,"I1","R1",False,[dict(per="Pcs",batch="X1")])
        self.assertEqual(check(note)[:2],("Store","X1"))
        for old,new in [("X1","X2"),("\n1\n","\n2\n"),("North Retail","South Retail"),("I1.","I1. Original I2.")]:
            self.assertIsNone(check(dict(note,source_text=note["source_text"].replace(old,new))))

    def test_refund_dependency_propagates_and_unrelated_document_does_not(self):
        docs=[source(k) for k in "abcd"]
        batch=dict(relationships=[link("a","b","refund_credit"),link("b","c","credit_invoice")])
        def versions():
            return {k:n["version"] for k,n in graph(company(),docs,{},batch,[],set(),{},{}).items()}
        before=versions()
        docs[2].extracted_data["currency"]="EUR"
        after=versions()
        self.assertEqual({k for k in after if after[k]!=before[k]},set("abc"))

    def test_source_evidence_cannot_replace_rejected_or_ambiguous_link(self):
        docs=[source(k) for k in "abc"]
        batch=dict(relationships=[link("a","b","credit_invoice"),link("a","c","credit_invoice")],
                   settlement_chains=[dict(invoice={"id":"b"},legs=[dict(source={"id":"a"},target={"id":"b"})])])
        def edge():
            return graph(company(),docs,{},batch,[],set(),{"b":"source_verified"},{})["a"]["edges"][0]
        self.assertEqual(edge()[2],"blocked")
        batch["relationships"].pop()
        self.assertEqual(edge()[2],"source_verified")
        for state in ("rejected","stale"):
            batch["relationships"][0]["review_status"]=state
            self.assertEqual(edge()[2],state)

    def test_return_preview_never_crosses_company_or_revision(self):
        doc=source("a")
        node=dict(source=source_version(doc),edges=[["credit_invoice","b","source_verified","out"]])
        original=NS(tenant_id="firm",client_id="shop",document_id="b",status="draft",tally_verified_at=None,stock_items=[{}])
        self.assertTrue(return_candidate(doc,original,node))
        original.client_id="different"
        self.assertFalse(return_candidate(doc,original,node))
        original.client_id="shop"
        doc.extracted_data["currency"]="EUR"
        self.assertFalse(return_candidate(doc,original,node))
        doc.tenant_id="other"
        self.assertTrue(source_hold(doc,company()))

    def test_balance_lifecycle_keeps_ambiguous_and_past_due_visible(self):
        doc=source("one")
        chain=dict(invoice={"id":"one"},status="unmatched",remaining="12.00",legs=[])
        def state():
            return lifecycle({"settlement_chains":[chain]},{"one":doc},set(),set(),Counter())["one"]
        self.assertEqual(state(),"outstanding")
        chain.update(status="partial",legs=[dict(included=True,state="suggested")])
        self.assertEqual(state(),"pending_verification")
        chain["legs"][0]["state"]="confirmed"
        self.assertEqual(state(),"partially_settled")
        doc.extracted_data["due_date"]="2000-04-07"
        self.assertEqual(state(),"past_due")
        chain["status"]="credit_balance"
        self.assertEqual(state(),"credit_outstanding")

    def test_stock_group_retains_each_document(self):
        def issue(key,code,message):
            return dict(code=code,area="Masters",severity="review",message=message,fields=[],vouchers=[],
                        occurrences=1,documents=[dict(id=key)])
        rows=[issue("doc","stock_master","Verify Zinc, unit Kg, quantity precision and warehouse (East) together."),
              issue("other","map","Match or create Zinc in company Tally Setup"),
              issue("third","map","Match or create Copper in company Tally Setup")]
        result=group_actions(rows)
        self.assertEqual(len(result),2)
        self.assertEqual(result[0]["occurrences"],2)
        self.assertEqual({d["id"] for d in result[0]["documents"]},{"doc","other"})

    def test_contra_label_recovery_and_ambiguity(self):
        data=dict(document_type="contra_voucher",source_text_method="pdf_text",
                  source_text="From: Cash\nTo: Metro Bank\nAmount: USD 12.00")
        self.assertEqual(account_table(data)["transfer_direction"],"deposit")
        for extra in ("\nTo: Other Bank","\nwithdrawn","\n14.00"):
            self.assertNotIn("account_evidence",account_table(dict(data,source_text=data["source_text"]+extra)))

    def test_field_specific_reason(self):
        why,fields=field_review({"intelligence":{"issues":["Date unclear"],"fields":[
            dict(field="document_date",strength=10),dict(field="currency",evidence="USD",strength=100)]}})
        self.assertEqual((why,fields),("Date unclear",["document_date"]))


class Catalog(unittest.IsolatedAsyncioTestCase):
    async def test_company_bound_catalog_refresh_and_reconnect(self):
        client=company()
        now=datetime.now(timezone.utc)
        self.assertTrue(refresh_due(client,now))
        db=NS(commit=AsyncMock(),refresh=AsyncMock())
        gateway=NS(inventory_masters=AsyncMock(return_value=dict(company_guid="g",company="Shop",
            stock_items=[],units=[],unit_precision={},stock_groups=["Primary"],godowns=[],synced_at=now.isoformat())),object=AsyncMock(return_value=fromstring(
            '<COMPANY NAME="Shop"><GUID>g</GUID></COMPANY>')))
        ledger=fromstring('<LEDGER NAME="Cash"><PARENT>Cash-in-Hand</PARENT></LEDGER>')
        with patch("app.services.company_setup.TallyGateway",return_value=gateway), \
             patch("app.services.ledger_import.live",AsyncMock(return_value={"cash":ledger})):
            await refresh_company(db,client,automatic=True)
            self.assertEqual(client.tally_setup["catalog"]["ledger_groups"]["cash"],"Cash-in-Hand")
            self.assertFalse(refresh_due(client,now))
            self.assertTrue(refresh_due(client,now+timedelta(hours=7)))
            gateway.object.return_value=fromstring('<COMPANY NAME="Shop"><GUID>other</GUID></COMPANY>')
            with self.assertRaises(HTTPException):
                await refresh_company(db,client,automatic=True)
            db.commit.assert_awaited_once()
