"""Stable queue issue identities and scoped master dependencies."""
import re
import json
import hashlib
from collections import defaultdict
from fastapi import HTTPException


# Raised for a document but answered once for the company. Matched exactly, never by similarity.
COMPANY_WIDE = {
    "Verify company tax registration before preparing this document.": "tax_registration",
    "Tally settings conflict with the approved company policy. Review the policy.": "policy_conflict",
}


def structured_issues(issues, category):
    result = {}
    for raw in issues:
        message = str(raw.get("message") or "")
        # Only split known composite legacy failures. A semicolon can be prose.
        parts = [message] if raw.get("code") else re.split(
            r";\s+(?=(?:Ledger ['\"]|Choose a verified Tally godown|Match or create |Enable delivery/receipt tracking))",
            message, flags=re.I)
        for part in parts:
            part = " ".join(part.split())
            if not part:
                continue
            code = raw.get("code")
            fields = raw.get("fields") or ([raw["field"]] if raw.get("field") else [])
            scope = raw.get("category") or category(part)
            subject = raw.get("subject") or raw.get("item") or raw.get("ledger")
            ledger = re.search(r"""(?i)ledger\s+['"](.+?)['"]\s+(?:is missing|not found|does not exist)""", part)
            path = re.match(r"^([a-z_]+(?:\.\d+\.\w+)?): ", part)
            if part.startswith("Retained as supporting evidence"):
                code, scope = "supporting_only", "supporting_evidence"
            elif not code and ledger:
                code, fields, subject, scope = "ledger_missing", ["ledger_name"], ledger[1], "tally_setup"
            elif not code and path:
                fields, code, scope = [path[1]], "verify_field", "extraction_evidence"
            elif not code and part.casefold() == "missing stock":
                code, fields, scope = "missing_stock", ["line_items"], "inventory_decision"
            if not code or code in {"workflow_review_review","workflow_review","accounting_decision_review",
                                    "inventory_decision_review","tally_setup_review"}:
                if part.startswith("Different return and credit dates"):
                    code, fields = "split_return", fields or ["document_date"]
                elif part.startswith("Choose a verified Tally godown for "):
                    code, scope = "warehouse_mapping", "tally_setup"
                elif part.startswith("Match or create ") and part.endswith(" in company Tally Setup"):
                    code, scope = "stock_mapping", "tally_setup"
                elif part.rstrip(".")=="Review stock item and unit mapping in the company catalog":
                    code, scope = "stock_unit_mapping", "tally_setup"
                else:
                    code = scope.removesuffix("_review") + "_review"
            if part in COMPANY_WIDE:
                code, scope, subject, fields = "company_policy", "tally_setup", COMPANY_WIDE[part], []
            identity = (code, tuple(map(str,fields)), str(subject or part).casefold(),
                        tuple(raw.get("purchase_documents") or []))
            result.setdefault(identity, {**raw,"message":part,"category":scope,"code":code,
                                         "fields":fields, **({"subject":subject} if subject else {})})
    return list(result.values())


def require_dependencies(proposal, items, choices):
    approved = {c["source"] for c in choices}
    selected = {i.name for i in items}
    for row in proposal["items"]:
        if row["name"] not in selected:
            continue
        requested = next(i for i in items if i.name==row["name"])
        if getattr(requested,"decimal_places",6)<(row.get("decimal_places") or 0):
            raise HTTPException(409, f"Keep the quantity precision required for {row['name']}.")
        for place in row.get("warehouses", []):
            if not place["verified"] and place["name"] not in approved:
                raise HTTPException(409, f"Match or approve warehouse {place['name']} before selecting {row['name']}.")


def affected_documents(proposal, masters, chart):
    """Missing provenance deliberately falls back to a full scoped refresh."""
    names = set()
    for row in (masters or {}).get("rows", []) + (masters or {}).get("items", []) + (chart or {}).get("rows", []):
        names.add(row["name"])
    files = set()
    for row in (masters or {}).get("warehouses", []):
        files.update(next((w["files"] for w in proposal["warehouses"] if w["source"] == row["source"]), []))
    unresolved = names.copy()
    for row in proposal["items"] + proposal["ledgers"] + proposal["parties"]:
        name = row.get("name") or row.get("data", {}).get("name")
        if name in names and row.get("sources"):
            unresolved.discard(name)
            files.update(row["sources"])
    if unresolved or not files or not files.issubset(proposal.get("source_files", {}).values()):
        return None
    return sorted(pk for pk,file in proposal["source_files"].items() if file in files)


def expand_dependencies(docs, selected, snapshot):
    from app.services.batch_review import NUMBERS, REFS, _key, _doc_data
    wanted = set(selected)
    refs = defaultdict(set)
    for doc in docs:
        if doc.id not in snapshot:
            wanted.add(doc.id)
        data = _doc_data(doc)
        values = [data.get(f) for f in (*NUMBERS,*REFS,"purchase_order_number","delivery_note_number","receipt_note_number")]
        values.extend(p.get("reference") for p in data.get("settlement_allocations") or [] if isinstance(p,dict))
        for value in values:
            if _key(value):
                refs[_key(value)].add(doc.id)
    adjacency = defaultdict(set)
    for group in refs.values():
        first = next(iter(group))
        adjacency[first].update(group)
        for pk in group:
            adjacency[pk].add(first)
    todo = list(wanted)
    while todo:
        for pk in adjacency[todo.pop()] - wanted:
            wanted.add(pk)
            todo.append(pk)
    return [doc for doc in docs if doc.id in wanted]


def issue_category(message):
    """Route a queue issue by the kind of decision it asks the reviewer to make."""
    text=str(message or '').casefold()
    if any(term in text for term in ('trn','document date','field review','reference mismatch','total mismatch','document type')):
        return 'extraction_evidence'
    if 'bank reconciliation' in text:
        return 'bank_reconciliation'
    if any(term in text for term in ('missing stock','stock item','unit mapping','stock group','item descriptions')):
        return 'inventory_decision'
    if 'company master setup' in text:
        return 'tally_setup'
    if any(term in text for term in ('supporting document','original invoice','supporting evidence','physical return needs')):
        return 'supporting_evidence'
    if any(term in text for term in ('extraction','source field','trn','source text','source company','counterparty')):
        return 'extraction_evidence'
    if any(term in text for term in ('ledger','stock item','stock group','unit mapping','account','vat','bank reconciliation','tally setup')):
        return 'accounting_decision'
    return 'workflow_review'


def _relationship_fingerprint(doc):
    value={'file':doc.file_name,'type':doc.document_type,'source':doc.extracted_data,
           'corrections':doc.corrections,'declared_side':doc.declared_side}
    return hashlib.sha256(json.dumps(value,sort_keys=True,default=str,separators=(',',':')).encode()).hexdigest()
