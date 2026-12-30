"""Source arithmetic and release boundaries shared by preparation and approval."""
import copy
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

INVOICES = {'sales_invoice', 'purchase_invoice', 'credit_note', 'debit_note'}


# A printed label beside a document number. Wider wordings only fill a blank;
# they never overrule or contradict a reference that was already read.
_SETTLED_LABEL = re.compile(
    r'\b(?:(?:related|settles?|settling|settled|paying|paid|for|re|ref|reference)\s+(?:(?:tax|sales|purchase|supplier)\s+)?(?:invoice|bill)'
    r'|against(?:\s+(?:document|bill))?)\s*(?:no\.?|number|#)?\s*[:#-]?\s*([A-Z0-9][A-Z0-9/_-]*)(?![A-Z0-9/_-]|[.,]\d)', re.I)


def printed_settlements(data):
    """Document numbers printed as the item being settled, in source order."""
    own = {str(data.get(k) or '').strip().casefold() for k in ('document_number', 'invoice_number', 'payment_reference')}
    result = {}
    for match in _SETTLED_LABEL.finditer(str(data.get('source_text') or '')):
        ref = match[1].strip('-/_')
        labelled = re.search(r'invoice|bill', match[0][:match.start(1)-match.start()], re.I)
        numbered = any(c.isdigit() for c in ref) and (any(c.isalpha() for c in ref) or bool(labelled) and len(ref) >= 3)
        if numbered and ref.casefold() not in own:
            result.setdefault(ref.casefold(), ref)
    for ref in _settled_table(str(data.get('source_text') or '')):
        if ref.casefold() not in own:
            result.setdefault(ref.casefold(), ref)
    return list(result.values())


def _settled_table(text):
    """Numbers in the first column of a printed table of settled bills, one cell per line."""
    lines, found = [" ".join(line.split()) for line in text.splitlines() if line.strip()], []
    for i, line in enumerate(lines):
        if not re.fullmatch(r'(?:(?:invoice|bill)s?\s+(?:settled|paid|cleared)|(?:settled|paid|cleared)\s+(?:invoice|bill)s?)', line, re.I):
            continue
        at = i+1
        while at < len(lines) and at <= i+4 and not any(c.isdigit() for c in lines[at]):
            at += 1
        columns = at-i-1
        while columns and at+columns < len(lines) and re.fullmatch(r'[A-Z0-9][A-Z0-9/_-]*\d[A-Z0-9/_-]*', lines[at], re.I) \
                and all(re.fullmatch(r'(?:[A-Z]{3}\s+)?-?[\d,]+\.\d{2}', cell) for cell in lines[at+1:at+1+columns]):
            found.append(lines[at])
            at += columns+1
    return found


CAPITAL_HEADING = re.compile(r"(?:(?:owner|partner|shareholder)(?:['\u2019]?s)?\s+)?capital\s+(?:contribution|introduction|introduced|injection)"
                             r"(?:\s+(?:receipt|voucher|advice|note))?", re.I)


def capital_receipt(data):
    """The capital account for money the owner puts in, or None. The document must say so in its heading."""
    data = data or {}
    if (str(data.get("document_type") or "") != "receipt" or data.get("settles_invoice_number")
            or data.get("settlement_allocations") or data.get("_reviewed_allocations")):
        return None
    lines = [" ".join(line.split()) for line in str(data.get("source_text") or "").splitlines() if line.strip()]
    if sum(bool(CAPITAL_HEADING.fullmatch(line)) for line in lines) != 1:
        return None
    named = {lines[i+1] for i, line in enumerate(lines[:-1])
             if re.fullmatch(r"(?:offset|credit|contra)\s+(?:ledger|account)\s*:?", line, re.I)}
    named |= {found[1].strip() for line in lines
              if (found := re.fullmatch(r"(?:offset|credit|contra)\s+(?:ledger|account)\s*:\s*(.+)", line, re.I))}
    if not named:
        return "Owner Capital"
    # A printed account that is not a capital account contradicts the heading, so a person decides.
    account = next(iter(named))
    return account if len(named) == 1 and re.search(r"\bcapital\b", account, re.I) and len(account) <= 100 else None


def settlement_reference(data):
    result = copy.deepcopy(data)
    if result.get('document_type') not in {'receipt', 'payment_voucher'}:
        return result
    if result.get('_reviewed_allocations') or 'settles_invoice_number' in (result.get('corrected_fields') or []):
        return result
    source = str(result.get('source_text') or '')
    matches = re.findall(r'\b(?:against\s+invoice|per\s+invoice|full\s+settlement\s+of|received\s+on\s+account\s+of)\s*[:#]?\s*([A-Z0-9][A-Z0-9/_-]*)', source, re.I)
    references = {r.casefold(): r for r in matches if any(c.isdigit() for c in r)}
    existing = str(result.get('settles_invoice_number') or '').strip()
    if len(references) > 1 or existing and references and existing.casefold() not in references:
        result['settlement_reference_review'] = 'Review multiple or conflicting invoice allocations for this settlement.'
    elif len(references) == 1 and not existing:
        result['settles_invoice_number'] = next(iter(references.values()))
        result['settlement_reference_source'] = 'explicit invoice label in independent source text'
    elif not existing:
        printed = printed_settlements(result)
        if len(printed) > 1:
            result['settlement_reference_review'] = 'Review multiple or conflicting invoice allocations for this settlement.'
        elif printed:
            result['settles_invoice_number'] = printed[0]
            result['settlement_reference_source'] = 'printed document label in independent source text'
    return result


def amount(value):
    try:
        result = Decimal(str(value or 0))
        if not result.is_finite():
            raise ValueError('Review a non-finite source amount')
        return result
    except (InvalidOperation, TypeError) as exc:
        raise ValueError('Review an invalid source amount') from exc


