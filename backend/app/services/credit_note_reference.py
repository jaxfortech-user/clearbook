"""Recover explicit original-invoice references from credit-note source text."""
import copy
import re


REFERENCE = re.compile(
    r"\b(?:original\s+(?:supplier\s+|sales\s+|purchase\s+|customer\s+)?invoice|"
    r"invoice\s+(?:being\s+credited|being\s+reversed)|credit\s+against\s+invoice)"
    r"(?:\s+reference)?\s*(?:(?:number|no\.?)\s*)?[:#]?\s*([A-Z0-9][A-Z0-9/_-]*)", re.I)


def normalize_credit_reference(data):
    result = copy.deepcopy(data)
    if result.get('document_type') != 'credit_note':
        return result
    result.pop('credit_reference_review', None)
    # Reviewer choices take priority; never replace a deliberate correction.
    if 'reference_invoice_number' in (result.get('corrected_fields') or []):
        return result
    references = {}
    for match in REFERENCE.finditer(str(result.get('source_text') or '')[:1000000]):
        number = match.group(1)
        if not any(ch.isdigit() for ch in number) or re.fullmatch(r'\d{4}-\d{2}-\d{2}', number):
            continue
        references.setdefault(number.casefold(), number)
    if len(references) > 1:
        result['credit_reference_review'] = 'More than one original invoice is referenced. Review the credit note allocation.'
        return result
    if not references:
        return result
    number = next(iter(references.values()))
    existing = str(result.get('reference_invoice_number') or '').strip()
    if existing and existing.casefold() != number.casefold():
        result['credit_reference_review'] = 'The extracted original invoice reference conflicts with the source text.'
        return result
    if not existing:
        result['reference_invoice_number'] = number
        result['credit_reference_source'] = 'labelled original invoice in source text'
    return result
