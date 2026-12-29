"""Service income, bank fees and stock families are proposed the same way for every company."""
import unittest
from collections import Counter
from datetime import date
from decimal import Decimal
from types import SimpleNamespace as NS
from xml.etree import ElementTree as ET

from app.api.v1.tally import _build_voucher_xml
from app.services.ai_extraction_service import suggest_voucher_entries
from app.services.expense_selection import SERVICE_INCOME, service_income, service_income_ledger
from app.services.master_evidence import statement_fee
from app.services.master_proposals import propose
from app.services.source_decisions import category_hint
from app.services.trading_details import StockLine, normalize_stock_items

OWN, CUSTOMER = "100000000000001", "100000000000002"


def ledger(name, group):
    return ET.fromstring(f'<LEDGER NAME="{name}"><PARENT>{group}</PARENT></LEDGER>')


def client(*chart, **setup):
    groups = {name.casefold(): group for name, group in chart}
    return NS(id="c", tenant_id="t", name="Workshop", tally_company="Workshop", trn=OWN, tally_inventory_mappings={},
              tally_setup=dict(company_guid="g", catalog=dict(company_guid="g", company="Workshop",
                               ledger_names=[name for name, _ in chart], ledger_groups=groups, **setup)))


def sale(*lines, **changes):
    net = sum(line["amount"] for line in lines)
    data = dict(document_type="sales_invoice", invoice_subtype="item_invoice", vendor_name="Workshop",
                buyer_name="Orchid Couriers", vendor_trn=OWN, buyer_trn=CUSTOMER, currency="AED", subtotal=net, vat_rate=5,
                vat_amount=round(net * .05, 2), total_amount=round(net * 1.05, 2), line_items=list(lines),
                source_text=f"Workshop\nTRN: {OWN}\nBill to: Orchid Couriers\nTRN: {CUSTOMER}\n" +
                "\n".join(f"{l['description']} {l['quantity']} {l['unit']} {l['amount']}" for l in lines))
    return {**data, **changes}


PART = dict(description="Oil filter OF-220", quantity=2, unit="Pcs", unit_price=35, amount=70)
LABOUR = dict(description="Vehicle service labour", quantity=1, unit="Job", unit_price=180, amount=180)
NEW = ("Cash", "Cash-in-Hand"), ("Profit & Loss A/c", "Primary")


class ChoiceTests(unittest.TestCase):
    def test_new_company_gets_a_default_and_existing_chart_wins(self):
        self.assertEqual(service_income(NEW), (SERVICE_INCOME, []))
        sales = ("Sales Account", "Sales Accounts")
        self.assertEqual(service_income([*NEW, sales])[0], None)
        for own in (("Labour Income", "Direct Incomes"), ("Consulting Fees", "Sales Accounts"),
                    ("Workshop Services", "Indirect Incomes")):
            self.assertEqual(service_income([*NEW, sales, own])[0], own)

    def test_expenses_and_deferred_income_are_not_service_income(self):
        rows = [("Service Charges", "Indirect Expenses"), ("Professional Fees", "Indirect Expenses"),
                ("Deferred Service Income", "Sales Accounts"), ("Service Return", "Sales Accounts")]
        self.assertEqual(service_income(rows)[0], None)

    def test_several_accounts_are_not_guessed(self):
        rows = [("Repair Service Income", "Sales Accounts"), ("Consulting Income", "Sales Accounts")]
        account, matches = service_income(rows)
        self.assertIsNone(account); self.assertEqual(len(matches), 2)
        self.assertEqual(service_income([*rows, ("Service Revenue", "Sales Accounts")])[0], SERVICE_INCOME)

    def test_only_the_verified_company_catalog_is_used(self):
        self.assertEqual(service_income_ledger(client(*NEW)), "Service Revenue")
        other = client(*NEW); other.tally_setup["catalog"]["company_guid"] = "other"
        self.assertIsNone(service_income_ledger(other))
        self.assertIsNone(service_income_ledger(client(*NEW, ledger_names_unavailable=True)))
        self.assertIsNone(service_income_ledger(NS(tally_setup=None, tally_company="Workshop")))


