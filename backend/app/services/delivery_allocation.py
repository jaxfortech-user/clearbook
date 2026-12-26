"""Safely match extracted delivery note documents to invoice stock lines."""
import re
from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from app.models.document import Document
from app.services.logistics_extraction import normalize_logistics_locations
from app.services.line_classification import canonical_unit, physical_unit, same_stock_code, stock_identity


def _key(value):
    return re.sub(r"[^a-z0-9]", "", str(value or "").casefold())


def _item_name_keys(value,item_aliases=None):
    """Return exact normalized labels, including labels paired with SKU aliases.

    Source systems commonly print ``SKU / human description`` on one line. Split
    only on explicit separators; do not fuzzy-match arbitrary descriptions.
    """
    text = str(value or "").strip()
    parts = re.split(r"\s+/\s+|[|\n\r;]", text)
    keys = {_key(part) for part in [text, *parts] if _key(part) and not physical_unit(part)
            and not re.match(r"^\s*(?:batch|lot)\b", part, re.I)}
    for source,target in (item_aliases or {}).items():
        if _key(source) in keys:
            name=target.get('name') if isinstance(target,dict) else target
            keys.update(_item_name_keys(name))
    return keys


def _matches_stock(item, stock, aliases):
    left, _ = stock_identity(item)
    right, _ = stock_identity(stock)
    if len(left) > 1 or len(right) > 1:
        return False
    for source, target in (aliases or {}).items():
        name = target.get("name") if isinstance(target, dict) else target
        if (str(source).strip().casefold() == str(item["description"]).strip().casefold()
                and str(name).strip().casefold() == str(stock.get("name")).strip().casefold()):
            return True
    if left and right:
        return same_stock_code(item, stock)
    return bool(_item_name_keys(item["description"], aliases) & _item_name_keys(stock.get("name"), aliases))


def _unit_key(value):
    key = _key(canonical_unit(value))
    return {"metres": "metre", "meters": "metre", "meter": "metre",
            "pieces": "pcs", "piece": "pcs", "nos": "pcs", "number": "pcs"}.get(key, key)


def _note_number(data):
    return str(data.get("delivery_note_number") or data.get("document_number")
               or data.get("invoice_number") or "").strip()


def _invoice_note_headers(extracted, existing_notes=None):
    headers = {}
    for raw in extracted.get("delivery_notes") or []:
        if not isinstance(raw, dict):
            continue
        number = str(raw.get("delivery_note_no") or raw.get("number") or "").strip()
        if number:
            headers[_key(number)] = {**raw, "delivery_note_no": number}
    if extracted.get("delivery_note_number"):
        number = str(extracted["delivery_note_number"]).strip()
        headers.setdefault(_key(number), {"delivery_note_no": number})
    # The saved voucher can contain a note reference entered from the invoice
    # or a prior source review even when invoice extraction missed that field.
    # Use only the exact number as a link; the candidate must still be an
    # extracted delivery-note document for this company and match its items.
    for raw in existing_notes or []:
        if not isinstance(raw, dict):
            continue
        number = str(raw.get("delivery_note_no") or raw.get("number") or "").strip()
        if number:
            headers.setdefault(_key(number), {**raw, "delivery_note_no": number})
    return headers


def _source_note(data):
    number = _note_number(data)
    if not number:
        return None
    date = data.get("document_date") or data.get("invoice_date") or data.get("date")
    note = {
        "delivery_note_no": number,
        "date": date,
        "dispatch_doc_no": data.get("dispatch_doc_no"),
        "dispatched_through": data.get("dispatched_through"),
        "destination": data.get("destination"),
        "carrier_name": data.get("carrier_name"),
        "bill_of_lading_no": data.get("bill_of_lading_no"),
        "bill_of_lading_date": data.get("bill_of_lading_date"),
        "motor_vehicle_no": data.get("motor_vehicle_no"),
        "consignee_name": data.get("consignee_name"),
        "consignee_address": data.get("consignee_address"),
        "consignee_state": data.get("consignee_state"),
        "consignee_country": data.get("consignee_country"),
        "notes": data.get("notes"),
    }
    return note


