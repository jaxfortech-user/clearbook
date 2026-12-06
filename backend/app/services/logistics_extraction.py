"""Carry explicitly extracted document-wide stock locations to goods lines."""
import copy
import re


def normalize_logistics_locations(data: dict) -> dict:
    result = copy.deepcopy(data)
    kind = str(result.get("document_type") or "").strip().lower().replace(" ", "_")
    if kind not in ("receipt_note", "grn", "delivery_note"):
        return result

    # Read only a labelled, unambiguous document-wide pair. Do not infer a
    # warehouse from the supplier/consignee address or a similar invoice.
    source = str(result.get("source_text") or "")
    rows = re.findall(
        r"^[ \t]*Godown[ \t]*/[ \t]*batch[ \t]*:?[ \t]*(?:\r?\n[ \t]*)?([^\r\n]+)",
        source, flags=re.I | re.M)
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

    for item in result.get("line_items") or []:
        if not isinstance(item, dict):
            continue
        for key in ("godown", "batch"):
            if not str(item.get(key) or "").strip() and isinstance(result.get(key), str) and result[key].strip():
                item[key] = result[key].strip()
    return result