class VoucherTests(unittest.TestCase):
    def credits(self, data):
        result = suggest_voucher_entries(data, "Workshop")
        self.assertFalse(result.get("needs_review"))
        self.assertEqual(sum(Decimal(str(e["amount"])) * (1 if e["is_debit"] else -1) for e in result["entries"]), 0)
        totals = Counter()
        for e in result["entries"]:
            if not e["is_debit"]:
                totals[e["ledger_name"]] += Decimal(str(e["amount"]))
        return result, dict(totals)

    def test_mixed_sale_separates_goods_and_labour_in_the_tally_voucher(self):
        result, totals = self.credits(sale(PART, LABOUR, service_income_ledger="Service Revenue"))
        self.assertEqual(totals, {"Sales Account": 70, "Service Revenue": 180, "Output VAT 5%": Decimal("12.5")})
        stock = [StockLine.model_validate(s).model_dump(mode="json")
                 for s in normalize_stock_items(result["stock_items"], "Sales")]
        voucher = ET.fromstring(_build_voucher_xml("Workshop", "Sales", date(2026, 5, 6), "", result["entries"],
                                stock_items=stock, invoice_subtype="item_invoice")).find(".//VOUCHER")
        direct = {e.findtext("LEDGERNAME"): abs(Decimal(e.findtext("AMOUNT"))) for e in voucher.findall("LEDGERENTRIES.LIST")}
        self.assertEqual(direct["Service Revenue"], 180)
        self.assertNotIn("Sales Account", direct)
        goods, = voucher.findall("ALLINVENTORYENTRIES.LIST/ACCOUNTINGALLOCATIONS.LIST")
        self.assertEqual((goods.findtext("LEDGERNAME"), abs(Decimal(goods.findtext("AMOUNT")))), ("Sales Account", 70))

    def test_pure_service_goods_only_and_no_account(self):
        self.assertEqual(self.credits(sale(LABOUR, service_income_ledger="Consulting Fees"))[1]["Consulting Fees"], 180)
        self.assertNotIn("Service Revenue", self.credits(sale(PART, service_income_ledger="Service Revenue"))[1])
        self.assertEqual(self.credits(sale(PART, LABOUR, service_income_ledger=None))[1]["Sales Account"], 250)


class ProposalTests(unittest.TestCase):
    def propose(self, *docs, chart=()):
        nodes = {name.casefold(): ledger(name, group) for name, group in chart}
        catalog = dict(company_guid="g", units=[], unit_precision={}, stock_items=[], stock_groups=["Primary"])
        rows = [NS(id=str(i), client_id="c", file_name=f"{i}.pdf", confidence_score=.96, declared_side=side,
                   document_type=data["document_type"], extracted_data=data) for i, (side, data) in enumerate(docs)]
        return propose(client(*NEW), catalog, nodes, {}, [], rows, [], [])

    def rows(self, result):
        return {row["name"]: row for row in result["ledgers"]}

    def test_goods_and_labour_need_two_income_accounts(self):
        docs = [("our_sales_invoice", sale(LABOUR, PART, invoice_number="1")),
                ("our_sales_invoice", sale(PART, LABOUR, invoice_number="2"))]
        rows = self.rows(self.propose(*docs))
        for name in ("Sales Account", "Service Revenue"):
            self.assertEqual((rows[name]["group"], rows[name]["purpose"]), ("Sales Accounts", "Required by documents"))
            self.assertEqual(rows[name]["sources"], ["0.pdf", "1.pdf"])

    def test_existing_company_is_offered_the_split_but_not_blocked(self):
        rows = self.rows(self.propose(("our_sales_invoice", sale(PART, LABOUR)), chart=[("Sales Account", "Sales Accounts")]))
        self.assertEqual(rows["Service Revenue"]["purpose"], "Optional starter")
        self.assertFalse(rows["Service Revenue"]["selected"])

    def statement(self, *transactions, **changes):
        text = "Bank ledger: North Bank - 1\n" + "\n".join(str(t["description"]) for t in transactions)
        return "", dict(document_type="bank_statement", bank_account="North Bank - 1", currency="AED",
                        transactions=list(transactions), source_text=text, source_text_method="pdf_text", **changes)

    def test_statement_fee_proposes_bank_charges(self):
        fee = dict(description="Monthly fee incl VAT", reference="BANK-FEE", debit=15.75, credit=0)
        paid = dict(description="Atlas Motor Parts LLC", reference="PV-1", debit=1000, credit=0)
        rows = self.rows(self.propose(self.statement(paid, fee)))
        self.assertEqual(rows["Bank Charges"]["purpose"], "Required by documents")
        self.assertTrue(rows["Bank Charges"]["selected"])
        rows = self.rows(self.propose(self.statement(paid)))
        self.assertEqual(rows["Bank Charges"]["purpose"], "Optional starter")
        rows = self.rows(self.propose(self.statement(fee), chart=[("Bank Fees", "Indirect Expenses")]))
        self.assertNotIn("Bank Charges", rows)

    def test_fee_wording(self):
        def fee(text, debit=5, ref=None):
            return statement_fee(dict(transactions=[dict(description=text, reference=ref, debit=debit)]))
        for text in ("OTB-FEE-2604 / Account service fee incl. VAT", "Bank charges", "Wire transfer fee", "Monthly fee"):
            self.assertTrue(fee(text), text)
        for text in ("Etisalat monthly charges", "Management fee - Bay Arch", "School fees", "To Fee Fi LLC"):
            self.assertIsNone(fee(text), text)
        self.assertIsNone(fee("Bank charges reversed", debit=0))


class StockFamilyTests(unittest.TestCase):
    def test_common_products_get_one_family(self):
        for name, group in {"Engine oil 5W-30": "Lubricants", "Oil filter OF-220": "Spare Parts",
                            "Brake pad kit BP-14": "Spare Parts", "Drive belt DB-8": "Spare Parts",
                            "Corrugated carton small": "Packaging", "PVC pressure pipe 25 mm": "Plumbing Supplies"}.items():
            self.assertEqual(category_hint(name), group)
        for name in ("Olive oil 1 L", "Leather belt", "Coffee filter", "Ceramic serving dish", "Engine oil filter housing pipe"):
            self.assertIsNone(category_hint(name), name)
