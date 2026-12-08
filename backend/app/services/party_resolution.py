"""Decide which side our company is on, and who the counterparty is, from the document's own text.

The model's vendor/buyer labels are unreliable; the text layer is exact and our TRN is known.
Rules, in order:
  1. A TRN printed under a "Bill to" label is the buyer block. If it is ours, we are the buyer.
  2. Otherwise the letterhead (first TRN on the page) is the issuer. If it is ours, we are the issuer.
  3. Anything else is undecided and goes to review.
The counterparty is the labelled party block (Party, Issued to, Customer, Supplier...) that is not ours,
falling back to the other side of the letterhead / bill-to pair.
"""
import re
import copy

TRN_RE = re.compile(r"TRN[:\s#.\-]*(\d{15})(?!\d)", re.IGNORECASE)
BILL_TO_RE = re.compile(r"^\s*(?:bill\s+to|buyer\s*/\s*bill\s+to|issued\s+to|credit\s+issued\s+to(?:\s+(?:buyer|customer))?)\s*:?\s*(.*)$", re.IGNORECASE)
PARTY_LABEL_RE = re.compile(
    r"^\s*(party|issued\s+by|customer(?:\s*/\s*consignee)?|sold\s+to|supplier(?:\s*/\s*(?:invoice\s+)?issuer)?|credit\s+note\s+issuer|vendor|seller|bill\s+from|received\s+from|paid\s+to)(?:\s*:\s*|\s{2,}|(?=\s*$))\s*(.*)$",
    re.IGNORECASE)
LABEL_WORDS = {"party", "bill to", "buyer / bill to", "issued by", "issued to", "customer", "customer / consignee", "supplier", "supplier / issuer", "vendor", "seller", "sold to", "bill from",
               "supplier / invoice issuer", "received from", "paid to", "tax invoice", "supplier tax invoice", "credit note",
               "credit note issuer", "credit issued to", "credit issued to buyer", "credit issued to customer"}
MAX_TEXT = 1000000


def digits(value) -> str:
    return re.sub(r"\D", "", str(value or ""))


def extract_text(path: str) -> str:
    """Text layer of a PDF in reading order; empty when there is none or the file can't be read."""
    if not str(path).lower().endswith(".pdf"):
        return ""
    try:
        import pymupdf  # PyMuPDF, already a backend dependency
        with pymupdf.open(path) as doc:
            pages=[page.get_text('text') for page in doc]
            if any(not page.strip() for page in pages): return ''
            text="\n".join(pages)
            if len(text)>MAX_TEXT: raise ValueError('Source text is too large for complete verification')
            return text
    except Exception:
        return ""


def _name_from_line(text: str) -> str:
    text = text.split("TRN", 1)[0].strip().strip(",|:").strip()
    return text


def _is_label(line: str) -> bool:
    return line.strip().rstrip(":").strip().lower() in LABEL_WORDS


def _labelled_blocks(lines: list) -> list:
    """Read labelled blocks, including adjacent headings from two-column PDFs.

    Some text layers emit both headings, then the full left party, then the
    full right party. Consume one TRN-terminated block per heading in order;
    never attach the first party's TRN to both headings.
    """
    def heading(line):
        m = BILL_TO_RE.match(line)
        kind = "buyer" if m else None
        if not m:
            m = PARTY_LABEL_RE.match(line)
            kind = "party" if m else None
        if not m:
            return None
        return kind, (m.group(m.lastindex) if m.lastindex else "").strip()

    blocks = []
    i = 0
    while i < len(lines):
        first = heading(lines[i])
        if first is None:
            i += 1
            continue
        headings = [first]
        cursor = i + 1
        if not first[1]:
            while cursor < len(lines):
                following = heading(lines[cursor])
                if following is None or following[1]:
                    break
                headings.append(following)
                cursor += 1
        for kind, inline in headings:
            content = [inline] if inline else []
            found = TRN_RE.search(inline)
            limit = min(cursor + 8, len(lines))
            while not found and cursor < limit and heading(lines[cursor]) is None:
                content.append(lines[cursor])
                found = TRN_RE.search(lines[cursor])
                cursor += 1
            if not found:
                # An incomplete block cannot justify shifting the remaining
                # column labels onto a different party.
                break
            name = next((_name_from_line(value) for value in content
                         if value.strip() and not _is_label(value) and _name_from_line(value)), "")
            blocks.append({"kind": kind, "trn": found.group(1), "name": name,
                           "text": '\n'.join(content)})
        i = max(i + 1, cursor)
    return blocks


def _letterhead(lines: list):
    """First TRN on the page: the issuer's own header. Name is the line above it."""
    for idx, line in enumerate(lines):
        t = TRN_RE.search(line)
        if t:
            name = _name_from_line(line)
            if not name:
                for prev in reversed(lines[:idx]):
                    if prev.strip() and not _is_label(prev) and not TRN_RE.search(prev):
                        name = prev.strip()
                        break
            return {"trn": t.group(1), "name": name}
    return None


