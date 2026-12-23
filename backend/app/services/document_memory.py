"""Derive suggestions from current verified records only. No cross-company cache."""
import re
from sqlalchemy import select
from app.models.document import Document
from app.models.audit_log import AuditLog
from app.models.voucher import Voucher
from app.services.document_intelligence import normal


def identity(data):
    role = {"purchase_invoice": "vendor", "sales_invoice": "buyer"}.get(data.get("document_type"))
    if not role:
        return None
    code = normal(data.get(role+"_trn") or data.get(role+"_gstin") or "")
    name = normal(data.get(role+"_name") or "")
    if name and re.fullmatch(r"(?:\d{15}|\d{2}[a-z]{5}\d{4}[a-z][a-z0-9]z[a-z0-9])", code):
        return role, code, name


def enabled(doc):
    decision = select(AuditLog.action).where(
        AuditLog.entity_type=="document", AuditLog.entity_id==doc.id,
        AuditLog.tenant_id==doc.tenant_id, AuditLog.client_id==doc.client_id,
        AuditLog.action.in_(["learning_enabled","learning_disabled"])
    ).order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(1).correlate(Document).scalar_subquery()
    from sqlalchemy import func
    return func.coalesce(decision, "learning_enabled") == "learning_enabled"


async def history(db, doc):
    if not doc.client_id:
        return []
    fields = ("document_type","vendor_name","vendor_trn","vendor_gstin","buyer_name","buyer_trn",
              "buyer_gstin","line_items","is_handwritten","mixed_writing")
    query = select(Document.id, Document.corrections, Voucher.stock_items,
                   Voucher.approved_entries, Voucher.party_name,
                   Document.extracted_data["intelligence"]["profile"],
                   *(Document.extracted_data[k] for k in fields)).join(Voucher, Voucher.document_id == Document.id).where(
        Document.tenant_id == doc.tenant_id, Voucher.tenant_id == doc.tenant_id,
        Document.client_id == doc.client_id, Voucher.client_id == doc.client_id,
        enabled(Document), Document.id != doc.id, Document.status != "archived", Voucher.approved_at.is_not(None),
        Voucher.tally_verified_at.is_not(None), Voucher.status.in_(["posted_to_tally", "synced_to_tally"])
    ).order_by(Voucher.tally_verified_at.desc()).limit(60)
    return [(did, {**dict(zip(fields, values)), "intelligence":{"profile": profile}}, changes, stock, entries, name)
            for did, changes, stock, entries, name, profile, *values in (await db.execute(query)).all()]


def derive(records, source, profile, current=None):
    if not source:
        return {}
    text = normal(source)
    candidates = {}
    for doc_id, previous, corrections, items, entries, party in records:
        data = {**(previous or {}), **(corrections or {})}
        key = identity(data)
        if not key or normal(party) != key[2] or key[2] not in text or not re.search(r"(?<!\w)"+key[1]+r"(?!\w)", text):
            continue
        if current is not None and identity(current) != key:
            continue
        if (data.get("intelligence") or {}).get("learning_disabled"):
            continue
        candidates.setdefault(key, {})[doc_id] = (data, items, entries)
    if len(candidates) != 1:
        return {}
    key, docs = next(iter(candidates.items()))
    matches, suggestions, baselines = 0, {}, []
    for data, items, entries in docs.values():
        old = (data.get("intelligence") or {}).get("profile") or {}
        if profile.get("layout") and profile["layout"] == old.get("layout") and old.get("writing") == "print" and old.get("route") == "vision":
            matches += 1
            if old.get("vision_tokens"):
                baselines.append(old["vision_tokens"])
        if current is None:
            continue
        for line in data.get("line_items") or []:
            if not isinstance(line, dict) or not line.get("description"):
                continue
            description = normal(line["description"])
            unit = normal(line.get("unit") or "")
            if description not in text or not any(isinstance(row, dict) and normal(row.get("description")) == description
                    and normal(row.get("unit") or "") == unit for row in current.get("line_items") or []):
                continue
            choices = []
            if isinstance(items, list) and len(items) == len(data["line_items"]) == 1 and isinstance(items[0], dict):
                if unit and normal(items[0].get("unit")) == unit and items[0].get("name"):
                    choices.append(("Stock", items[0]["name"]))
            if not items and isinstance(entries, list) and len(data["line_items"]) == 1:
                ledgers = {e["ledger_name"] for e in entries if isinstance(e, dict) and e.get("ledger_name")
                    and normal(e["ledger_name"]) != key[2] and e.get("is_debit") == (key[0]=="vendor")
                    and not re.search(r"\b(vat|gst|tax|cgst|sgst|igst)\b", normal(e["ledger_name"]))}
                if len(ledgers) == 1:
                    choices.append(("Ledger", ledgers.pop()))
            if choices:
                suggestions.setdefault(description, set()).update(choices)
    return dict(version=1, verified_documents=len(docs), matching_layouts=matches,
                baseline_tokens=round(sum(baselines)/len(baselines)) if len(baselines)>=2 else None,
                suggestions=[dict(description=d, kind=k, name=n) for d, values in suggestions.items()
                             if len(values)==1 for k,n in values][:50])


def text_route(profile, memory, source):
    return (profile.get("format") == "digital" and profile.get("pages") == 1 and not profile.get("images")
            and memory.get("matching_layouts", 0) >= 2 and 100 <= len(source) <= 10000
            and "\ufffd" not in source)
