import unittest
from datetime import datetime, date
from types import SimpleNamespace as NS

from app.services.decision_engine import asset_resolved
from app.services.extended_accounting import AccountingTerms, prepare_source, source_hash, finish_suggestion
from app.services.review_controls import structured_issues
from app.services.setup_closure import grouped_findings, inventory_actions, missing_drafts
from app.services.statement_drafts import printed_proof, statement_status, proposal
from app.services.source_recovery import statement_from_text
from app.services.continuous_checks import assess
from app.services.master_catalog import build_setup
from app.models.voucher import Voucher
from test_continuous_validation import company, invoice


def bank_data():
    text = """Account holder: Example
Bank ledger: Trading Bank
Statement period: 2026-04-01 to 2026-04-30
Opening balance AED 100.00
Date Reference Debit Credit Balance
2026-04-02 B1 10.00 0.00 90.00
2026-04-03 B2 0.00 5.00 95.00
Closing balance AED 95.00"""
    return dict(statement_from_text(text), document_type="bank_statement",
                source_text_method="pdf_text", source_text=text)


def setup(company):
    catalog = dict(company="Example", company_guid="guid", synced_at=datetime.utcnow().isoformat(),
                   stock_items=[],stock_groups=["Primary"], units=[],unit_precision={},godowns=[],
                   ledger_names=["Trading Bank"],ledger_groups={"trading bank":"Bank Accounts"})
    company.tally_setup=build_setup(company,catalog)


