"""Evidence shared by the read-only master proposal and its approval preview."""
import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from app.services.line_classification import (canonical_unit, printed_batch, same_stock_code,
                                               split_stock_description, stock_identity, stock_label)
from app.services.linked_tally import inventory_key as key
from app.services.source_decisions import category_hint, journal_proof, usable
from app.services.logistics_extraction import printed_locations


def proof(doc, field, value, quote, confidence):
    return dict(file=doc.file_name, document_id=doc.id, field=field, value=value,
                text=quote[:500], confidence=confidence)


FEE = re.compile(r"\b(?:bank|account|transaction|transfer|wire|maintenance)\s+(?:service\s+|maintenance\s+)?(?:fees?|charges?)\b", re.I)
PERIODIC_FEE = re.compile(r"^\s*(?:monthly|quarterly|annual)\s+(?:account\s+|service\s+)?(?:fees?|charges?)\b", re.I)


def statement_fee(data):
    """First printed bank fee paid from the account, as (amount, quote). Names of payees are not used."""
    for row in data.get("transactions") or []:
        if not isinstance(row, dict):
            continue
        try:
            paid = Decimal(str(row.get("debit") or 0))
        except InvalidOperation:
            continue
        description = str(row.get("description") or "")
        # A reference is printed as BANK-FEE or OTB-FEE-2604 / Account service fee.
        words = re.sub(r"[-_/]+", " ", f"{row.get('reference') or ''} {description}")
        if paid.is_finite() and paid > 0 and (FEE.search(words) or PERIODIC_FEE.match(description)):
            return str(paid), " ".join(words.split())
    return None


def ledger_proofs(doc, data, score):
    """Index exact named sources. A party address mentioning a bank is never a bank ledger."""
    if not usable(data):
        return []
    result = []
    for name, quote in journal_proof(data).items():
        result.append((name, proof(doc, "journal_entries", name, quote, score)))
    if data.get("account_review") or data.get("statement_review"):
        return result
    text = data["source_text"]
    for field in ("bank_account", "cash_account"):
        name = str(data.get(field) or "").strip()
        if not name:
            continue
        quote = (data.get("account_evidence") if data.get("document_type") in
                 ("contra_voucher", "bank_charges_voucher") else None)
        if not quote:
            matches = re.findall(r"(?im)^[ \t]*(?:Bank ledger|Account|Bank account|Cash account)[ \t]*:[ \t]*([^\r\n]+)", text)
            quote = matches[0] if len(matches) == 1 and key(matches[0]) == key(name) else None
        if quote and key(name) in key(quote):
            result.append((key(name), proof(doc, field, name, quote, score)))
    if data.get("document_type") == "bank_charges_voucher" and data.get("account_evidence"):
        result.append(("bank charges", proof(doc, "bank_charge", data.get("total_amount"),
                                              data["account_evidence"], score)))
    return result


def add_stock_observations(index, doc, data, score):
    if not usable(data):
        return
    locations = printed_locations(data["source_text"])
    text = " ".join(data["source_text"].split())
    normalized = key(text)
    for i, raw in enumerate(data.get("line_items") or []):
        if not isinstance(raw, dict):
            continue
        try:
            line = split_stock_description(raw)
        except ValueError:
            continue
        label = stock_label(line, text)
        if not label or key(label) not in normalized:
            continue
        codes, _ = stock_identity(line)
        if len(codes) > 1:
            continue
        ident = ("sku", next(iter(codes))) if codes else ("label", key(label))
        batch = str(line.get("batch") or "")
        if not line.get("batch_evidence") and printed_batch(line, text):
            line["batch_evidence"] = next((s.strip() for s in data["source_text"].splitlines()
                                           if printed_batch(line, s)), "")
        if not line.get("batch_evidence") and printed_batch(line,text):
            lines = data["source_text"].splitlines()
            line["batch_evidence"] = next((quote for quote in
                (" ".join(lines[j:j+2]) for j in range(len(lines)-1)) if printed_batch(line,quote)), "")
        if not line.get("batch_evidence"):
            batch = ""
        index[ident].append((doc, i, label, line, sorted(locations), batch, score, data.get("location_review")))