async def requires_linked_notes(db, invoice_doc, data, *, purchase=False, existing_notes=None):
    """Use linked movements only when source evidence actually references notes."""
    if existing_notes or data.get('receipt_notes' if purchase else 'delivery_notes') or data.get('receipt_note_number' if purchase else 'delivery_note_number'):
        return True
    reference = _key(data.get('document_number') or data.get('invoice_number'))
    if not reference:
        return False
    rows = (await db.execute(select(Document).where(Document.tenant_id == invoice_doc.tenant_id,
        Document.client_id == invoice_doc.client_id, Document.id != invoice_doc.id,
        Document.status.in_(['extracted','needs_review','reviewed','voucher_created'])))).scalars().all()
    kinds = {'receipt_note','grn'} if purchase else {'delivery_note'}
    return any((row.extracted_data or {}).get('document_type') in kinds and
        _key((row.extracted_data or {}).get('related_invoice_number') or
             (row.extracted_data or {}).get('reference_invoice_number')) == reference for row in rows)


async def allocate_delivery_notes(db, invoice_doc, invoice_data, stock_items, purchase=False,item_aliases=None,existing_notes=None):
    """Return (notes, ready, message); only ready plans are suitable for linked posting."""
    note_label = "receipt note (GRN)" if purchase else "delivery note"
    note_label_plural = "receipt notes (GRNs)" if purchase else "delivery notes"
    if not stock_items:
        return [], False, "The invoice has no extracted stock lines."

    if purchase:
        invoice_data = {**invoice_data, "delivery_notes": [
            {**note, "delivery_note_no": note.get("receipt_note_no") or note.get("number")}
            for note in invoice_data.get("receipt_notes", []) if isinstance(note, dict)],
            "delivery_note_number": invoice_data.get("receipt_note_number")}
    invoice_number = _key(invoice_data.get("document_number") or invoice_data.get("invoice_number"))
    headers = _invoice_note_headers(invoice_data, existing_notes)
    query = select(Document).where(
        Document.tenant_id == invoice_doc.tenant_id,
        Document.client_id == invoice_doc.client_id,
        Document.id != invoice_doc.id,
        Document.status.in_(["extracted", "needs_review", "reviewed", "voucher_created"]),
    )
    rows = (await db.execute(query)).scalars().all()
    candidates = []
    for row in rows:
        data = normalize_logistics_locations(row.extracted_data or {})
        expected_type = "receipt_note" if purchase else "delivery_note"
        if data.get("document_type") not in (("receipt_note", "grn") if purchase else ("delivery_note",)) or row.document_type not in ((None, "receipt_note", "grn") if purchase else (None, "delivery_note")):
            continue
        if purchase:
            data = {**data, "delivery_note_number": data.get("receipt_note_number") or data.get("document_number")}
        number = _note_number(data)
        number_key = _key(number)
        if not number_key:
            continue
        related = _key(data.get("related_invoice_number") or data.get("reference_invoice_number"))
        if related and related != invoice_number:
            continue
        # A numbered note explicitly listed on this invoice is also a strong link
        # when the delivery note itself omits its related-invoice field.
        if related == invoice_number or number_key in headers:
            candidates.append((row, data, number_key))

    by_number = {}
    for candidate in candidates:
        by_number.setdefault(candidate[2], []).append(candidate)
    if not by_number:
        return [], False, f"No extracted {note_label} documents linked to this invoice were found. Upload the {note_label_plural} to fill these quantities automatically."
    ambiguous = [number for number, matches in by_number.items() if len(matches) > 1]
    if ambiguous:
        return [], False, f"More than one active {note_label} has the same number. Archive the duplicate or review the source documents before allocating stock."

    ordered_keys = [key for key in headers if key in by_number]
    ordered_keys.extend(key for key in by_number if key not in headers)
    missing = [headers[key]["delivery_note_no"] for key in headers if key not in by_number]
    if missing:
        return [], False, f"Source {note_label_plural} are missing for: " + ", ".join(missing) + ". Upload or review them before posting linked stock notes."

    totals = [Decimal("0") for _ in stock_items]
    existing_allocations = {}
    for old_note in existing_notes or []:
        if not isinstance(old_note, dict):
            continue
        old_number = _key(old_note.get("delivery_note_no") or old_note.get("receipt_note_no") or old_note.get("number"))
        for allocation in old_note.get("allocations") or []:
            if not isinstance(allocation, dict):
                continue
            try:
                old_index = int(allocation.get("stock_line_index"))
            except (TypeError, ValueError):
                continue
            existing_allocations[(old_number, old_index)] = allocation
    result = []
    for number_key in ordered_keys:
        row, data, _ = by_number[number_key][0]
        if data.get("location_review"):
            return [], False, f"{_note_number(data)}: {data['location_review']}"
        note = _source_note(data)
        if not note or not note.get("date"):
            return [], False, f"{note_label.title()} {_note_number(data)} is missing its date. Correct its extraction before allocating stock."
        header = headers.get(number_key, {})
        note = {key: value if value not in (None, "") else header.get(key)
                for key, value in note.items()}
        allocations = []
        line_items = data.get("line_items") or []
        if not line_items:
            return [], False, f"{note_label.title()} {note['delivery_note_no']} has no extracted goods quantities. Re-extract or correct the source document."
        for item in line_items:
            if not isinstance(item, dict) or not item.get("description"):
                return [], False, f"A goods line on {note['delivery_note_no']} could not be identified. Review its extraction."
            from app.services.line_classification import split_stock_description
            try:
                item = split_stock_description(item)
            except ValueError as exc:
                return [], False, str(exc)
            matches = [i for i, stock in enumerate(stock_items)
                       if _matches_stock(item, stock, item_aliases)]
            if len(matches) != 1:
                return [], False, f"Could not match '{item.get('description')}' on {note['delivery_note_no']} to one invoice item. Review the item descriptions."
            index = matches[0]
            invoice_unit = _unit_key(stock_items[index].get("per") or stock_items[index].get("unit"))
            delivered_unit = _unit_key(item.get("unit") or item.get("per"))
            if delivered_unit and invoice_unit and delivered_unit != invoice_unit:
                return [], False, f"The unit for '{item.get('description')}' on {note['delivery_note_no']} differs from the invoice. Review the source documents."
            try:
                quantity = Decimal(str(item.get("quantity")))
            except (InvalidOperation, TypeError):
                quantity = Decimal("0")
            if not quantity.is_finite() or quantity <= 0:
                return [], False, f"A delivered quantity on {note['delivery_note_no']} is missing or invalid. Review its extraction."
            prior = existing_allocations.get((number_key, index), {})
            godown = item.get("godown") or data.get("godown") or prior.get("godown")
            invoice_location = stock_items[index].get("godown")
            if godown and invoice_location and str(godown).strip().casefold() != str(invoice_location).strip().casefold():
                return [], False, f"Check the warehouse on {note['delivery_note_no']} against the invoice."
            godown = godown or invoice_location
            batch = item.get("batch") or data.get("batch") or prior.get("batch")
            invoice_batch = stock_items[index].get("batch")
            if invoice_batch and batch and str(invoice_batch).strip().casefold() != str(batch).strip().casefold():
                return [], False, f"Check the batch on {note['delivery_note_no']} against the invoice."
            allocations.append({"stock_line_index": index, "quantity": str(quantity),
                                "godown": str(godown or "").strip(), "batch": str(batch or "").strip()})
            totals[index] += quantity
        if len({a["stock_line_index"] for a in allocations}) != len(allocations):
            return [], False, f"{note_label.title()} {note['delivery_note_no']} repeats an invoice item. Review its extracted lines."
        note["allocations"] = allocations
        result.append(note)

    for index, stock in enumerate(stock_items):
        try:
            expected = Decimal(str(stock.get("quantity")))
        except (InvalidOperation, TypeError):
            expected = Decimal("0")
        if not expected.is_finite() or expected <= 0 or totals[index] != expected:
            return [], False, (f"{note_label.title()} quantities for {stock.get('name')} total {totals[index]} "
                               f"but the invoice has {expected}. Review the source documents; quantities were not auto-filled.")
    if purchase:
        result = [{**{k: v for k, v in note.items() if k != "delivery_note_no"},
                   "receipt_note_no": note["delivery_note_no"]} for note in result]
    return result, True, None
