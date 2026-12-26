"""High-confidence document type overrides from explicit filename cues."""
from __future__ import annotations

import re
import copy


def classify_source_heading(data):
    """Recover only explicit document headings from independent source text."""
    result = copy.deepcopy(data)
    from app.services.source_decisions import account_table
    source = str(result.get('source_text') or result.get('source_title') or '')[:5000]
    # A bank can issue a tax invoice for a fee already deducted. Require both
    # an explicit fee heading and a named debited account before treating it
    # as a bank payment. An ordinary bank invoice remains a purchase invoice.
    fee_heading = re.search(r'^\s*tax invoice\s*[-–—]\s*bank (?:service )?(?:fee|charges?)\s*$', source, re.I | re.M)
    deduction = re.search(r'\b(?:deducted|debited) from (?:the account\s+)?([^\r\n]+?)\s+on\s+(?:\d|\w+\s+\d)', source, re.I)
    if fee_heading and deduction:
        account = deduction.group(1).strip().rstrip('.,;')
        if account and account.casefold() not in {'account', 'bank account', 'the account'}:
            result['source_classification_original_type'] = result.get('document_type')
            result['document_type'] = 'bank_charges_voucher'
            if result.get("bank_account") and str(result["bank_account"]).strip().casefold() != account.casefold():
                result["account_review"] = "Check the extracted bank against the printed account deduction."
                return result
            result['bank_account'] = account
            result['source_classification_reason'] = 'Explicit bank fee invoice and named account deduction'
            result.pop('verified_declared_side', None)
            return account_table(result)
    rules = ((r'BANK CHARGES (?:ADVICE|VOUCHER)', 'bank_charges_voucher'),
             (r'BANK INTEREST (?:ADVICE|VOUCHER)', 'bank_interest_received_voucher'),
             (r'PRO[ -]?FORMA (?:TAX )?INVOICE|(?:SALES )?QUOTATION|ESTIMATE', 'supporting_file'))
    matches = {kind for heading,kind in rules if re.search(r'^\s*(?:'+heading+r')\s*$',source,re.I|re.M)}
    if len(matches) == 1:
        kind = next(iter(matches))
        result['source_classification_original_type'] = result.get('document_type')
        result['document_type'] = kind
        result['source_classification_reason'] = 'Explicit heading in independent source text'
        result.pop('verified_declared_side', None)
    return account_table(result)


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

    These explicit schedule/workpaper/count/register cues take precedence over
    an extracted transaction label: the named files are evidence records, not
    financial events. Ordinary transaction filenames have no such cue.
    """
    data = dict(extracted or {})
    stem = re.sub(r"[^a-z0-9]+", "_", str(file_name or "").rsplit(".", 1)[0].casefold()).strip("_")
    cue = next(((pattern, category) for pattern, category in _SUPPORTING_FILENAME_RULES
                if pattern.search(stem)), None)
    if not cue:
        return data

    current = str(data.get("document_type") or "").casefold().replace(" ", "_")
    _, category = cue
    if current != "supporting_file":
        data["filename_classification_original_type"] = current or None
    data["document_type"] = "supporting_file"
    data["supporting_document_category"] = category
    data["classification_reason"] = "The filename identifies this as supporting month-end evidence, not a financial transaction."
    return data
