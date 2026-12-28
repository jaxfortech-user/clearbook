"""Agreeing evidence fills in the review form. It never approves, grants or creates anything."""
import re
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from xml.etree import ElementTree as ET

from app.services.autonomous_setup import eligible
from app.services.policy_evidence import project, summarize
from app.services.prefill import accounts
from tests.test_multi_source_policy import COMPANY, doc, invoice

NOW = datetime.now(timezone.utc)


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.client = NS(id="c", tenant_id="t", trn=COMPANY, tally_setup={}, tally_company="Company")

    def result(self, *docs, row=None, client=None, **kw):
        return project(client or self.client, row, summarize(list(docs), COMPANY, **kw))

    def test_two_issued_invoices_fill_the_form_only(self):
        r = self.result(doc("one"), doc("two"))
        self.assertEqual(r["candidates"], {"vat_rate": 12, "tax_registered": True, "currency": "EUR"})
        self.assertEqual(r["effective_policy"], {})
        self.assertEqual(r["policy"], {})
        for key in ("currency", "tax_registered", "vat_rate"):
            self.assertEqual(r["fields"][key]["status"], "suggested")
            self.assertTrue(r["fields"][key]["review_required"])
            self.assertIn(key, r["unresolved"])
            self.assertEqual(r["provenance"]["suggested_" + key]["documents"], ["one", "two"])

    def test_one_invoice_or_no_vat_is_not_enough(self):
        self.assertEqual(self.result(doc("one"))["candidates"], {})
        r = self.result(doc("a", **invoice("a", 0)), doc("b", **invoice("b", 0)))
        self.assertNotIn("tax_registered", r["candidates"])

    def test_purchases_alone_prove_nothing_about_this_company(self):
        # Swap the parties: this company is now the buyer on both invoices.
        def bought(ref):
            data = invoice(ref)
            data["source_text"] = data["source_text"].replace(COMPANY, "TMP").replace("ZZ987654", COMPANY).replace("TMP", "ZZ987654")
            return doc(ref, **{**data, "vendor_trn": "ZZ987654", "buyer_trn": COMPANY})
        self.assertEqual(self.result(bought("a"), bought("b"))["candidates"], {})

    def test_second_currency_or_hidden_document_stops_currency(self):
        two = [doc("one"), doc("two")]
        self.assertNotIn("currency", self.result(*two, doc("usd", **invoice("usd", 12, "USD")))["candidates"])
        self.assertNotIn("currency", self.result(*two, truncated=True)["candidates"])
        stranger = {**invoice("x"), "vendor_trn": "QQ111111"}
        self.assertNotIn("currency", self.result(*two, doc("x", **stranger))["candidates"])

    def test_different_rates_stop_tax_but_not_currency(self):
        r = self.result(doc("a"), doc("b"), doc("c", **invoice("c", 15)))
        self.assertEqual(r["candidates"], {"currency": "EUR"})

    def test_approved_and_tally_values_win(self):
        row = NS(policy=dict(currency="AED", tax_registered=False), revision=1, updated_at=NOW)
        r = self.result(doc("one"), doc("two"), row=row)
        self.assertEqual(r["candidates"], {})
        self.assertEqual(r["effective_policy"]["currency"], "AED")
        from unittest.mock import patch
        with patch("app.services.autonomous_policy.suggestions", return_value={"currency_evidence_conflict": True}):
            self.assertNotIn("currency", self.result(doc("one"), doc("two"))["candidates"])


def ledger(name, group, field, value, **changes):
    return {**dict(name=name, group=group, action="Create", selected=False, source="a.pdf", sources=["a.pdf"],
                   purpose="Required by documents", confidence=95, source_count=1, evidence_score=95,
                   review_reasons=["Confirm this account and its group against the original source"],
                   evidence=[dict(file="a.pdf", document_id="a", field=field, value=value, text=str(value), confidence=95)]),
            **changes}


def bank(name="North Bank", **changes):
    return ledger(name, "Bank Accounts", "bank_account", name, **changes)


def vat(side="Input", rate="5", **changes):
    return ledger(f"{side} VAT {rate}%", "Duties & Taxes", "vat_amount", "5.00", **changes)


def node(name, group):
    n = ET.Element("LEDGER", NAME=name)
    ET.SubElement(n, "PARENT").text = group
    return {name.lower(): n}


