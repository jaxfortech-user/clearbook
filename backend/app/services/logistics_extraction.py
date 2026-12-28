"""Carry explicitly extracted document-wide stock locations to goods lines."""
import copy
import re
from app.services.source_decisions import usable, amount


def printed_locations(source):
    """Only labelled locations and explicit logistics references, never party address lines."""
    patterns = (
        r"^(?:Godown|Warehouse|Stock location)\s*:[ \t]*([^|;\n]{2,80})$",
        r"^(?:Delivery|GRN|PO)\s+[^|\n]+(?:\|[^|\n]*)*\|[ \t]*([^|.\n]{1,64} (?:warehouse|godown|depot))\.?$",
        r"^Against purchase order [\w/-]+\. ([^.\n]{1,64} (?:warehouse|godown|depot))\. Goods received\b",
        r"^([^.\n]{1,64} (?:warehouse|godown|depot))\. Delivery for\b",
        r"^([^|.\n]{1,64} (?:warehouse|godown|depot))[ \t]*\|[ \t]*Payment (?:due|terms)\b",
        r"^(?:Dispatched from|Deliver to|Received at) ([^.\n]{1,64} (?:warehouse|godown|depot))\.",
    )
    return {s.strip() for pattern in patterns for s in re.findall(pattern, source, re.I | re.M) if s.strip()}


def printed_stock(data):
    """Recover explicit stock fields on a copy, retaining discrepancies for review."""
    if not usable(data) or data.get("document_type") not in {
            "receipt_note", "grn", "delivery_note", "purchase_invoice", "sales_invoice",
            "credit_note", "debit_note", "purchase_order", "supplier_return_note", "customer_return_note"}:
        return data
    result = copy.deepcopy(data)
    source = data["source_text"]
    locations = printed_locations(source)
    items = [r for r in result.get("line_items") or [] if isinstance(r, dict)]
    for row in items:
        row.pop("batch_evidence", None)
    if locations:
        values = {s.casefold() for s in locations}
        values.update(str(row["godown"]).strip().casefold() for row in [result, *items] if row.get("godown"))
        if len(values) != 1:
            result["location_review"] = "Conflicting printed and extracted stock locations. Check the warehouse."
        else:
            result["godown"] = sorted(locations)[0]
            for row in items:
                if not row.get("godown"):
                    row["godown"] = result["godown"]
    lines = [s.strip() for s in source.splitlines() if s.strip()]
    headers = [i+3 for i in range(len(lines)-2) if lines[i].casefold() == "item"
               and lines[i+1].casefold() in {"received", "delivered", "qty", "quantity"}
               and lines[i+2].casefold() in {"batch", "lot"}]
    if len(headers) == 1:
        pos = headers[0]
        for row in items:
            if pos+2 >= len(lines):
                break
            label, qty, batch = lines[pos:pos+3]
            pos += 3
            if (label.casefold() != str(row.get("description")).strip().casefold()
                    or amount(qty) is None or amount(qty) <= 0 or amount(qty) != amount(row.get("quantity"))
                    or not re.fullmatch(r"[\w][\w.-]{0,63}", batch)):
                continue
            if any(r.get("batch") and str(r["batch"]).strip() != batch for r in (row, result)):
                result["location_review"] = f"Check the printed batch for {label}."
            else:
                row["batch"] = batch
                row["batch_evidence"] = " | ".join((label, qty, batch))
    return result


def _label_key(value):
    return re.sub(r"[^a-z0-9]", "", str(value or "").casefold())


def _description_keys(value):
    text = str(value or "").strip()
    return {_label_key(part) for part in [text, *re.split(r"\s*(?:/|\\\\|\||\n|\r|;)\s*", text)] if _label_key(part)}


_DISCLAIMER = re.compile(r"\bnot for (?:filing|commercial use)\b", re.I)


def _row_location_pairs(source, line_items, goods_keys):
    """Only read the location column of a labelled goods table."""
    lines = source.splitlines()
    item_keys = [_description_keys(item.get("description")) for item in line_items if isinstance(item, dict)]
    result = {}
    used = set()
    for item, keys in zip(line_items, item_keys):
        if not isinstance(item, dict):
            continue
        matches = [index for index, line in enumerate(lines) if _description_keys(line) & keys]
        # Do not guess when OCR repeats a product description or the source row
        # cannot be tied to exactly one extracted goods line.
        if len(matches) != 1 or matches[0] in used:
            return {}
        start = matches[0]
        used.add(start)
        if start + 3 >= len(lines):
            continue
        quantity, unit, candidate = lines[start + 1:start + 4]
        if not re.fullmatch(r"[\d,.]+", quantity.strip()) or not unit.strip():
            continue
        if _description_keys(candidate) & goods_keys or _DISCLAIMER.search(candidate):
            continue
        pair = re.fullmatch(r"\s*([^/]+?)\s*/\s*([^/]+?)\s*", candidate)
        if pair:
            result[id(item)] = (pair.group(1).strip(), pair.group(2).strip())
    return result


