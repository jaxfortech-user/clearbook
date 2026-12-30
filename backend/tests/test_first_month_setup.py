"""A company's first month: clean addresses, the owner's money, and a bank fee with VAT."""
import unittest
from types import SimpleNamespace

from app.services.ai_extraction_service import suggest_voucher_entries
from app.services.bookkeeping_policy import capital_receipt
from app.services.master_proposals import propose
from app.services.party_resolution import resolve_side

OWN, OTHER = "100000048260400", "100000048260402"
COMPANY = "Juniper Cove Kitchenware Trading LLC"
HEAD = f"{COMPANY}\nUnit 27, Al Quoz 3, Dubai, UAE\nTRN: {OWN}\n"


def invoice(number, day):
    return (HEAD + f"Tax invoice\n{number}\n{day}\nISSUED TO\nSilver Palm Catering LLC\nOffice 34, Al Barsha, Dubai, UAE\n"
            f"TRN: {OTHER}\nDate of supply: {day} / DN-{number} / Dubai, UAE\nGoods or services\nSpatula\n10\nPcs\n16.00\n160.00\n8.00")


CAPITAL = (HEAD + "Capital contribution receipt\nRC-1\n01 Apr 2026\nField\nDetails\nReceived from\nOwner - Juniper Cove\nAmount AED\n65,000.00\n"
           "Method\nBank transfer\nAccount\nOasis Test Bank - 407\nOffset ledger\nOwner Capital\nInitial funding by the owner. No sales invoice or VAT.")


def capital(**changes):
    return {**dict(document_type="receipt", source_text=CAPITAL, source_text_method="pdf_text", document_number="RC-1", document_date="2026-04-01",
                   total_amount=65000, currency="AED", bank_account="Oasis Test Bank - 407", buyer_name="Owner - Juniper Cove"), **changes}


class Addresses(unittest.TestCase):
    def test_a_supply_line_is_not_part_of_the_address(self):
        found = resolve_side(invoice("SI-2", "12 Apr 2026"), OWN)
        self.assertEqual((found["counterparty_address"], found["counterparty_city"], found["counterparty_country"]),
                         ("Office 34, Al Barsha", "Dubai", "UAE"))

    def test_an_address_printed_after_the_tax_number_is_kept(self):
        for line in ("Office 34, Al Barsha, Dubai, UAE", "Address: Office 34, Al Barsha, Dubai, UAE", "Plot 12, 2nd Street, Sharjah, UAE"):
            text = HEAD + f"Tax invoice\nISSUED TO\nSilver Palm Catering LLC\nTRN: {OTHER}\n{line}\nQty"
            self.assertIn(resolve_side(text, OWN)["counterparty_city"], ("Dubai", "Sharjah"), line)


class OwnerCapital(unittest.TestCase):
    def test_the_owners_money_is_capital(self):
        self.assertEqual(capital_receipt(capital()), "Owner Capital")
        entries = suggest_voucher_entries(capital(), COMPANY)["entries"]
        self.assertEqual([(e["ledger_name"], e["is_debit"], e["amount"], e.get("bill_ref")) for e in entries],
                         [("Oasis Test Bank - 407", True, 65000, None), ("Owner Capital", False, 65000, None)])

    def test_other_receipts_are_unchanged(self):
        for changes in (dict(source_text=CAPITAL.replace("Capital contribution receipt", "Receipt voucher")),
                        dict(settles_invoice_number="SI-2"), dict(document_type="payment_voucher"),
                        dict(source_text=CAPITAL.replace("Offset ledger\nOwner Capital", "Offset ledger\nSales Account")),
                        dict(source_text=CAPITAL.replace("Capital contribution receipt", "Receipt for Capital Contribution Tours LLC"))):
            self.assertIsNone(capital_receipt(capital(**changes)), changes.keys())
        entries = suggest_voucher_entries(capital(source_text=HEAD + "Receipt voucher", buyer_name="Silver Palm Catering LLC"), COMPANY)["entries"]
        self.assertEqual(entries[1]["ledger_name"], "Silver Palm Catering LLC")

    def test_masters_ask_for_the_capital_account_and_one_clean_customer(self):
        client = SimpleNamespace(id="c", tenant_id="t", name=COMPANY, tally_company=COMPANY, trn=OWN, tally_inventory_mappings={})
        sale = lambda n, day: SimpleNamespace(id=n, client_id="c", tenant_id="t", file_name=n + ".pdf", document_type="sales_invoice",
            declared_side="our_sales_invoice", confidence_score=.96, extracted_data=dict(document_type="sales_invoice", source_text=invoice(n, day),
                source_text_method="pdf_text", document_number=n, vendor_name=COMPANY, vendor_trn=OWN, buyer_name="Silver Palm Catering LLC",
                buyer_trn=OTHER, subtotal=160, vat_amount=8, total_amount=168, currency="AED",
                line_items=[dict(description="Spatula", quantity=10, unit="Pcs", unit_price=16, amount=160, vat_rate=5)]))
        receipt = SimpleNamespace(id="rc", client_id="c", tenant_id="t", file_name="RC-1.pdf", document_type="receipt",
                                  declared_side="our_receipt_voucher", confidence_score=.96, extracted_data=capital())
        catalog = dict(company_guid="g", units=["Pcs"], unit_precision={"Pcs": 0}, stock_groups=[], stock_items=[])
        result = propose(client, catalog, {}, {}, [], [sale("SI-2", "12 Apr 2026"), sale("SI-6", "20 Apr 2026"), receipt], [], [])
        party, = result["parties"]
        self.assertEqual((party["data"]["name"], party["data"]["address"], party["data"]["city"]),
                         ("Silver Palm Catering LLC", "Office 34, Al Barsha", "Dubai"))
        self.assertFalse([w for w in result["warnings"] if "differing" in w])
        account, = [r for r in result["ledgers"] if r["group"] == "Capital Account"]
        self.assertEqual((account["name"], account["selected"], account["source"]), ("Owner Capital", True, "RC-1.pdf"))
        self.assertFalse([r for r in result["ledgers"] if "Owner -" in r["name"]])


if __name__ == "__main__":
    unittest.main()