class AccountTests(unittest.TestCase):
    policy = dict(currency="AED", tax_registered=True, vat_rate=5.0)

    def run_on(self, *rows, policy=None, nodes=None):
        proposal = dict(ledgers=list(rows), warnings=[], exceptions=[
            dict(kind="ledgers", index=i, message=r["name"]) for i, r in enumerate(rows)])
        accounts(proposal, self.policy if policy is None else policy, nodes or {})
        return proposal, [r["name"] for r in rows if r["selected"]]

    def test_bank_and_vat_are_ticked_and_leave_the_exception_list(self):
        p, names = self.run_on(bank(), vat(), vat("Output"))
        self.assertEqual(names, ["North Bank", "Input VAT 5%", "Output VAT 5%"])
        self.assertEqual((p["exceptions"], p["warnings"]), ([], []))
        self.assertTrue(all(r["prefilled"]["files"] == ["a.pdf"] and not r["review_reasons"] for r in p["ledgers"]))

    def test_vat_waits_for_a_confirmed_matching_rate(self):
        for policy in ({}, dict(tax_registered=None, vat_rate=5), dict(tax_registered=False),
                       dict(tax_registered=True), dict(tax_registered=True, vat_rate=10)):
            with self.subTest(policy=policy):
                self.assertEqual(self.run_on(vat(), policy=policy)[1], [])

    def test_bank_is_asked_when_it_may_already_exist(self):
        for nodes in (node("Main account", "Bank Accounts"), node("Overdraft", "Bank OD A/c"),
                      node("Emirates", "Dubai Bank"), node("North Bank LLC", "Sundry Creditors")):
            with self.subTest(nodes=list(nodes)):
                self.assertEqual(self.run_on(bank(), nodes=nodes)[1], [])
        self.assertEqual(self.run_on(bank(), nodes=node("Bank Charges", "Indirect Expenses"))[1], ["North Bank"])
        self.assertEqual(self.run_on(bank(), bank("South Bank"))[1], [])

    def test_real_questions_and_weak_evidence_stay_open(self):
        weak = [dict(file="a.pdf", document_id="a", field="bank_account", value="North Bank", text="North Bank", confidence=70)]
        other = [dict(weak[0], confidence=95, value="Other Bank")]
        for row in (bank(review_reasons=["A stock item has the same name"]), bank(action="Conflict"),
                    bank(purpose="Review account"), bank(evidence=weak), bank(evidence=other), bank(evidence=[])):
            self.assertEqual(self.run_on(row)[1], [])

    def test_a_grant_never_covers_filled_in_accounts(self):
        row = vat()
        self.run_on(row)
        self.assertTrue(row["selected"])
        self.assertFalse(eligible(row, self.policy))


EMPTY = dict(ledger_names=["Cash", "Profit & Loss A/c"], stock_items=[], stock_groups=["Primary"], godowns=["Main Location"])