def _recover_note_location(result, source, line_items, kind):
    """Recover explicit dispatch/receipt locations and undo proven legacy footer pairs."""
    pattern = (r"^Dispatched from ([^./\r\n]+)\.\s+Sales invoice\b" if kind == "delivery_note"
               else r"^Received in full against [^.\r\n]+\. Supplier invoice [^.\r\n]+\. ([^./\r\n]+)\.\s*$")
    locations = {s.strip() for s in re.findall(pattern, source, re.I | re.M) if s.strip()}
    header = str(result.get("godown") or "").strip()
    if len(locations) > 1 or (locations and header and header.casefold() != next(iter(locations)).casefold()):
        result["location_review"] = "Conflicting stock locations on the supporting note. Review the source godown."
        return
    if locations and not header:
        result["godown"] = next(iter(locations))

    # The previous four-line lookahead could overwrite the last product with
    # a slash-separated disclaimer. Require both stored values and the actual
    # disclaimer in the original PDF. Never clear a location on name alone.
    footers = {tuple(part.strip() for part in line.split("/"))
               for line in source.splitlines() if line.count("/") == 1
               and _DISCLAIMER.search(line)}
    for item in line_items:
        if (str(item.get("godown")), str(item.get("batch"))) in footers:
            item.pop("godown", None)
            item.pop("batch", None)


def normalize_logistics_locations(data: dict) -> dict:
    result = copy.deepcopy(data)
    kind = str(result.get("document_type") or "").strip().lower().replace(" ", "_")
    if kind not in ("receipt_note", "grn", "delivery_note"):
        return printed_stock(result)
    result.pop("location_review", None)
    if "line_items" in (result.get("corrected_fields") or []):
        return result

    # Read only a labelled, unambiguous document-wide pair. Do not infer a
    # warehouse from the supplier/consignee address or a similar invoice.
    source = str(result.get("source_text") or "")
    line_items = [item for item in result.get("line_items") or [] if isinstance(item, dict)]
    goods_keys = set().union(*(_description_keys(item.get("description")) for item in line_items)) if line_items else set()
    rows = re.findall(
        r"^[ \t]*Godown[ \t]*/[ \t]*batch[ \t]*:?[ \t]*(?:\r?\n[ \t]*)?([^\r\n]+)",
        source, flags=re.I | re.M)
    # A table's "Godown / batch" column is followed by a goods description;
    # it is not a document-wide default. Exclude that heading from defaults.
    table_rows = [row for row in rows if _description_keys(row) & goods_keys]
    rows = [row for row in rows if row not in table_rows]
    old_defaults = result.get("logistics_defaults_source") or {}
    if old_defaults.get("label") == "Godown / batch" and old_defaults.get("value") in table_rows:
        bad_pair = tuple(part.strip() for part in old_defaults["value"].split("/"))
        if len(bad_pair) == 2:
            if (result.get("godown"), result.get("batch")) == bad_pair:
                result.pop("godown", None)
                result.pop("batch", None)
            for item in line_items:
                if (item.get("godown"), item.get("batch")) == bad_pair:
                    item.pop("godown", None)
                    item.pop("batch", None)
        result.pop("logistics_defaults_source", None)
    pairs = [tuple(part.strip() for part in row.split("/")) for row in rows]
    if len(pairs) == 1 and len(pairs[0]) == 2 and all(pairs[0]):
        godown, batch = pairs[0]
        # A conflicting extracted header needs review, not silent replacement.
        conflicts = any(result.get(key) and str(result[key]).strip() != value
                        for key, value in (("godown", godown), ("batch", batch)))
        if not conflicts:
            result["godown"] = godown
            result["batch"] = batch
            result["logistics_defaults_source"] = {"label": "Godown / batch", "value": rows[0].strip()}

    if not rows and not table_rows:
        _recover_note_location(result, source, line_items, kind)
    row_pairs = _row_location_pairs(source, line_items, goods_keys) if table_rows else {}
    for item in line_items:
        if not isinstance(item, dict):
            continue
        pair = row_pairs.get(id(item))
        if pair:
            # The row-level source text is authoritative. Extraction can
            # mistakenly place the full "Godown / batch" pair in one field
            # and the item description in the other when it reads this table.
            item["godown"], item["batch"] = pair
        for key in ("godown", "batch"):
            if not str(item.get(key) or "").strip() and isinstance(result.get(key), str) and result[key].strip():
                item[key] = result[key].strip()
    return printed_stock(result)
