import unittest
from types import SimpleNamespace as NS
from xml.etree import ElementTree as ET

from fastapi import HTTPException
from app.services.batch_review import analyze_batch
from app.services.document_intelligence import assess
from app.services.ledger_import import compare
from app.services.review_controls import structured_issues, require_dependencies, expand_dependencies, affected_documents
from app.services.source_recovery import statement_from_text
from app.services.bill_ledger import validate_settlement


class Controls(unittest.IsolatedAsyncioTestCase):
    def test_supporting_notice_is_not_split(self):
        message="Retained as supporting evidence; it does not post a separate financial voucher."
        self.assertEqual([r["message"] for r in structured_issues([dict(message=message)]*2,lambda _: "workflow_review")],[message])

    def test_local_courier_policy(self):
        from app.services.expense_selection import SERVICE_ACCOUNTS
        from app.services.ai_extraction_service import _courier_ledger
        self.assertEqual(SERVICE_ACCOUNTS["courier"][1],"Indirect Expenses")
        self.assertIsNone(_courier_ledger(dict(vendor_name="Courier Ltd",line_items=[dict(description="Printer")])))
        self.assertIsNone(_courier_ledger(dict(description="Inbound freight")))
        self.assertEqual(_courier_ledger(dict(description="Local courier service")),"Courier Charges")
        row=dict(name="Courier Charges",group="Indirect Expenses",rate=None)
        record=NS(tally_name=row["name"],group="Direct Expenses",
            description="Prepared service expense account for verified creation on approved posting")
        saved={"courier charges":record}
        self.assertEqual(compare(row,{},saved)[0],"Create")
        record.description="Company policy"
        self.assertEqual(compare(row,{},saved)[0],"Conflict")

    def test_explicit_currency_recovery_and_hold(self):
        def doc(pk,kind,**fields):
            return NS(id=pk,file_name=pk,document_type=kind,extracted_data=dict(
                document_number=pk,total_amount=15,vendor_name="Alpine",**fields))
        invoice=doc("I-1","purchase_invoice",currency="EUR")
        payment=doc("P-1","payment_voucher",source_text_method="pdf_text",source_text="Amount EUR\n15.00",
                    settles_invoice_number="I-1")
        def chain():
            return analyze_batch([invoice,payment])["settlement_chains"][0]
        self.assertEqual(chain()["remaining"],"0.00")
        self.assertNotIn("currency",payment.extracted_data)
        payment.extracted_data["source_text"]+="\nCurrency USD"
        self.assertEqual(chain()["remaining"],"15.00")
        self.assertIn("currency",chain()["legs"][0]["reason"])
        payment.extracted_data.update(source_text="Amount EUR\n15.00",corrected_fields=["currency"])
        self.assertEqual(chain()["remaining"],"15.00")

    def test_bank_fee_requires_matching_printed_table(self):
        text=("Bank ledger: West Bank\nPeriod: 2026-04-01 to 2026-04-30\nOpening balance EUR 100.00\n"
              "Date Reference Credit Debit Balance\nApr 02 F-1 0.00 15.00 85.00\nClosing balance EUR 85.00")
        bank=NS(id="B",file_name="B",extracted_data=dict(document_type="bank_statement",source_text_method="pdf_text",
                source_text=text,**statement_from_text(text)))
        fee=NS(id="F",file_name="F",extracted_data=dict(document_type="bank_charges_voucher",document_number="F-1",
               document_date="2026-04-02",source_text_method="pdf_text",total_amount=15,
               source_text="Reference: F-1 | Date: 2026-04-02\nAccount\nCharge EUR\nWest Bank\n15.00"))
        self.assertTrue(analyze_batch([bank,fee])["bank_movements"][0]["corroborated"])
        fee.extracted_data.update(bank_account="East Bank")
        self.assertFalse(analyze_batch([bank,fee])["bank_movements"][0]["corroborated"])
    def test_scanned_cell_requires_complete_coverage(self):
        source = "Bench /\nfixed asset\n1\n250.00"
        data = dict(document_type="purchase_invoice",source_text_method="textract",source_text=source,
                    source_text_coverage=dict(complete=True,total_pages=1),
                    line_items=[dict(description="Bench / fixed asset",quantity=1,unit_price=250)])
        rows = [dict(text=s,page=1,confidence=98) for s in source.splitlines()]
        def score():
            return next(r["strength"] for r in assess(data,dict(format="scan"),rows)["fields"]
                        if r["field"]=="line_items.0.description")
        self.assertGreaterEqual(score(),95)
        rows[0]["page"]=2
        self.assertEqual(score(),0)
        rows[0].update(page=1,confidence=53)
        self.assertEqual(score(),0)
        rows[0]["confidence"]=99
        data["source_text_coverage"]["complete"]=False
        self.assertEqual(score(),0)

    def test_signed_and_withdrawal_layouts(self):
        text = ("Bank ledger: Example\nPeriod: 2026-04-01 to 2026-04-30\nOpening balance AED 100.00\n"
                "Posting Date Ref Signed Amount Running Balance\n15/04/2026 R1 -10.00 90.00\nClosing balance AED 90.00")
        result = statement_from_text(text)
        self.assertEqual(result["transactions"][0]["debit"],"10.00")
        other = text.replace("Signed Amount","Withdrawals Deposits").replace("-10.00","10.00 0.00")
        self.assertEqual(statement_from_text(other)["closing_balance"],"90.00")
        self.assertIsNone(statement_from_text(text.replace("15/04","03/04").replace("04-01","01-01")))
        self.assertIsNone(statement_from_text(text.replace("90.00","80.00")))

    def test_ambiguous_allocation(self):
        def make(pk, kind, **data):
            return NS(id=pk,file_name=pk,document_type=kind,extracted_data=dict(
                document_number="A1",total_amount=20,currency="AED",vendor_name="Other",**data))
        docs=[make("a","purchase_invoice"),make("b","supplier_credit_note"),
              make("c","payment_voucher",settlement_allocations=[dict(reference="A1",amount=20)])]
        result=analyze_batch(docs)
        self.assertIn("reference_collision",[r["code"] for r in result["findings"]])
        self.assertFalse(any(r["documents"][0]["id"]=="c" for r in result["relationships"]))

    async def test_repeated_bill_blocked_before_db(self):
        row=dict(ledger_name="Shop",bill_ref="R1",is_debit=True,amount=10)
        with self.assertRaises(HTTPException):
            await validate_settlement(None,None,NS(voucher_type="Payment",party_name="Shop",
                                                    approved_entries=[row,{**row,"bill_ref":" r1 "}]))

    def test_company_specific_overlap(self):
        row=dict(name="Equipment Repairs Expense",group="Indirect Expenses",rate=None)
        ledger=ET.fromstring('<LEDGER NAME="Repair of Equipment"><PARENT>Indirect Expenses</PARENT></LEDGER>')
        self.assertEqual(compare(row,{"repair of equipment":ledger},{})[0],"Conflict")
        self.assertEqual(compare(row,{},{})[0],"Create")
        self.assertEqual(compare({**row,"name":"Office Equipment Repairs"},{"repair of equipment":ledger},{})[0],"Create")

    def test_issue_identity(self):
        issues=structured_issues([dict(message="Ledger 'A' is missing. Check setup"),
                                  dict(message="Ledger 'A' not found; Ledger 'B' not found")],lambda _: "workflow_review")
        self.assertEqual([r["subject"] for r in issues],["A","B"])
        self.assertEqual(issues[0]["fields"],["ledger_name"])

    def test_required_warehouse_and_transitive_dependents(self):
        plan=dict(items=[dict(name="Stock",warehouses=[dict(name="Depot",verified=False)],sources=["a.pdf"])],
                  ledgers=[],parties=[],source_files={"a":"a.pdf","b":"b.pdf","c":"c.pdf"})
        with self.assertRaises(HTTPException):
            require_dependencies(plan,[NS(name="Stock")],[])
        require_dependencies(plan,[NS(name="Stock")],[dict(source="Depot")])
        seed=affected_documents(plan,dict(items=[dict(name="Stock")]),None)
        self.assertEqual(seed,["a"])
        docs=[NS(id="a",extracted_data=dict(document_number="I1")),
              NS(id="b",extracted_data=dict(related_invoice_number="I1",document_number="C2")),
              NS(id="c",extracted_data=dict(settles_invoice_number="C2")),
              NS(id="d",extracted_data=dict(document_number="OTHER"))]
        self.assertEqual(expand_dependencies(docs,seed,"abcd"),docs[:3])
        self.assertIsNone(affected_documents(plan,dict(items=[dict(name="unknown")]),None))
