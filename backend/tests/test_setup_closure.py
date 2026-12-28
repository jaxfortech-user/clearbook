import unittest
from types import SimpleNamespace as NS

from app.services.setup_closure import grouped_findings, prior_treatment, split_returns, tax_rate
from app.services.statement_drafts import proposal
from app.services.warehouse_review import proposals


def statement():
    return dict(document_type="bank_statement",period_start="2026-02-01",period_end="2026-02-28",
                opening_balance="100.00",closing_balance="88.10",bank_account="Trade account 7",
                transactions=[dict(date="2026-02-05",debit="12.00",reference="P1",balance="88"),
                              dict(date="2026-02-06",credit="0.1",description="Interest",balance="88.1")])


class Closure(unittest.TestCase):
    def setUp(self):
        self.client=NS(id="shop",tenant_id="t",tally_company="Example",tally_setup={"company_guid":"A"})
        self.doc=NS(id="s",tenant_id="t",client_id="shop",status="extracted",extracted_data=statement())

    def test_statement_company_binding_and_version(self):
        draft=proposal(self.client,self.doc)
        self.assertEqual(draft["count"],2)
        self.client.tally_setup["company_guid"]="B"
        self.assertNotEqual(draft["token"],proposal(self.client,self.doc)["token"])
        self.client.tally_setup["company_guid"]="A"
        self.doc.extracted_data["transactions"][0]["reference"]="P2"
        self.assertNotEqual(draft["token"],proposal(self.client,self.doc)["token"])

    def test_statement_refuses_partial_or_ambiguous_rows(self):
        for change in [dict(balance="12"),dict(credit=2),dict(date="2026-03-02"),
                       dict(debit=-12),dict(debit="NaN"),dict(debit="12.001")]:
            self.doc.extracted_data=statement()
            self.doc.extracted_data["transactions"][0].update(change)
            self.assertIsNone(proposal(self.client,self.doc))
        for field in ("opening_balance","closing_balance","bank_account","period_start","transactions"):
            self.doc.extracted_data=statement()
            del self.doc.extracted_data[field]
            self.assertIsNone(proposal(self.client,self.doc))
        self.doc.extracted_data=statement()
        self.doc.extracted_data["transactions"].append(dict(date="2026-02-05",reference="P1",debit=12))
        self.doc.extracted_data["closing_balance"]="76.10"
        self.assertIsNone(proposal(self.client,self.doc))

    def test_stock_and_credit_distinct_dates_require_unambiguous_evidence(self):
        docs={k:NS(file_name=k,extracted_data=dict(document_type=kind,document_date=date))
              for k,kind,date in [("r","supplier_return_note","2026-02-01"),("c","credit_note","2026-02-03")]}
        nodes={k:dict(holds=[],edges=[]) for k in docs}
        edge=["return_credit","c","suggested","out"]
        nodes["r"]["edges"]=[edge]
        self.assertEqual(split_returns(docs,nodes)[0]["direction"],"out")
        nodes["r"]["edges"].append(edge)
        self.assertFalse(split_returns(docs,nodes))
        nodes["r"]["edges"].pop()
        for edge[2] in ["blocked","rejected","stale"]:
            self.assertFalse(split_returns(docs,nodes))

    def test_learn_only_consistent_verified_purchases(self):
        docs={k:NS(extracted_data=dict(currency="EUR",line_items=[dict(description="Laser cutter")])) for k in "abc"}
        vouchers={k:NS(document_id=k,id=k,tally_voucher_id=k,voucher_type="Purchase",
                    approved_entries=[dict(ledger_name="Machinery",is_debit=True)]) for k in "ab"}
        catalog=dict(ledger_groups={"machinery":"Fixed Assets","repairs":"Indirect Expenses"})
        self.assertEqual(prior_treatment(docs,vouchers,{"a"},catalog)("c"),"")
        self.assertIn("Machinery",prior_treatment(docs,vouchers,{"a","b"},catalog)("c"))
        vouchers["a"].approved_entries[0]["ledger_name"]="Repairs"
        self.assertIn("differ",prior_treatment(docs,vouchers,{"a","b"},catalog)("c"))

    def test_vat_requires_supported_precision(self):
        self.assertEqual(tax_rate({"vat_rate":"7.50%"}),"7.5")
        for rate in ["nan","Infinity",0,-2,"7.555",100,None]:
            self.assertIsNone(tax_rate({"vat_rate":rate}))

    def test_warehouse_variant_requires_mapping(self):
        option=proposals({"Dépôt A":["x"]},{"godowns":["Dépôt-A"]},{})[0]
        self.assertEqual(option["suggestion"],"Dépôt-A")
        self.assertFalse(option["can_create"])
        self.assertFalse(option["target"])

    def test_secondary_symptoms_retained_under_their_cause(self):
        a,b=[dict(id=k,name=k) for k in "ab"]
        root=dict(code="ledger_missing",documents=[a],severity="review",message="Verify ledger")
        missing=dict(code="no_voucher",documents=[a,b],severity="open",message="Draft")
        result=grouped_findings([missing,root])
        self.assertEqual(result[0]["documents"],[b])
        self.assertEqual(result[1]["missing_drafts"],["a"])

    def test_confirmations_require_a_unique_current_allocation(self):
        from app.services.setup_closure import confirmable
        row=NS(id="id",kind="settlement_invoice",state="suggested",source_document_id="p",
               related_document_id="i",source_locator="allocation.0")
        link=dict(kind=row.kind,review_id="id",review_version="v",status="candidate",
                  confidence=95,source_locator=row.source_locator,review_status="suggested",
                  documents=[dict(id="p"),dict(id="i")])
        analysis=dict(relationships=[link],findings=[])
        self.assertTrue(confirmable(row,analysis,"v"))
        self.assertFalse(confirmable(row,analysis,"old"))
        analysis["relationships"].append(dict(link,review_id="other"))
        self.assertFalse(confirmable(row,analysis,"v"))
        analysis["relationships"][-1]["review_status"]="rejected"
        self.assertTrue(confirmable(row,analysis,"v"))
        analysis["findings"]=[dict(status="conflict",document=dict(id="i"))]
        self.assertFalse(confirmable(row,analysis,"v"))

    def test_quantity_precision_cannot_be_silently_reduced(self):
        from app.services.review_controls import require_dependencies
        from fastapi import HTTPException
        plan=dict(items=[dict(name="Flour",decimal_places=3)])
        with self.assertRaises(HTTPException):
            require_dependencies(plan,[NS(name="Flour",decimal_places=2)],[])
        require_dependencies(plan,[NS(name="Flour",decimal_places=3)],[])
