"""An administrator's answer for a credit note that has no separate return note.

The printed return note stays the first choice. When a credit note names none, the
administrator says whether the goods moved. The warehouse and batch then come from the
original invoice, never from the credit note or from free text.
"""
import hashlib
import json
import re
from decimal import Decimal

from fastapi import HTTPException

PRIMARY = "Primary Batch"
PRINTED = (r"\bPhysical\s+return\s+reference\b", r"(?m)^Original(?: invoice)?\s+[\w/-]+\s*\|\s*(?:Return note|Dispatch)\b")


def names_return_note(data):
    return any(re.search(pattern, str(data.get("source_text") or ""), re.I) for pattern in PRINTED)


def source_hash(doc):
    """Bind the answer to this file, its corrections, the original invoice, the items and the total."""
    from app.services.credit_note_reference import normalize_credit_reference
    from app.services.return_stock import item_key
    data = normalize_credit_reference({**(doc.extracted_data or {}), "document_type": "credit_note"})
    lines = sorted((item_key(line.get("description") or line.get("name")), str(Decimal(str(line.get("quantity") or 0)).normalize()))
                   for line in data.get("line_items") or [] if isinstance(line, dict))
    value = [doc.content_hash, getattr(doc, "corrections", None), str(data.get("reference_invoice_number") or "").strip().casefold(),
             str(Decimal(str(data.get("total_amount") or 0)).normalize()), lines]
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def confirmed(doc):
    """The saved answer, only while the credit note is still the one that was reviewed."""
    review = getattr(doc, "return_review", None)
    if not review or names_return_note(doc.extracted_data or {}):
        return None
    if (review.get("tenant_id"), review.get("client_id")) != (doc.tenant_id, doc.client_id) or review.get("source_hash") != source_hash(doc):
        return None
    return review


def price_only(doc):
    review = confirmed(doc)
    return bool(review and review.get("moved") is False)


def places(original, client):
    """Where each item of the original invoice was received or supplied from."""
    from app.services.return_stock import item_key
    from app.services.trading_details import normalize_stock_items
    catalog = (getattr(client, "tally_setup", None) or {}).get("catalog") or {}
    batchwise = {item_key(r.get("name")): bool(r.get("batchwise")) for r in catalog.get("stock_items") or [] if isinstance(r, dict)}
    sole = catalog["godowns"][0] if len(catalog.get("godowns") or []) == 1 else ""
    stock = normalize_stock_items(original.stock_items, original.voucher_type)
    notes = (original.receipt_notes if original.voucher_type == "Purchase" else original.delivery_notes) or []
    moved = [(a["stock_line_index"], a.get("godown"), a.get("batch"), a.get("quantity"))
             for n in notes if isinstance(n, dict) for a in n.get("allocations") or []]
    if not moved:
        moved = [(i, r.get("godown"), r.get("batch"), r.get("quantity")) for i, r in enumerate(stock)]
    result = {}
    for index, godown, batch, quantity in moved:
        if not isinstance(index, int) or not 0 <= index < len(stock):
            continue
        key = item_key(stock[index].get("name"))
        godown, batch = str(godown or "").strip() or sole, str(batch or "").strip()
        if not batch and not batchwise.get(key):
            batch = PRIMARY
        if godown and batch:
            rows = result.setdefault(key, {})
            rows[godown, batch] = rows.get((godown, batch), Decimal(0)) + Decimal(str(quantity or 0))
    return result


def choose(options, quantity, saved):
    """One place that held at least the returned quantity. More than one needs the administrator's choice."""
    fits = [place for place, held in (options or {}).items() if held >= quantity]
    if saved:
        chosen = (saved.get("godown"), saved.get("batch"))
        return chosen if chosen in fits else None
    return fits[0] if len(fits) == 1 else None


def confirmed_stock(doc, client, original, stock, already, review=None):
    """Stock lines for a confirmed or proven return, checked against the original invoice."""
    from app.services.return_stock import item_key, unit_key
    from app.services.trading_details import StockLine, normalize_stock_items
    review = review or confirmed(doc)
    if review["moved"] is False:
        return []
    source = normalize_stock_items(original.stock_items, original.voucher_type)
    options, result, used = places(original, client), [], set()
    for row in stock:
        key, quantity = item_key(row.get("name")), Decimal(str(row["quantity"]))
        prior = [item for item in source if item_key(item.get("name")) == key]
        if key in used or len(prior) != 1:
            raise HTTPException(422, "Return items must uniquely match the original invoice")
        used.add(key)
        old = prior[0]
        if (quantity + already.get(key, Decimal(0)) > Decimal(str(old["quantity"]))
                or unit_key(old.get("per")) != unit_key(row.get("per") or row.get("unit"))):
            raise HTTPException(422, "Return quantity or unit differs from the original invoice")
        place = choose(options.get(key), quantity, (review.get("places") or {}).get(key))
        if not place:
            raise HTTPException(422, f"Choose the warehouse and batch for the returned {old['name']}.")
        try:
            result.append(StockLine.model_validate({**row, "name": old["name"], "per": old["per"],
                                                    "godown": place[0], "batch": place[1]}).model_dump(mode="json"))
        except ValueError as exc:
            raise HTTPException(422, "Check the returned quantity, rate and amount.") from exc
    return result
