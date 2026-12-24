"""Replay cached fictional-pack extraction through company classification and planning.

Read-only, offline. No provider calls, database connections or Tally writes.
"""
import argparse
import json
from pathlib import Path

import pymupdf
from app.services.party_resolution import classify_invoice_direction, recheck_tax_evidence
from app.services.document_classification import classify_source_heading, classify_named_supporting_document
from app.services.credit_note_reference import normalize_credit_reference
from app.services.bookkeeping_policy import source_amounts
from app.services.accounting_pipeline import source_kind, SUPPORTING
from app.services.ai_extraction_service import suggest_voucher_entries
from scripts.coverage_benchmark import digest


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--evidence", type=Path, required=True)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--pack", required=True)
    p.add_argument("--company", required=True)
    p.add_argument("--trn", required=True)
    args = p.parse_args()
    rows = json.loads((args.evidence / "catalog.json").read_text(encoding="utf-8"))
    results = []
    for row in rows:
        if row["pack"] != args.pack:
            continue
        path = args.root / row["pack"] / row["path"]
        if digest(path) != row["sha256"]:
            raise ValueError("Source changed")
        files = list((args.evidence / "raw").glob(row["sha256"] + "-*.json"))
        if len(files) != 1:
            results.append(dict(source=row["path"], state="missing_or_ambiguous_cache"))
            continue
        cached = json.loads(files[0].read_text(encoding="utf-8"))
        if cached["source_sha256"] != row["sha256"]:
            raise ValueError("Cached source hash changed")
        with pymupdf.open(path) as pdf:
            source = "\n".join(page.get_text() for page in pdf)
        data = dict(cached["data"], source_text=source)
        data = normalize_credit_reference(classify_invoice_direction(data, args.trn, args.company))
        data = classify_source_heading(data)
        data = classify_named_supporting_document(path.name, source_amounts(data))
        data = recheck_tax_evidence(data, args.trn)
        kind = source_kind(data)
        result = dict(source=row["path"], expected=row["category"], classified=kind,
                      direction_review=data.get("invoice_direction_review"))
        if kind in SUPPORTING:
            result["state"] = "supporting"
        elif kind == "bank_statement":
            result["state"] = "bank_reconciliation"
        else:
            try:
                proposal = suggest_voucher_entries(data, args.company)
                result["state"] = "review" if proposal.get("needs_review") else "proposal"
                result["reason"] = proposal.get("review_reason")
            except Exception as exc:
                result["state"] = "error"
                result["reason"] = type(exc).__name__
        results.append(result)
    (args.evidence / "workflow-replay.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    from collections import Counter
    print(json.dumps(dict(documents=len(results), states=Counter(r["state"] for r in results))))


if __name__ == "__main__":
    main()