def stock_summary(row, index, catalog, verified_locations):
    codes, _ = stock_identity(row)
    if len(codes) > 1:
        row["selected"] = False
        return ["Check conflicting product codes"]
    ident = ("sku", next(iter(codes))) if codes else ("label", key(row["name"]))
    known_batches = {key(s) for s in catalog.get("batches", {}).get(row["name"], [])}
    locations, batches, issues = set(), set(), set()
    for doc, i, label, line, places, batch, score, conflict in index.get(ident, []):
        if key(row["name"]) != key(label) and not same_stock_code(row, line):
            issues.add("Different descriptions use the same item code")
            continue
        unit = line.get("unit") or line.get("per")
        if unit and key(canonical_unit(unit)) != key(canonical_unit(row["unit"])):
            issues.add("Source units differ")
        if conflict:
            issues.add(conflict)
        for place in places:
            locations.add(place)
            row["evidence"].append(proof(doc, "godown", place, place, score))
        if batch:
            batches.add(batch)
            row["evidence"].append(proof(doc, f"line_items.{i}.batch", batch,
                line["batch_evidence"], score))
    row["warehouses"] = [dict(name=s, verified=s in verified_locations)
                         for s in sorted(locations)]
    row["batches"] = [dict(name=s, verified=key(s) in known_batches) for s in sorted(batches)]
    if len(locations) > 1:
        issues.add("Multiple warehouses. Check each allocation")
    if any(s not in verified_locations for s in locations):
        issues.add("Match the printed warehouse in Tally")
    if batches and not row["batchwise"]:
        issues.add("Confirm batch tracking for the printed lots")
    if not row["existing"] and row["parent_group"] == "Primary" and row["reason"] == "Confirm stock group":
        suggestion = category_hint(row["name"])
        if suggestion:
            from app.services.master_proposals import safe_group
            groups = [g for g in catalog.get("stock_groups", []) if safe_group(g)]
            exact = [g for g in groups if key(g) == key(suggestion)]
            related = exact or [g for g in groups if category_hint(g) == suggestion]
            if len(related) > 1:
                row.update(reason="Multiple company stock groups fit this product", selected=False,
                           group_candidates=sorted(related))
            else:
                row.update(parent_group=related[0] if related else suggestion,
                           reason=("Suggested existing Tally group" if related else "Suggested new group")
                           + " from product description. Confirm the group", selected=False)
                issues.add("Confirm the suggested stock group")
    if issues:
        row["selected"] = False
    return sorted(issues)


def explain(row, reasons=()):
    """Count independent files once. Corroboration never removes a blocking decision."""
    scores = defaultdict(int)
    for e in row.get("evidence", []):
        if not e.get("text") or not e.get("document_id"):
            continue
        value = e.get("confidence")
        if isinstance(value, (float, int)) and 0 <= value <= 100:
            scores[e["document_id"]] = max(scores[e["document_id"]], int(value))
    row["source_count"] = len(scores)
    row["evidence_score"] = round(sum(scores.values()) / len(scores)) if scores else None
    reasons = list(reasons)
    if row.get("conflict") or row.get("action") == "Conflict":
        reasons.append(row.get("note") or "Resolve the party identity or role conflict")
    if row.get("missing"):
        reasons.append("Missing " + ", ".join(row["missing"]))
    if row.get("source") == "Starter suggestion":
        reasons.append("Optional starter account without a verified source")
    if row.get("match_candidates") and not row.get("existing"):
        reasons.append("Check the suggested Tally item before creating a new one")
    if row.get("group") in ("Bank Accounts", "Duties & Taxes", "Fixed Assets", "Cash-in-Hand") and row.get("action") != "Verify":
        reasons.append("Confirm this account and its group against the original source")
    if not row.get("selected") and not reasons:
        if row.get("existing"):
            reasons.append("Already in Tally. Verify the existing master if required")
        elif row.get("confidence", 0) < 85:
            reasons.append("Source confidence is below 85/100. Check the flagged fields")
        elif not scores:
            reasons.append("No independent document evidence for automatic selection")
        else:
            reasons.append("Check the required fields and their source evidence before selecting")
    row["review_reasons"] = list(dict.fromkeys(reasons)) if not row.get("selected") else []