def nonfinancial_heading(data):
    source = str(data.get('source_text') or data.get('source_title') or '')[:5000]
    return bool(re.search(r'^\s*(?:pro[ -]?forma\s+(?:tax\s+)?invoice|quotation|sales quotation|estimate)\s*$', source, re.I | re.M))


def source_amounts(data):
    """Remove a duplicated model header discount only with complete source proof."""
    result = copy.deepcopy(data)
    source = str(data.get('source_text') or '')
    if not source or data.get('document_type') not in INVOICES:
        return result
    if re.search(r'^\s*(?:document|invoice|additional)\s+discount\s*[:=-]?\s*\d', source, re.I | re.M):
        return result
    try:
        discount = amount(data.get('discount_amount'))
        lines = data.get('line_items') or []
        net, tax, total = (amount(data.get(k)) for k in ('subtotal','vat_amount','total_amount'))
        if (discount > 0 and lines and abs(net+tax-total) <= Decimal('.01')
                and abs(sum(amount(x.get('amount')) for x in lines)-net) <= Decimal('.01')
                and abs(sum(amount(x.get('discount_amount')) for x in lines)-discount) <= Decimal('.01')
                and all(x.get('quantity') is not None and x.get('unit_price') is not None and
                    abs(amount(x['quantity'])*amount(x['unit_price'])-amount(x.get('discount_amount'))-amount(x.get('amount'))) <= Decimal('.01') for x in lines)):
            result['model_document_discount'] = data.get('discount_amount')
            result['discount_amount'] = 0
            result['discount_normalization_reason'] = 'Printed line discounts already reconcile rows, subtotal and tax; no additional document discount is labelled.'
    except ValueError:
        pass
    return result


def review_reason(data):
    if data.get('settlement_reference_review'):
        return data['settlement_reference_review']
    if nonfinancial_heading(data):
        return 'This is a quotation or pro forma document, not a financial invoice.'
    if str(data.get('currency') or 'AED').strip().upper() != 'AED':
        return 'Foreign currency requires reviewed exchange-rate support before posting.'
    if any(data.get(k) for k in ('vendor_gstin', 'buyer_gstin', 'gst_amount', 'cgst_amount', 'sgst_amount', 'igst_amount')):
        return 'Non-UAE tax fields require a separate jurisdiction workflow before posting.'
    treatment = str(data.get('tax_treatment') or '').casefold().replace(' ', '_')
    if not data.get('_reviewed_tax') and (treatment in {'reverse_charge', 'import_vat', 'self_accounted'} or re.search(
            r'\breverse[ -]charge\b', str(data.get('source_text') or data.get('notes') or ''), re.I)):
        return 'Reverse-charge or self-accounted tax requires explicit accounting and tax review.'
    if data.get('multiple_invoices'):
        return 'Split separate invoices before preparing a financial voucher.'
    kind = data.get('document_type')
    if kind == 'debit_note':
        return 'Confirm the issuer, accounting direction and original invoice for this debit note.'
    try:
        total = amount(data.get('total_amount'))
        if kind in INVOICES and total <= 0:
            return 'Review the positive invoice or credit-note total before preparation.'
        if kind in INVOICES and data.get('subtotal') is not None:
            net, tax, discount = (amount(data.get(k)) for k in ('subtotal', 'vat_amount', 'discount_amount'))
            if discount < 0 or discount > net or tax < 0:
                return 'Review the source discount, tax and net amounts.'
            if abs(net - discount + tax - total) > Decimal('.01'):
                return 'The source subtotal, document discount and VAT do not reconcile to its total.'
    except ValueError as exc:
        return str(exc)
    return None


def invoice_amounts(data):
    """Allocate a printed header discount without altering the source document.

    Source subtotal and rows must describe the same before-header-discount base.
    Effective rates are derived later by stock normalization. The final row
    receives the rounding remainder, so allocations always reconcile exactly.
    """
    result = copy.deepcopy(data)
    # Vision can correctly preserve the printed gross rate while already
    # extracting a net line amount. Reconcile that explicit arithmetic before
    # applying discounts, keeping the printed rate available as provenance.
    for line in result.get('line_items') or []:
        if not isinstance(line, dict):
            continue
        qty, rate, net, tax_rate, line_discount = (amount(line.get(k)) for k in
            ('quantity', 'unit_price', 'amount', 'vat_rate', 'discount_amount'))
        if qty > 0 and tax_rate > 0 and not line_discount and abs(qty*rate-net) > Decimal('.01'):
            gross = (net*(1+tax_rate/100)).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
            if abs(qty*rate-gross) <= Decimal('.01'):
                line['source_unit_price'] = line.get('unit_price')
                line['unit_price'] = float((net/qty).quantize(Decimal('.000001'), rounding=ROUND_HALF_UP))
    discount = amount(data.get('discount_amount'))
    if not discount or data.get('document_type') not in INVOICES:
        return result
    lines = result.get('line_items') or []
    net = amount(result.get('subtotal'))
    if net <= 0 or discount < 0 or discount >= net:
        raise ValueError('Review the document discount and positive taxable base.')
    if lines:
        values = [amount(line.get('amount')) for line in lines]
        if any(v <= 0 for v in values) or abs(sum(values) - net) > Decimal('.01'):
            raise ValueError('Document discount allocation needs complete, reconciled source lines.')
        left = discount
        for i, (line, value) in enumerate(zip(lines, values)):
            share = left if i == len(lines)-1 else (discount * value / net).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
            left -= share
            line['amount'] = float(value - share)
            line['discount_amount'] = float(amount(line.get('discount_amount')) + share)
            line['allocated_document_discount'] = float(share)
    result['subtotal'] = float(net-discount)
    result['discount_amount'] = 0
    return result
