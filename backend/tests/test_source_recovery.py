import unittest
from types import SimpleNamespace

from app.services.source_recovery import recover_source, statement_from_text
from app.services.ai_extraction_service import suggest_voucher_entries
from app.services.batch_review import analyze_batch
from app.services.delivery_allocation import _matches_stock
from app.services.line_classification import stock_label
from app.services.linked_tally import _unique_inventory_match, _quantity_fits


OUR = "123456789012345"
THEIR = "876543210987654"
PAYMENT = f"""PETTY CASH PAYMENT VOUCHER
Issued by
Issued to
Orchid LLC
TRN: {OUR}
Post Express LLC
Office 11
TRN: {THEIR}
Payment method
Amount AED
Cash
17.25
Against document: INV-771
Account: Petty Cash West"""
STATEMENT = """Bank statement
Period: 2025-12-20 to 2026-01-10
Opening balance USD 1,000.00
Date Reference Debit Credit Balance
Dec 27 INV-1 42.50 0.00 957.50
Jan 02 REF-1 0.00 3.00 960.50
Closing balance USD 960.50"""


def source(**fields):
    return {**dict(source_text_method="pdf_text", source_text=PAYMENT,
                   document_type="petty_cash", vendor_name="Orchid LLC",
                   buyer_name="Post Express LLC", vendor_trn=OUR, buyer_trn=THEIR), **fields}


