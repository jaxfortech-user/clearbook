"""Rules every company relies on: rounding, one odd document, terms, one company question."""
import unittest
from types import SimpleNamespace as NS

from app.services.autopilot import describe
from app.services.company_readiness import readiness
from app.services.payment_terms import credit_days, invoice_terms
from app.services.policy_evidence import project, summarize
from app.services.review_controls import structured_issues

OWN, BUYER = "100000057260500", "100000057260506"


def invoice(ref, net, vat, total=None, rate=5, currency="AED", lines=2, seller=OWN, buyer=BUYER, **changes):
    total = round(net + vat, 2) if total is None else total
    text = f"""Supplier
TRN {seller}
Buyer
TRN {buyer}
Quantity
Unit price
VAT %
Net {currency}
1
{net:.2f}
{rate}
{net:.2f}
Subtotal
{currency} {net:.2f}
VAT
{currency} {vat:.2f}
Total
{currency} {total:.2f}"""
    data = dict(source_text_method="pdf_text", source_text=text, invoice_number=ref, vendor_trn=seller,
                buyer_trn=buyer, vat_rate=rate, currency=currency, subtotal=net, vat_amount=vat, total_amount=total,
                line_items=[dict(description=str(i)) for i in range(lines)])
    return NS(id=ref, file_name=ref + ".pdf", document_type="sales_invoice", status="extracted",
              updated_at=None, extracted_data={**data, **changes})


class SettingsRules(unittest.TestCase):
    def policy(self, *docs):
        client = NS(id="c", tenant_id="t", trn=OWN, tally_setup={}, tally_company="Company")
        return project(client, None, summarize(list(docs), OWN))

    ready = {"currency": "AED", "tax_registered": True, "vat_rate": 5}

    def test_half_cent_rounded_down_fills_the_policy(self):
        # Harbor Pine HP-SI-001 and HP-SI-005 round 22.625 and 38.625 down. HP-SI-003 rounds up.
        r = self.policy(invoice("1", 452.50, 22.62, lines=3), invoice("5", 772.50, 38.62, lines=4),
                        invoice("3", 697.50, 34.88))
        self.assertEqual(r["candidates"], self.ready)
        self.assertEqual(r["rate_evidence"]["rate_blockers"], [])
        self.assertEqual(r["rate_evidence"]["set_aside"], [])

    def test_line_rounding_is_limited_to_the_number_of_lines(self):
        def issues(vat, lines):
            return self.policy(invoice("a", 100, vat, lines=lines))["rate_evidence"]["issues"]
        self.assertEqual(issues(5.03, 3), {})
        self.assertEqual(issues(5.03, 2), {"tax_conflict": 1})
        self.assertEqual(issues(5.10, 40), {})
        self.assertEqual(issues(5.11, 40), {"tax_conflict": 1})

    def test_one_wrong_invoice_is_named_and_does_not_block_the_company(self):
        for wrong in (invoice("bad", 100, 9), invoice("bad", 100, 5, total=120)):
            with self.subTest(total=wrong.extracted_data["total_amount"]):
                r = self.policy(invoice("a", 100, 5), invoice("b", 200, 10), wrong)
                self.assertEqual(r["candidates"], self.ready)
                self.assertEqual(r["rate_evidence"]["set_aside"], ["bad.pdf"])
                self.assertEqual(sum(r["rate_evidence"]["issues"].values()), 1)
                self.assertEqual(r["policy"], {})

    def test_wrong_invoice_cannot_replace_agreeing_invoices(self):
        r = self.policy(invoice("a", 100, 5), invoice("bad", 100, 9), invoice("worse", 100, 8))
        self.assertEqual(r["candidates"], {})

    def test_other_rate_currency_or_identity_still_stops_the_suggestion(self):
        good = invoice("a", 100, 5), invoice("b", 200, 10)
        r = self.policy(*good, invoice("rate", 100, 9, rate=15))
        self.assertEqual(r["candidates"], {})
        self.assertIn("tax_conflict", r["rate_evidence"]["rate_blockers"])
        self.assertNotIn("currency", self.policy(*good, invoice("usd", 100, 9, currency="USD"))["candidates"])
        self.assertEqual(self.policy(*good, invoice("other", 300, 15, vendor_trn="100000000000003"))["candidates"], {})


class TermsRules(unittest.TestCase):
    def test_common_wordings(self):
        for text, days in {
            "Payment terms 30 days. Please use document reference for settlement.": 30,
            "Payment terms: 45 days": 45, "Terms: Net 60 days": 60, "Terms net 30": 30,
            "Credit period - 15 days": 15, "Net 30 days": 30, "Payment due within 14 days": 14,
            "Due in 7 days": 7, "Date 02 May 2026   Payment terms 30 days from invoice date": 30,
            "Invoice amount is payable within 21 days of the date of invoice": 21,
        }.items():
            with self.subTest(text):
                self.assertEqual(credit_days({"source_text": "Header\n" + text + "\nFooter"}), days)

    def test_unclear_wordings_are_not_guessed(self):
        for text in ("Net 30", "Net 30.00", "Warranty terms 90 days", "Delivery within 5 days",
                     "Payment terms 30 days from end of month", "Payment terms 30 days EOM",
                     "Payment terms 30 days after delivery", "Returns accepted for 14 days", "Cash on delivery"):
            with self.subTest(text):
                self.assertEqual(invoice_terms({"source_text": "Header\n" + text + "\nFooter"}), set())

    def test_contradiction_inside_one_invoice(self):
        self.assertEqual(credit_days({"source_text": "Payment terms 30 days\nDue within 45 days"}), 0)


class CompanyQuestionRules(unittest.TestCase):
    def test_tax_question_belongs_to_the_company(self):
        issue, = structured_issues([dict(message="Verify company tax registration before preparing this document.")],
                                   lambda _: "workflow_review")
        self.assertEqual((issue["code"], issue["category"], issue["subject"]),
                         ("company_policy", "tally_setup", "tax_registration"))
        self.assertIn("registered for VAT", describe(issue)[0])
        other, = structured_issues([dict(message="Verify company tax registration number on this page.")],
                                   lambda _: "workflow_review")
        self.assertEqual(other["code"], "workflow_review")

    def test_company_with_only_tally_defaults_is_new(self):
        def mode(**changes):
            catalog = dict(company="A", company_guid="1", ledger_names=["Cash", "Profit & Loss A/c"], stock_items=[],
                           units=[], godowns=["Main Location"], stock_groups=["Primary"], **{})
            return readiness(dict(client_id="c", company="A", company_guid="1"), {**catalog, **changes})["mode"]
        self.assertEqual(mode(), "new")
        self.assertEqual(mode(ledger_names=["Cash", "Rent"]), "existing")
        self.assertEqual(mode(stock_items=["Oil"]), "existing")
