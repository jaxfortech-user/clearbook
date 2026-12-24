"""Versioned, source-hashed bookkeeping benchmark for supplied fictional packs.

Default execution is offline. Live extraction requires --extract and the explicit
--allow-send-fictional-packs flag. Evaluator files never enter extraction.
"""
import argparse
import csv
import hashlib
import json
from decimal import Decimal, InvalidOperation
from pathlib import Path

PACKS = (
    "Cedar_Kite_November_2026_Individual_Documents",
    "Juniper_Cove_April_2026_Individual_Documents",
)
TYPE_MAP = {
    "sales_invoice": "sales_invoice", "purchase_invoice": "purchase_invoice",
    "sales_credit_note": "credit_note", "purchase_debit_note": "debit_note",
    "customer_credit_note": "credit_note", "supplier_credit_note": "debit_note",
    "receipt": "receipt", "payment_voucher": "payment_voucher",
    "contra_voucher": "contra_voucher", "bank_charges_voucher": "bank_charges_voucher",
    "credit_note": "credit_note", "debit_note": "debit_note",
    "bank_statement": "bank_statement",
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def catalog(root):
    rows = []
    for pack in PACKS:
        base = root / pack
        manifest = base / "99_Evaluator_Only" / "Document_Manifest.csv"
        with manifest.open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                category = row["Category"].strip()
                relative = row["Path"].replace("\\", "/")
                if not relative.startswith("02_") or not relative.lower().endswith(".pdf"):
                    continue
                path = (base / relative).resolve()
                if not path.is_relative_to(base.resolve()) or not path.is_file():
                    raise ValueError(f"Invalid manifest source: {relative}")
                rows.append(dict(pack=pack, path=relative, sha256=digest(path),
                    category=category, reference=row["Reference"], date=row["Date"],
                    issuer=row["Issuer"], recipient=row["Recipient"],
                    gross=row["Gross AED"], workflow=row["Workflow"],
                    split="candidate_holdout" if pack.startswith("Cedar") else "development"))
    # Exact duplicates across splits invalidate independence.
    splits = {}
    for row in rows:
        splits.setdefault(row["sha256"], set()).add(row["split"])
    if any(len(s) > 1 for s in splits.values()):
        raise ValueError("Identical sources cross benchmark splits")
    return rows


def score(row, data):
    """Score only manifest-provided fields; report missing values as misses."""
    checks = {}
    norm = lambda v: " ".join(str(v or "").casefold().split())
    for key, actual in (("reference", "document_number"), ("date", "document_date")):
        if row[key]:
            checks[key] = norm(row[key]) == norm(data.get(actual))
    if row["category"] in TYPE_MAP:
        checks["type"] = TYPE_MAP[row["category"]] == data.get("document_type")
    for key, actual in (("issuer", "vendor_name"), ("recipient", "buyer_name")):
        if row[key]:
            checks[key] = norm(row[key]) == norm(data.get(actual))
    if row["gross"] and row["category"] != "bank_statement":
        try:
            checks["gross"] = abs(Decimal(row["gross"]) - Decimal(str(data.get("total_amount")))) <= Decimal("0.01")
        except (InvalidOperation, ValueError, TypeError):
            checks["gross"] = False
    return checks


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, default=Path("../output/pdf"))
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--extract", action="store_true")
    p.add_argument("--allow-send-fictional-packs", action="store_true")
    p.add_argument("--split", choices=["development", "candidate_holdout"], default="candidate_holdout")
    p.add_argument("--limit", type=int, default=0)
    args = p.parse_args()
    if args.extract and not args.allow_send_fictional_packs:
        p.error("Live extraction sends source pages to the configured AI provider. Explicit permission required.")
    rows = catalog(args.root)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "catalog.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    if not args.extract:
        print(json.dumps({"sources": len(rows), "mode": "catalog"}))
        return
    from app.services import ai_extraction_service as ai
    ai.client = ai.client.with_options(timeout=120, max_retries=0)
    results = []
    selected = [r for r in rows if r["split"] == args.split]
    if args.limit:
        selected = selected[:args.limit]
    cache = args.output / "raw"
    cache.mkdir(exist_ok=True)
    prompt_hash = hashlib.sha256(ai.EXTRACTION_PROMPT.encode()).hexdigest()
    for row in selected:
        target = cache / (row["sha256"] + "-" + prompt_hash[:12] + ".json")
        try:
            if target.exists():
                saved = json.loads(target.read_text(encoding="utf-8"))
            else:
                usage = [0, 0]
                data = ai.measure_extraction(ai.extract_document, str(args.root / row["pack"] / row["path"]), usage)
                saved = dict(data=data, tokens=usage, source_sha256=row["sha256"], prompt_sha256=prompt_hash)
                target.write_text(json.dumps(saved, indent=2), encoding="utf-8")
            checks = score(row, saved["data"])
            results.append(dict(source=row["path"], sha256=row["sha256"], category=row["category"],
                                checks=checks, tokens=saved["tokens"]))
        except Exception as exc:
            results.append(dict(source=row["path"], sha256=row["sha256"], error=type(exc).__name__))
            if type(exc).__name__ in ("APIConnectionError", "AuthenticationError", "PermissionDeniedError"):
                (args.output / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
                raise SystemExit("AI provider unavailable. Stopped before further requests.")
        (args.output / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    checks = [v for r in results for v in r.get("checks", {}).values()]
    print(json.dumps(dict(attempted=len(results), errors=sum("error" in r for r in results),
                          matched=sum(checks), checked=len(checks))))


if __name__ == "__main__":
    main()