class NewCompanyTests(unittest.TestCase):
    """Only a company holding nothing but Tally defaults gets the wider proposal."""

    def rows(self):
        def row(name, group, field, reason):
            return ledger(name, group, field, name, review_reasons=[reason])
        return [row("Petty Cash", "Cash-in-Hand", "cash_account", "Confirm this account and its group against the original source"),
                row("Sales Return", "Sales Accounts", "line_items.0.description", "Confirm how this company records returns"),
                row("Courier Charges", "Indirect Expenses", "line_items.0.description",
                    "Review the indirect expense group before replacing the local courier draft"),
                row("Workshop Equipment", "Fixed Assets", "line_items.0.description",
                    "Confirm the asset classification and ledger before creation")]

    def item(self, **changes):
        return {**dict(name="Reel", unit="Pcs", parent_group="Electrical Supplies", existing=False, selected=False,
                       evidence_score=98, warehouses=[dict(name="Main Warehouse", verified=False)],
                       review_reasons=["Confirm the suggested stock group", "Match the printed warehouse in Tally"],
                       evidence=[dict(file="a.pdf", document_id="a", field="line_items.0.quantity", value="1", text="1", confidence=98)]),
                **changes}

    def place(self, name="Main Warehouse", **changes):
        return {**dict(source=name, files=["a.pdf"], target="", can_create=True, conflict=False), **changes}

    def go(self, rows=None, items=(), places=(), catalog=EMPTY, nodes=None, asked=()):
        p = dict(ledgers=self.rows() if rows is None else rows, items=list(items), warehouses=list(places), warnings=[])
        p["exceptions"] = ([dict(kind="ledgers", index=i, message=r["name"] + " · Confirm this account against the source before selection.")
                            for i, r in enumerate(p["ledgers"])] + [dict(kind="items", index=i, message=r["name"] + " · " + x)
                            for i, r in enumerate(items) for x in asked]
                           + [dict(kind="warehouses", index=i, message=w["source"]) for i, w in enumerate(places)])
        accounts(p, {}, node("Cash", "Cash-in-Hand") if nodes is None else nodes, catalog)
        return p

    def test_empty_company_is_filled_in_completely(self):
        p = self.go(items=[self.item()], places=[self.place()])
        self.assertTrue(all(r["selected"] and r["prefilled"] for r in p["ledgers"] + p["items"]))
        self.assertEqual(p["warehouses"][0]["choice"], dict(source="Main Warehouse", target="Main Warehouse", create=True))
        self.assertEqual((p["exceptions"], p["warnings"]), ([], []))
        self.assertIn("account only", p["ledgers"][3]["prefilled"]["reason"])
        self.assertFalse(any(eligible(r, AccountTests.policy) for r in p["ledgers"]))

    def test_any_existing_or_unread_master_restores_every_question(self):
        used = [dict(ledger_names=EMPTY["ledger_names"] + ["Sales"]), dict(stock_items=[dict(name="Reel")]),
                dict(godowns=["Main Location", "Yard"]), dict(stock_groups=["Primary", "Tools"]), dict(ledger_names=None)]
        for change in used:
            with self.subTest(change=change):
                p = self.go(items=[self.item()], places=[self.place()], catalog={**EMPTY, **change})
                self.assertFalse(any(r["selected"] for r in p["ledgers"] + p["items"]))
                self.assertNotIn("choice", p["warehouses"][0])
                self.assertEqual(len(p["exceptions"]), 5)
        p = self.go(nodes=node("Old Sales", "Sales Accounts"))
        self.assertFalse(any(r["selected"] for r in p["ledgers"]))

    def test_uncertain_rows_stay_questions(self):
        for change in (dict(action="Conflict"), dict(confidence=60), dict(evidence=[]), dict(similar_accounts=["X"]),
                       dict(review_reasons=["Review equivalent account names and select only one"])):
            rows = [{**r, **change} for r in self.rows()]
            self.assertFalse(any(r["selected"] for r in self.go(rows)["ledgers"]), change)
        for change in (dict(parent_group="Primary"), dict(evidence_score=70), dict(match_candidates=[1]),
                       dict(review_reasons=["Source units differ"])):
            self.assertFalse(self.go(items=[self.item(**change)], places=[self.place()])["items"][0]["selected"], change)
        p = self.go(items=[self.item()], places=[self.place()], asked=["Confirm the batch against the source."])
        self.assertFalse(p["items"][0]["selected"])

    def test_two_or_conflicting_warehouses_are_asked(self):
        for places in ([self.place(), self.place("Store B")], [self.place(conflict=True)], [self.place(can_create=False)]):
            p = self.go(items=[self.item()], places=places)
            self.assertFalse(any("choice" in w for w in p["warehouses"]))
            self.assertFalse(p["items"][0]["selected"])


def trial():
    root = Path(__file__).resolve().parents[2] / "output/pdf/Copper_Dune_June_2026_Trial_Corrected"
    return next(root.rglob("02_Individual_Documents"), None) if root.exists() else None