class SourceRecoveryTests(unittest.TestCase):
    def test_missing_rate_requires_printed_line_and_matching_subtotal(self):
        from app.services.source_recovery import recover_single_rate
        row=dict(description="Machine tool",unit="pcs",quantity="2",amount="140.50")
        original=source(document_type="credit_note",line_items=[row],currency="EUR",source_text=
            "Qty Rate EUR VAT % Net EUR Machine tool / pcs / batch L1 2 70.25 5 140.50 Subtotal EUR 140.50")
        self.assertEqual(recover_single_rate(original)["line_items"][0]["unit_price"],"70.25")
        for change in (dict(quantity="1"),dict(amount="100"),dict(unit_price="20")):
            modified=dict(original,line_items=[dict(row,**change)])
            self.assertEqual(recover_single_rate(modified),modified)
        corrected=dict(original,corrected_fields=["line_items.0.amount"])
        self.assertEqual(recover_single_rate(corrected),corrected)

    def test_identity_repair_preserves_readings_and_rechecks_only_flagged_fields(self):
        original = source(document_type="supplier_return_note", vendor_trn=OUR+"5", buyer_trn=None,
                          trn_review=[{"field": "vendor_trn"}])
        fixed = recover_source(original, OUR)
        self.assertEqual((fixed["vendor_trn"], fixed["buyer_trn"]), (OUR, THEIR))
        self.assertEqual(fixed["model_values"], {"vendor_trn": OUR+"5", "buyer_trn": None})
        self.assertFalse(fixed["trn_review"])
        self.assertEqual(recover_source(fixed, OUR), fixed)
        self.assertEqual(original["vendor_trn"], OUR+"5")

    def test_no_recovery_on_ambiguous_or_protected_source(self):
        for patch in (dict(source_text=PAYMENT+"\nTRN: "+THEIR), dict(source_text_method="textract"),
                      dict(corrected_fields=["vendor_trn"]), dict(buyer_name="Other LLC"),
                      dict(vendor_trn="923456789012345"), dict(_reviewed_tax=True),
                      dict(extraction_coverage={"complete": False})):
            data = source(**{"vendor_trn": OUR+"5", "document_type": "receipt", **patch})
            self.assertEqual(recover_source(data, OUR), data)
        held = recover_source(source(), "222222222222222")
        self.assertTrue(held.pop("settlement_reference_review"))
        self.assertEqual(held, source())

    def test_labelled_petty_cash_amount_requires_one_consistent_method(self):
        text=PAYMENT.replace("Payment method\nAmount AED\nCash\n17.25","Payment method: Cash\nAmount: AED 17.25")
        self.assertTrue(recover_source(source(source_text=text),OUR)["petty_cash_verified"])
        for extra in ("\nAmount: AED 22.00","\nAccount: Cash"):
            self.assertFalse(recover_source(source(source_text=text+extra),OUR).get("petty_cash_verified"))

    def test_cash_settlement_and_ledger(self):
        fixed = recover_source(source(), OUR)
        self.assertEqual(fixed["vendor_trn"], THEIR)
        self.assertEqual(fixed["buyer_trn"], OUR)
        self.assertEqual(recover_source(fixed, OUR), fixed)
        proposal = suggest_voucher_entries(fixed, "Orchid LLC")
        self.assertEqual(proposal["voucher_type"], "Payment")
        self.assertEqual([e["ledger_name"] for e in proposal["entries"]], ["Post Express LLC", "Petty Cash West"])
        self.assertEqual(proposal["entries"][0]["bill_ref"], "INV-771")
        self.assertEqual(proposal["total_amount"], 17.25)

    def test_disputed_cash_source_cannot_fall_back_to_generic_cash(self):
        for patch in (dict(total_amount=19), dict(settles_invoice_number="INV-8"),
                      dict(bank_account="Bank"), dict(payment_method="cheque"),
                      dict(settlement_allocations=[dict(reference="INV-771", amount=12)])):
            fixed = recover_source(source(document_type="payment_voucher", **patch), OUR)
            self.assertIn("settlement_reference_review", fixed)

    def test_statement_dates_direction_and_balance(self):
        result = statement_from_text(STATEMENT)
        self.assertEqual([r["date"] for r in result["transactions"]], ["2025-12-27", "2026-01-02"])
        self.assertEqual(result["transactions"][0]["debit"], "42.50")
        self.assertEqual(result["closing_balance"], "960.50")
        for old, new in (("957.50", "999.99"), ("USD 960.50", "EUR 960.50"),
                         ("Jan 02", "Jan 11"), ("Jan 02", "unparsed\nJan 02"),
                         ("42.50 0.00", "43.50 1.00"), ("USD 960.50", "USD 970.50")):
            self.assertIsNone(statement_from_text(STATEMENT.replace(old, new)))

    def test_conflicting_statement_is_quarantined(self):
        data = dict(document_type="bank_statement", source_text_method="pdf_text", source_text=STATEMENT)
        fixed = recover_source(data, OUR)
        self.assertEqual(len(fixed["transactions"]), 2)
        self.assertEqual(recover_source(fixed, OUR), fixed)
        disputed = recover_source({**data, "transactions": fixed["transactions"][:1]}, OUR)
        self.assertIn("statement_review", disputed)
        doc = SimpleNamespace(id="stmt", document_type="bank_statement", file_name="account.pdf",
                              extracted_data=disputed, declared_side=None)
        report = analyze_batch([doc])
        self.assertIn("statement_review", [r["code"] for r in report["findings"]])

    def test_cash_never_matches_a_bank_movement(self):
        statement = recover_source(dict(document_type="bank_statement", source_text_method="pdf_text",
                                        source_text=STATEMENT), OUR)
        payment = dict(document_type="payment_voucher", document_number="INV-1", total_amount=42.50,
                       payment_method="cash", currency="USD")
        def analyze():
            return analyze_batch([SimpleNamespace(id=str(i), document_type=row["document_type"],
                                  file_name=f"{i}.pdf", extracted_data=row, declared_side=None)
                                  for i, row in enumerate([statement, payment])])["relationships"]
        self.assertFalse(any(r["kind"] == "bank_transaction" for r in analyze()))
        payment["payment_method"] = "transfer"
        match = next(r for r in analyze() if r["kind"] == "bank_transaction")
        self.assertTrue(any("Dec 27 INV-1" in (r.get("text") or "") for r in match["evidence"]))

    def test_inventory_codes_and_quantities(self):
        line = dict(item_code="Z_91", description="Workshop cable reel")
        self.assertEqual(stock_label(line, "Z_91\nWorkshop cable reel"), "Z_91 Workshop cable reel")
        self.assertEqual(stock_label(line, "Z_92 Workshop cable reel"), "Workshop cable reel")
        self.assertTrue(_matches_stock(line, dict(name="Z-91 cable reel"), {}))
        self.assertFalse(_matches_stock(line, dict(name="Z-92 cable reel"), {}))
        self.assertFalse(_matches_stock(line, dict(name="Z-91 pipe fitting"), {}))
        self.assertFalse(_matches_stock(dict(description="Blue / Pcs"), dict(name="Red / Pcs"), {}))
        self.assertTrue(_matches_stock(dict(description="Local label"), dict(name="Approved"), {"local label": "Approved"}))
        def choose(names):
            return _unique_inventory_match("Z-91 Workshop cable reel", names, "stock_items")
        self.assertEqual(choose(["Z-91 cable reel"]), "Z-91 cable reel")
        self.assertIsNone(choose(["Z-91 cable reel", "Z-91 other reel"]))
        self.assertFalse(_quantity_fits("1.5", 0))
        self.assertTrue(_quantity_fits("1.5", 1))
        self.assertFalse(_quantity_fits("NaN", 2))
