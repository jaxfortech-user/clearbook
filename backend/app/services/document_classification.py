"""High-confidence document type overrides from explicit filename cues."""
from __future__ import annotations

import re


_SUPPORTING_FILENAME_RULES = (
    (re.compile(r"(?:^|_)correction_workpaper(?:_|$)"), "bank_reconciliation_correction_workpaper"),
    (re.compile(r"(?:^|_)reconciliation_workpaper(?:_|$)"), "bank_reconciliation_workpaper"),
    (re.compile(r"(?:^|_)outstanding_schedule(?:_|$)"), "outstanding_schedule"),
    (re.compile(r"(?:^|_)cheque_schedule(?:_|$)"), "cheque_schedule"),
    (re.compile(r"(?:^|_)charge_schedule(?:_|$)"), "charge_schedule"),
    (re.compile(r"(?:^|_)cost_centre_allocations?(?:_|$)"), "cost_centre_allocation"),
    (re.compile(r"(?:^|_)fixed_asset_register(?:_|$)"), "fixed_asset_register"),
    (re.compile(r"(?:^|_)stock_count(?:_|$)"), "stock_count"),
    (re.compile(r"(?:^|_)cash_count(?:_|$)"), "cash_count"),
    (re.compile(r"(?:^|_)month_end_checklist(?:_|$)"), "month_end_checklist"),
    (re.compile(r"(?:^|_)completeness_declaration(?:_|$)"), "completeness_declaration"),
)


def classify_named_supporting_document(file_name: str, extracted: dict | None) -> dict:
    """Classify unmistakable schedules/workpapers as evidence, never as postings.

    Filename cues only override an uncertain generic label or a bank-statement
    false positive. They do not replace a confidently extracted transaction
    document type.
    """
    data = dict(extracted or {})
    stem = re.sub(r"[^a-z0-9]+", "_", str(file_name or "").rsplit(".", 1)[0].casefold()).strip("_")
    cue = next(((pattern, category) for pattern, category in _SUPPORTING_FILENAME_RULES
                if pattern.search(stem)), None)
    if not cue:
        return data

    current = str(data.get("document_type") or "").casefold().replace(" ", "_")
    if current not in {"", "other", "bank_statement", "supporting_file"}:
        return data

    _, category = cue
    if current != "supporting_file":
        data["filename_classification_original_type"] = current or None
    data["document_type"] = "supporting_file"
    data["supporting_document_category"] = category
    data["classification_reason"] = "The filename identifies this as supporting month-end evidence, not a financial transaction."
    return data