class CopperDuneTests(unittest.TestCase):
    """Replay original PDFs. Extraction is rebuilt from printed text, with no AI call."""
    company, trn = "Copper Dune Workshop Supplies LLC", "100000000004728"

    @unittest.skipUnless(trial(), "Copper Dune trial pack unavailable")
    def test_originals_settle_policy_and_accounts(self):
        import pymupdf
        from app.services.document_intelligence import assess, inspect_source
        from app.services.master_proposals import propose
        from app.services.party_resolution import classify_invoice_direction
        from app.services.source_decisions import account_table
        docs = []
        for num in ("SI-001", "SI-002", "PI-001", "CN-001", "SCN-001", "RENT-001", "ASSET-001", "COURIER-001", "CONTRA-001", "FEE-001"):
            path = trial() / f"CD-{num}.pdf"
            with pymupdf.open(path) as pdf:
                raw = pdf[0].get_text()
            text = " ".join(raw.split())
            data = dict(source_text=raw, source_text_method="pdf_text", currency="AED", invoice_number="CD-" + num,
                        invoice_date=re.search(r"2026-06-\d\d", text)[0])
            if num in ("CONTRA-001", "FEE-001"):
                data.update(document_type="contra_voucher" if num[0] == "C" else "bank_charges_voucher",
                            total_amount=300 if num[0] == "C" else 15)
                data = account_table(data)
            else:
                def money(label):
                    return float(re.search(label + r" AED ([\d,.]+)", text)[1].replace(",", ""))
                ids = re.findall(r"(?<!\d)1\d{14}(?!\d)", text)
                rows = [dict(description=d.strip(), unit="Pcs" if d.startswith("CD-") else None, quantity=int(q), unit_price=float(r.replace(",", "")),
                             vat_rate=int(v), amount=float(n.replace(",", ""))) for d, q, r, v, n in re.findall(
                        r"((?:CD-[CK]|June |Workshop |Local )[\w /-]*?) (\d+) ([\d,.]+) (\d+) ([\d,.]+)", text)]
                data.update(document_type="credit_note" if "CN" in num else "tax_invoice", line_items=rows, subtotal=money("Subtotal"), vat_amount=money("VAT"),
                            total_amount=money("Total (?:payable|credit)"), vat_rate=5, vendor_trn=ids[0], buyer_trn=ids[1])
                data = classify_invoice_direction(data, self.trn, self.company)
            data["source_text_method"] = "pdf_text"
            data["intelligence"] = assess(data, *inspect_source(str(path)))
            docs.append(NS(id=num, client_id="c", tenant_id="t", file_name=path.name, status="extracted", updated_at=NOW,
                           document_type=data["document_type"], extracted_data=data, declared_side=None, confidence_score=.96))
        client = NS(id="c", tenant_id="t", name=self.company, tally_company=self.company, trn=self.trn,
                    tally_setup={}, tally_inventory_mappings={})
        r = project(client, None, summarize(docs, self.trn))
        self.assertEqual(r["candidates"], {"vat_rate": 5, "tax_registered": True, "currency": "AED"}, r["rate_evidence"])
        catalog = dict(company_guid="trial", units=["Pcs"], unit_precision={"Pcs": 0}, stock_groups=[], stock_items=[])
        nodes = node("Cash", "Cash-in-Hand")

        def ticked(policy):
            p = propose(client, catalog, nodes, {}, [], docs, [], [])
            accounts(p, policy, nodes)
            return {x["name"] for x in p["ledgers"] if x.get("prefilled")}, p
        before, _ = ticked({})
        after, plan = ticked(r["candidates"])
        self.assertEqual(before, {"Copper Dune Test Operating Bank"})
        self.assertEqual(after, {"Copper Dune Test Operating Bank", "Input VAT 5%", "Output VAT 5%"})
        cash = next(x for x in plan["ledgers"] if x["name"] == "Petty Cash")
        self.assertFalse(cash["selected"])
        # The same originals against an empty Tally company leave no setup question open.
        empty = dict(catalog, **EMPTY)
        plan = propose(client, empty, nodes, {}, [], docs, [], [])
        accounts(plan, r["candidates"], nodes, empty)
        left = [x["name"] for x in plan["ledgers"] if x.get("purpose") == "Required by documents" and not x["selected"]]
        self.assertEqual((left, plan["exceptions"]), ([], []))
        self.assertEqual({x["name"]: x["selected"] for x in plan["items"]}, {"CD-C40 cable reel": True, "CD-K80 tool kit": True})
        self.assertEqual([w["choice"]["target"] for w in plan["warehouses"]], ["Main Warehouse"])
        self.assertLessEqual({"Petty Cash", "Purchase Return", "Sales Return", "Courier Charges", "Workshop Equipment"},
                             {x["name"] for x in plan["ledgers"] if x["selected"]})