class DependencyClosure(unittest.TestCase):
    def test_labels_and_counts(self):
        c=company()
        setup(c)
        docs=[invoice(str(i),document_number=str(i)) for i in range(3)]
        vouchers=[Voucher(id=d.id,tenant_id="t",client_id="c",document_id=d.id,status="draft",
            voucher_type="Purchase",amount=105,currency="AED",ledger_entries=[
                dict(ledger_name="Trade & Co LLC",amount=105,is_debit=False),
                dict(ledger_name="Input VAT 5%",amount=105,is_debit=True)]) for d in docs]
        rows=assess(c,docs,vouchers,[],[],[],[])["findings"]
        gaps=[r for r in rows if r["code"]=="ledger_missing"]
        self.assertEqual(len(gaps),2)
        for name in ("Trade & Co LLC","Input VAT 5%"):
            row=next(r for r in gaps if name in r["message"])
            self.assertEqual((row["occurrences"],row["events"]),(3,1))

    def test_legacy_codes_and_separate_pending_list(self):
        issues=structured_issues([dict(code="workflow_review_review",message="Different return and credit dates"),
                                  dict(message="Check evidence")],lambda message:"workflow_review")
        self.assertEqual([r["code"] for r in issues],["split_return","workflow_review"])
        doc=dict(id="a",name="a.pdf",position=0)
        rows=[dict(code="no_voucher",message="Waiting",severity="open",documents=[doc]),
              dict(code="capitalization_review",message="Check policy",severity="review",documents=[doc])]
        self.assertEqual(missing_drafts(rows),[{**doc,"reasons":["Check policy"]}])
        self.assertEqual(len(grouped_findings(rows)),1)

    def test_unit_and_location_scope(self):
        def stock(key,unit,place):
            return dict(code="stock_master",documents=[dict(id=key)],stock_context=["Bolt",unit,place])
        rows=inventory_actions([stock("a","pcs","South"),stock("b","pcs",None),stock("c","kg","South"),
            dict(code="stock_unit_mapping",severity="review",documents=[dict(id="a"),dict(id="z")]),
            dict(code="stock_shortfall",severity="review",documents=[dict(id="a")])])
        self.assertEqual(rows[0]["locations"],["South","unassigned"])
        self.assertEqual(rows[1]["message"],rows[0]["message"])
        self.assertNotEqual(rows[2]["message"],rows[0]["message"])
        self.assertEqual(rows[3]["documents"],[dict(id="z")])
        self.assertEqual(rows[4]["code"],"stock_shortfall")

    def test_asset_choice_requires_policy_correct_group_and_current_source(self):
        c=company()
        setup(c)
        doc=invoice(buyer_name=c.name,vendor_name="Independent Supplier",verified_declared_side="supplier_invoice",line_items=[dict(description="Equipment for internal use",quantity=1,amount=100)])
        cat=dict(ledger_names=["Plant"],ledger_groups={"plant":"Fixed Assets"})
        from app.services.extended_accounting import check_asset_approval
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):
            check_asset_approval(doc,c,NS(accounting_context=None))
        with self.assertRaises(ValueError):
            AccountingTerms(asset_treatment="capitalize",reviewed_expense_ledger="Plant")
        terms=AccountingTerms(asset_treatment="capitalize",reviewed_expense_ledger="Plant",asset_basis="Equipment policy")
        doc.accounting_review=dict(terms=terms.model_dump(mode="json"),source_hash=source_hash(doc),
            source_hash_version=3,tenant_id="t",client_id="c",company_guid="guid")
        data,context=prepare_source(doc.extracted_data,terms)
        self.assertEqual(data["default_expense_ledger"],"Plant")
        self.assertTrue(asset_resolved(doc,c,cat,[]))
        from app.services.ai_extraction_service import suggest_voucher_entries
        suggestion=finish_suggestion(suggest_voucher_entries(data,own_company=c.name),data,terms,context)
        voucher=NS(voucher_type="Purchase",ledger_entries=suggestion["entries"],approved_entries=None,
                   accounting_context=context,stock_items=[],amount=105,currency="AED",tax_amount=5)
        check_asset_approval(doc,c,voucher)
        from app.services.extended_accounting import validate_context
        validate_context(doc,c,voucher)
        self.assertTrue(asset_resolved(doc,c,cat,[voucher]),suggestion)
        voucher.ledger_entries[0]["ledger_name"]="Changed"
        self.assertFalse(asset_resolved(doc,c,cat,[voucher]))
        c.tally_setup["catalog"].update(cat)
        report=assess(c,[doc],[],[],[],[],[])
        self.assertEqual(report["checks"]["asset_decisions_verified"],1)
        self.assertEqual(report["setup_plan"]["missing_drafts"][0]["id"],doc.id)
        with self.assertRaises(ValueError):
            finish_suggestion(dict(voucher_type="Purchase",entries=[],stock_items=[]),data,terms,context)
        cat["ledger_groups"]["plant"]="Indirect Expenses"
        self.assertFalse(asset_resolved(doc,c,cat,[]))
        cat["ledger_groups"]["plant"]="Fixed Assets"
        doc.extracted_data["vendor_name"]="Changed"
        self.assertFalse(asset_resolved(doc,c,cat,[]))
        doc.extracted_data["line_items"].append(dict(description="Goods"))
        with self.assertRaises(ValueError):
            prepare_source(doc.extracted_data,terms)

    def test_printed_bank_proof_and_overlap(self):
        c=company()
        setup(c)
        doc=invoice()
        doc.extracted_data=bank_data()
        self.assertTrue(printed_proof(c,doc))
        preview=proposal(c,doc)
        args=(c,doc,preview,dict(complete=True))
        cat=c.tally_setup["catalog"]
        self.assertIsNone(statement_status(*args,cat,[]))
        self.assertIn("ledger",statement_status(*args,{},[]))
        bank=NS(bank_account="Trading Bank",period_start=date(2026,4,30),period_end=date(2026,5,1))
        self.assertIn("overlapping",statement_status(*args,cat,[bank]))
        doc.extracted_data["transactions"][0]["reference"]="changed"
        self.assertFalse(printed_proof(c,doc))
        doc.extracted_data=bank_data()
        c.tally_company="Other"
        self.assertFalse(printed_proof(c,doc))
