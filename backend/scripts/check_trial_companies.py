"""Run from backend with python -m scripts.check_trial_companies <trial directories>. Export only."""
import asyncio
import csv
import hashlib
import json
import re
import sys
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from xml.etree import ElementTree as ET

import httpx
import pymupdf

from app.services.linked_tally import TallyGateway, txt
from app.services.source_recovery import statement_from_text
from app.services.source_decisions import equivalent_account
from app.services.document_intelligence import inspect_source
from app.services.batch_review import analyze_batch


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def replay(sources, journals, statements, controls):
    """Parse trial layout directly from source. Expected journals are checks, never inputs to matching."""
    docs = []
    amounts = defaultdict(Decimal)
    totals = defaultdict(Decimal)
    for entry in journals:
        delta = Decimal(entry["debit_aed"]) - Decimal(entry["credit_aed"])
        totals[entry["ledger"]] += delta
        amounts[entry["document"]] += max(delta,0)
    for name, (row, raw) in sources.items():
        text = " ".join(raw.split())
        route = row["route"]
        if route in {"bank_reconciliation","contra_review","bank_charge_review","journal_review"}:
            from app.services.source_decisions import account_table
            kind = {"bank_reconciliation":"bank_statement","contra_review":"contra_voucher",
                    "bank_charge_review":"bank_charges_voucher","journal_review":"journal_voucher"}[route]
            fields = dict(document_type=kind, document_number=name,document_date=row["date"],
                          source_text_method="pdf_text",source_text=raw)
            if kind == "bank_statement":
                fields.update(statement_from_text(raw))
            elif kind == "journal_voucher":
                fields["currency"] = re.search(r"Debit ([A-Z]{3})",raw)[1]
                cells = raw.split("Credit "+fields["currency"]+"\n",1)[1].splitlines()
                fields["journal_entries"] = [dict(ledger_name=cells[i],debit=cells[i+1].replace(",",""),
                    credit=cells[i+2].replace(",","")) for i in (0,3)]
                for entry in fields["journal_entries"]:
                    for key in ("debit","credit"):
                        if entry[key] in ("-","–","—","\ufffd"):
                            entry[key] = "0"
            else:
                fields = account_table(fields)
                if not fields.get("account_evidence"):
                    raise ValueError(f"Unverified printed account table on {name}")
            docs.append(SimpleNamespace(id=name,file_name=row["file"],document_type=kind,extracted_data=fields))
            continue
        if route not in {"purchase_review","sales_review","credit_review","voucher_review"}:
            continue
        trns = set(re.findall(r"TRN:\s*(\d{15})\b",text)) - {controls["fictional_trn"]}
        if len(trns)!=1 or name not in text or row["date"] not in text:
            raise ValueError(f"Missing trial identity for {name}")
        parties = {s.strip() for s in raw.splitlines() if s.strip().endswith(" LLC")} - {controls["company"]}
        if len(parties)!=1:
            raise ValueError(f"Check printed party on {name}")
        fields = dict(party_name=parties.pop(),party_trn=trns.pop(),document_number=name,document_date=row["date"],
                      source_text_method="pdf_text",source_text=raw,currency=controls["currency"])
        if route=="voucher_review":
            kind = "receipt" if "receipt" in row["type"].lower() else "payment_voucher"
            match = re.search(r"Amount AED (?:Bank transfer|Cash) ([\d,.]+) (?:Against document:|Refund received against) ([\w-]+)",text,re.I)
            if not match:
                raise ValueError(f"Check printed settlement {name}")
            fields.update(settles_invoice_number=match[2],total_amount=match[1].replace(",",""))
            if "Bank transfer" in text:
                fields["bank_account"]=re.search(r"Account:\s*([^\n]+)",raw)[1].strip()
        else:
            kind = "sales_invoice" if route=="sales_review" else "purchase_invoice"
            if route=="credit_review":
                kind = "supplier_credit_note" if "supplier" in row["type"].lower() else "our_credit_note"
                fields["related_invoice_number"]=re.search(r"Original (?:invoice )?([\w-]+)",text,re.I)[1]
            values = re.search(r"Subtotal AED ([\d,.]+) VAT AED ([\d,.]+) Total (?:payable|credit) AED ([\d,.]+)", text)
            net, vat, gross = [Decimal(s.replace(",","")) for s in values.groups()]
            if net + vat != gross:
                raise ValueError(f"Check arithmetic on {name}")
            fields.update(subtotal=str(net),vat_amount=str(vat),total_amount=str(gross))
        if Decimal(fields["total_amount"]) != amounts[name]:
            raise ValueError(f"Amount differs from trial journal for {name}")
        docs.append(SimpleNamespace(id=name,file_name=row["file"],document_type=kind,extracted_data=fields))
    review = analyze_batch(docs)
    chains = review["settlement_chains"]
    unverified = [(r["reference"],r["checks"]) for r in review["bank_movements"] if not r["corroborated"]]
    if unverified or len(review["bank_movements"])!=sum(len(s["transactions"]) for s in statements):
        raise ValueError(f"Review independent bank evidence {unverified}")
    print(len(review["bank_movements"]), "bank movements independently corroborated in batch replay.")
    if not chains or any(c["status"]!="matched" or any(not leg["included"] for leg in c["legs"]) for c in chains) or review["summary"]["conflicts"]:
        raise ValueError(f"Unresolved trial chains: {[(c['invoice']['file'],c['remaining']) for c in chains]}")
    for statement in statements:
        bank = statement["bank_account"]
        expected = {r["document"]:Decimal(r["debit_aed"])-Decimal(r["credit_aed"]) for r in journals if r["ledger"]==bank}
        for tx in statement["transactions"]:
            ref = tx["reference"]
            row, text = sources[ref]
            value = Decimal(tx["credit"])-Decimal(tx["debit"])
            if (expected.pop(ref,None)!=value or row["date"]!=tx["date"] or bank not in " ".join(text.split())
                    or f"{abs(value):,.2f}" not in text):
                raise ValueError(f"Statement mismatch for {ref}")
        if expected:
            raise ValueError("Missing bank rows")
    for label, key, sign in (("Input VAT","input_vat",1),("Output VAT","output_vat",-1),("Petty Cash","petty_cash_closing",1)):
        if sign*sum(v for k,v in totals.items() if k.startswith(label))!=Decimal(str(controls[key])):
            raise ValueError(f"Trial totals differ for {label}")
    print(len(chains),"provisional invoice chains reconciled. VAT and petty cash controls agree.")