def _counterparty_mailing(counter):
    """Read UAE mailing fields from the same labelled block as its TRN."""
    lines = [line.strip() for line in (counter.get('text') or '').splitlines() if line.strip()]
    if lines and _name_from_line(lines[0]) == counter['name']:
        lines.pop(0)
    lines = [line for line in lines if not TRN_RE.search(line)]
    if not lines:
        return {}
    location = re.fullmatch(r'(.+?),\s*(United Arab Emirates|UAE|U\.A\.E\.?)', lines[-1], re.IGNORECASE)
    if not location:
        return {}
    address = '\n'.join(lines[:-1]).strip()
    if not address:
        return {}
    return {'counterparty_address': address, 'counterparty_city': location.group(1).strip(),
            'counterparty_country': location.group(2).strip()}


def resolve_side(text: str, our_trn) -> dict:
    """Return role ('issuer' or 'buyer'), the counterparty TRN and name, and the evidence used."""
    ours = digits(our_trn)
    lines = (text or "").splitlines()
    blocks = _labelled_blocks(lines)
    head = _letterhead(lines)
    bill_to = [b for b in blocks if b["kind"] == "buyer"]
    party = [b for b in blocks if b["kind"] == "party" and b["trn"] != ours]

    if bill_to and bill_to[0]["trn"] == ours:
        counter = party[0] if party else (head if head and head["trn"] != ours else None)
        if counter:
            return {"role": "buyer", "counterparty_trn": counter["trn"], "counterparty_name": counter["name"],
                    "evidence": "our TRN in the Bill to block", **_counterparty_mailing(counter)}
        return {"role": None, "reason": "we are the buyer but no counterparty block was found"}

    if head and head["trn"] == ours:
        counter = party[0] if party else (bill_to[0] if bill_to and bill_to[0]["trn"] != ours else None)
        if counter:
            return {"role": "issuer", "counterparty_trn": counter["trn"], "counterparty_name": counter["name"],
                    "evidence": "our TRN in the letterhead", **_counterparty_mailing(counter)}
        return {"role": None, "reason": "we are the issuer but no counterparty block was found"}

    return {"role": None, "reason": "our TRN is not on this document's letterhead or Bill to block"}


def classify_invoice_direction(data: dict, our_trn, own_name: str = "") -> dict:
    """Resolve invoice direction before the UI suggests a declaration.

    AI invoice labels describe the seller's document inconsistently. Our role
    must instead agree with the company TRN in the source text. This only
    classifies invoices and credit notes; goods notes and settlements retain their
    separate meanings, and no user declaration or voucher is changed here.
    """
    result = copy.deepcopy(data)
    result.pop('verified_declared_side', None)
    result.pop('invoice_direction_review', None)
    kind = str(result.get('document_type') or '').strip().lower().replace(' ', '_')
    if kind not in ('purchase_invoice', 'sales_invoice', 'tax_invoice', 'credit_note'):
        return result
    if len(digits(our_trn)) != 15:
        result['invoice_direction_review'] = 'Set a valid company TRN to verify invoice direction'
        return result
    blocks = _labelled_blocks((result.get('source_text') or '').splitlines())
    buyers = {block['trn'] for block in blocks if block['kind'] == 'buyer'}
    head = _letterhead((result.get('source_text') or '').splitlines())
    if len(buyers) > 1 or (digits(our_trn) in buyers and head and head['trn'] == digits(our_trn)):
        result['invoice_direction_review'] = 'Conflicting supplier and buyer identities in source text'
        return result
    resolved = resolve_side(result.get('source_text') or '', our_trn)
    if not resolved.get('role'):
        result['invoice_direction_review'] = resolved.get('reason') or 'Invoice direction could not be verified from source text'
        return result
    originals = result.get('model_values')
    originals = dict(originals) if isinstance(originals, dict) else {}
    for field in ('document_type', 'vendor_name', 'vendor_trn', 'buyer_name', 'buyer_trn'):
        originals.setdefault(field, result.get(field))
    result['model_values'] = originals
    buyer = resolved['role'] == 'buyer'
    if kind == 'credit_note':
        result['document_type'] = 'credit_note'
        result['verified_declared_side'] = 'supplier_credit_note' if buyer else 'our_credit_note'
    else:
        result['document_type'] = 'purchase_invoice' if buyer else 'sales_invoice'
        result['verified_declared_side'] = 'supplier_invoice' if buyer else 'our_sales_invoice'
    result['party_resolution'] = resolved
    counter = resolved['counterparty_name']
    counter_trn = resolved['counterparty_trn']
    if buyer:
        result.update(vendor_name=counter, vendor_trn=counter_trn, buyer_trn=digits(our_trn))
        if own_name: result['buyer_name'] = own_name
    else:
        result.update(buyer_name=counter, buyer_trn=counter_trn, vendor_trn=digits(our_trn))
        if own_name: result['vendor_name'] = own_name
    prefix = 'vendor' if buyer else 'buyer'
    for field in ('address', 'city', 'country'):
        key = f'{prefix}_{field}'
        originals.setdefault(key, result.get(key))
        result[key] = resolved.get(f'counterparty_{field}')
    return result