async def check(folder, http, guids):
    evaluator = folder / "99_Evaluator_Only"
    controls = json.loads((evaluator / "control_totals.json").read_text())
    manifest = json.loads((evaluator / "sha256.json").read_text())
    company = controls["company"]
    docs = read_csv(evaluator / "document_index.csv")
    if len({r["file"] for r in docs}) != len(docs) or not docs:
        raise ValueError("Duplicate or missing trial documents")
    statements = []
    sources = {}
    for row in docs:
        filename = row["file"]
        if Path(filename).name != filename:
            raise ValueError("Invalid trial filename")
        path = folder / "02_Individual_Documents" / filename
        if hashlib.sha256(path.read_bytes()).hexdigest() != manifest.get(str(path.relative_to(folder)).replace("/", "\\"), manifest.get(path.relative_to(folder).as_posix())):
            raise ValueError(f"Check integrity of {filename}")
        profile, lines = inspect_source(str(path))
        if not lines or len({line["page"] for line in lines}) != profile["pages"]:
            raise ValueError(f"Incomplete source coverage for {filename}")
        with pymupdf.open(path) as pdf:
            text = "\n".join(p.get_text() for p in pdf)
        sources[path.stem] = (row,text)
        if "statement" in row["type"].lower():
            statement = statement_from_text(text)
            if not statement or Decimal(statement["closing_balance"]) != Decimal(str(controls["bank_closing"])):
                raise ValueError(f"Statement reconciliation failed for {filename}")
            statements.append(statement)
    if not statements:
        raise ValueError("Missing bank statement")
    journals = read_csv(evaluator / "expected_journal_lines.csv")
    replay(sources,journals,statements,controls)
    balances = defaultdict(Decimal)
    for row in journals:
        balances[row["document"]] += Decimal(row["debit_aed"]) - Decimal(row["credit_aed"])
    if not balances or any(balances.values()):
        raise ValueError("Unbalanced trial journal")
    dates = [date.fromisoformat(row["date"]) for row in docs]
    first, last = min(dates), max(dates)
    gateway = TallyGateway(SimpleNamespace(tally_setup={}), company, first, last)

    async def export(client, xml):
        root = ET.fromstring(xml)
        if root.findtext("./HEADER/TALLYREQUEST") != "Export" or root.findtext(".//SVCURRENTCOMPANY") != company:
            raise ValueError("Only scoped exports allowed")
        response = await http.post("http://127.0.0.1:9000", content=xml.encode(), headers={"Content-Type":"text/xml;charset=utf-8"})
        response.raise_for_status()
        return response.text

    with patch("app.services.linked_tally.route_tally_xml", export):
        catalog = await gateway.inventory_masters()
        guid = catalog["company_guid"]
        if guid in guids or catalog["master_warnings"]:
            raise ValueError("Duplicate company or incomplete catalog")
        guids.add(guid)
        ledgers = await gateway.collection("TrialLedgers","Ledger",["Name","Parent"])
        vouchers = await gateway._vouchers(first,last,"Date,VoucherNumber,Reference,AllLedgerEntries.*")
        if txt(await gateway.object("Company",company,["Name","GUID"]),"GUID") != guid:
            raise ValueError("Company identity changed")
    live = {(equivalent_account(n.get("NAME") or txt(n,"NAME")),txt(n,"PARENT")) for n in ledgers}
    checklist = read_csv(next(folder.rglob("ledger_checklist.csv")))
    missing = [r["ledger"] for r in checklist if (equivalent_account(r["ledger"]),r["suggested_group"]) not in live]
    print(company, len(docs),"PDFs checked,",sum(len(s["transactions"]) for s in statements),
          "bank movements, closing",controls["bank_closing"],"expected journals",len(balances),
          "live vouchers",len(vouchers),"stock items",len(catalog["stock_items"]),
          "warehouse count",len(catalog["godowns"]),"ledger checks outstanding",len(missing))
    actual = defaultdict(Decimal)
    for voucher in vouchers:
        for line in voucher.findall("ALLLEDGERENTRIES.LIST"):
            actual[txt(line,"LEDGERNAME")] -= Decimal(txt(line,"AMOUNT").replace(",",""))
    expected = defaultdict(Decimal)
    for row in journals:
        expected[row["ledger"]] += Decimal(row["debit_aed"]) - Decimal(row["credit_aed"])
    if missing or not vouchers or actual != expected:
        print("Live ledger balances or setup still require verification.")
        return False
    return True


async def main(paths):
    if not paths:
        raise ValueError("Specify the trial pack directories")
    guids = set()
    async with httpx.AsyncClient(timeout=25, trust_env=False) as http:
        results = [await check(Path(path), http, guids) for path in paths]
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
