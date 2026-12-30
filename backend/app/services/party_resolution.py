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
import unicodedata

def canonical_digits(text):
    return ''.join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in str(text or ''))

TRN_RE = re.compile(r"(?:TRN|الرقم الضريبي|رقم التسجيل الضريبي)[:\s#.\-]*(\d{15})(?!\d)", re.IGNORECASE)
BILL_TO_RE = re.compile(r"^\s*(?:فاتورة إلى|المشتري|العميل|bill\s+to|buyer\s*/\s*bill\s+to|(?:to\s*/\s*recipient|customer\s*/\s*recipient)|issued\s+to|credit\s+issued\s+to(?:\s+(?:buyer|customer))?)(?:\s*:\s*|\s{2,}|\s*$)(.*)$", re.IGNORECASE)
PARTY_LABEL_RE = re.compile(
    r"^\s*(المورد|البائع|طرف|party|issued\s+by|from\s*/\s*issuer|customer(?:\s*/\s*consignee)?|sold\s+to|supplier(?:\s*/\s*(?:invoice\s+)?issuer)?|credit\s+note\s+issuer|vendor|seller|bill\s+from|received\s+from|paid\s+to)(?:\s*:\s*|\s{2,}|(?=\s*$))\s*(.*)$",
    re.IGNORECASE)
LABEL_WORDS = {"party", "bill to", "buyer / bill to", "customer / recipient", "from / issuer", "to / recipient", "issued by", "issued to", "customer", "customer / consignee", "supplier", "supplier / issuer", "vendor", "seller", "sold to", "bill from",
               "supplier / invoice issuer", "received from", "paid to", "tax invoice", "supplier tax invoice", "credit note",
               "credit note issuer", "credit issued to", "credit issued to buyer", "credit issued to customer"}
MAX_TEXT = 1000000


def digits(value) -> str:
    return re.sub(r"\D", "", canonical_digits(value))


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


# "Date of supply: 18 Apr 2026 / DN-5 / Dubai, UAE" ends like an address but is a fact about the invoice.
OTHER_FACT = re.compile(r"^\s*(?!address\b)[^\W\d][^\d:,]{1,40}:\s*\S"
                        r"|\b(?:\d{1,2}[\s/.-](?:\d{1,2}|[A-Za-z]{3,9})[\s/.-]\d{4}|\d{4}-\d{2}-\d{2})\b", re.I)


def _name_from_line(text: str) -> str:
    text = TRN_RE.split(text, 1)[0].strip(" ,|:/")
    return text


def _is_label(line: str) -> bool:
    return line.strip().rstrip(":").strip().lower() in LABEL_WORDS | {'المورد','البائع','المشتري','العميل','فاتورة إلى','الرقم الضريبي','رقم التسجيل الضريبي','فاتورة ضريبية'}


def _labelled_blocks(lines: list) -> list:
    """Read labelled blocks, including adjacent headings from two-column PDFs.

    Some text layers emit both headings, then the full left party, then the
    full right party. Consume one TRN-terminated block per heading in order;
    never attach the first party's TRN to both headings.
    """
    def heading(line):
        line=canonical_digits(line)
        # A bilingual heading can be emitted in either script order. Read only
        # complete label segments; never rewrite a party name or guess a TRN.
        segments=[unicodedata.normalize('NFKC',v).strip().rstrip(':').casefold() for v in line.split('/')]
        if len(segments)>1:
            if any(v in {'to','recipient','buyer','bill to','customer','المشتري','العميل','فاتورة إلى'} for v in segments):return 'buyer',''
            if any(v in {'from','issuer','supplier','seller','vendor','المورد','البائع'} for v in segments):return 'party',''
        m = BILL_TO_RE.match(line)
        kind = "buyer" if m else None
        if not m:
            m = PARTY_LABEL_RE.match(line)
            kind = "party" if m else None
        if not m:
            return None
        return kind, (m.group(m.lastindex) if m.lastindex else "").strip()

    lines=[canonical_digits(line) for line in lines]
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
            # Some PDFs print the address after the TRN. Keep those lines
            # with this party so the next column cannot inherit its address.
            while cursor < len(lines) and looks_like_address(lines[cursor]) and not OTHER_FACT.search(lines[cursor]):
                content.append(lines[cursor])
                cursor += 1
            name = next((_name_from_line(value) for value in content
                         if value.strip() and not _is_label(value) and _name_from_line(value)), "")
            blocks.append({"kind": kind, "trn": found.group(1), "name": name,
                           "text": '\n'.join(content)})
        i = max(i + 1, cursor)
    return blocks


COUNTRY = re.compile(r"(.+),\s*(United Arab Emirates|UAE|U\.A\.E\.?|India|IN|Saudi Arabia|Qatar|Oman|Bahrain|Kuwait)$", re.I)
ADDRESS = re.compile(r"^(?:address\s*:|(?:warehouse|shop|unit|office|suite|floor|depot|plot|building|flat|room|studio|villa|p\.?\s*o\.?\s*box)\s*[-#: ]*\d|\d+[\w -]*\s(?:street|road|avenue|lane|st|rd)\b)", re.I)


def looks_like_address(name):
    value = str(name or '').strip(' ,|:/')
    legal_suffix = re.search(r"\b(?:llc|ltd|limited|inc|llp|fze|fzco|corp|gmbh)\.?$", value, re.I)
    return bool(not legal_suffix and (ADDRESS.match(value) or COUNTRY.fullmatch(value)
                                      or re.fullmatch(r"(?:Dubai|Sharjah|Ajman|Abu Dhabi|UAE|United Arab Emirates|India)", value, re.I)))


def _letterhead(lines):
    """Only read the contiguous header ending at the first TRN."""
    for i, raw in enumerate(lines):
        match = TRN_RE.search(raw)
        if not match:
            continue
        block = []
        for line in reversed(lines[max(0, i-6):i+1]):
            value = _name_from_line(line)
            if not value:
                continue
            if _is_label(value):
                break
            block.insert(0, value)
            if not looks_like_address(value) and not re.match(r'^\d+[, ]', value):
                break
        name = block[0] if block and not looks_like_address(block[0]) else ''
        return {"trn": match[1], "name": name, "text": "\n".join(block)}
    return None


def _counterparty_mailing(counter):
    lines = [_name_from_line(line) for line in counter.get("text", "").splitlines()]
    lines = [line for line in lines if line and not _is_label(line)]
    if not lines or lines.pop(0) != counter["name"] or not lines:
        return {}
    location = COUNTRY.fullmatch(lines.pop())
    if not location:
        return {}
    street, _, city = location[1].rpartition(",")
    if street.strip():
        lines.append(street.strip())
    if not lines or not city.strip() or re.search(r"[\d:/]", city) or any(OTHER_FACT.search(line) for line in lines):
        return {}
    return {"counterparty_address": "\n".join(lines), "counterparty_city": city.strip(),
            "counterparty_country": location[2]}


def reconcile_tax_fields(data, our_trn):
    """Retain original readings. Only discard duplicate IDs backed by labelled source text."""
    source = data.get("source_text") or ""
    printed = set(TRN_RE.findall(source))
    if len(digits(our_trn)) != 15 or digits(our_trn) not in printed:
        return data
    result = dict(data)
    originals = dict(data["model_values"]) if isinstance(data.get("model_values"), dict) else {}
    corrected = set(data.get("corrected_fields") or ())
    for side in ("vendor", "buyer"):
        field = side + "_gstin"
        value = str(data.get(field) or "").strip()
        if (field not in corrected and value in printed and value == digits(data.get(side + "_trn"))
                and not re.search(r"\bGST\s*IN\b", source, re.I)):
            originals.setdefault(field, value)
            result[field] = None
    if originals:
        result["model_values"] = originals
    return result


def one_digit_apart(value, target):
    """True when one reading is the other with a single digit dropped or repeated."""
    long, short = sorted((value, target), key=len, reverse=True)
    return len(long) == len(short)+1 and any(long[:i]+long[i+1:] == short for i in range(len(long)))


def repair_printed_trns(data):
    """Let the PDF's own text settle a dropped or repeated digit, on any document type.

    A reading changes only when it is not printed anywhere and exactly one printed TRN is one digit
    away. A warning ends only when its field now holds a printed TRN. Everything else stays held.
    """
    if data.get("source_text_method") != "pdf_text" or data.get("source_evidence_review"):
        return data
    source = canonical_digits(data.get("source_text"))
    printed = set(TRN_RE.findall(source))
    if not printed:
        return data
    corrected = set(data.get("corrected_fields") or ())
    updates = {}
    for field, other in (("vendor_trn", "buyer_trn"), ("buyer_trn", "vendor_trn")):
        value = digits(data.get(field))
        if not value or value in printed or field in corrected or re.search(rf"(?<!\d){value}(?!\d)", source):
            continue
        near = [trn for trn in printed if one_digit_apart(value, trn)]
        if len(near) == 1 and near[0] != digits(data.get(other)):
            updates[field] = near[0]
    if len(updates) == 2 and len(set(updates.values())) == 1:
        updates = {}
    result = data
    if updates:
        originals = dict(data["model_values"]) if isinstance(data.get("model_values"), dict) else {}
        for field in updates:
            originals.setdefault(field, data.get(field))
        result = {**data, **updates, "model_values": originals}
    flags = result.get("trn_review")
    if isinstance(flags, list) and flags:
        held = [f for f in flags if not (isinstance(f, dict) and f.get("field") in ("vendor_trn", "buyer_trn")
                                         and digits(result.get(f["field"])) in printed)]
        if len(held) != len(flags):
            result = {**result, "trn_review": held}
    return result


def reconcile_note(data, our_trn):
    """Use only two unambiguous printed identities. Never guess a missing digit."""
    data = repair_printed_trns(reconcile_tax_fields(data, our_trn))
    kind = data.get("document_type")
    if kind not in ("delivery_note", "receipt_note", "grn"):
        return data
    source = data.get("source_text") or ""
    ours = digits(our_trn)
    ids = set(TRN_RE.findall(source))
    if len(ids) != 2 or ours not in ids or len(re.findall(r'\bTRN\b', source, re.I)) != len(TRN_RE.findall(source)):
        return data
    resolved = resolve_side(source, ours)
    if not resolved.get("role") or (kind == "delivery_note" and resolved["role"] != "issuer"):
        return data
    other = resolved["counterparty_trn"]
    vendor, buyer = (ours, other) if kind == "delivery_note" else (other, ours)
    expected = {"vendor_trn": vendor, "buyer_trn": buyer}
    original = dict(data["model_values"]) if isinstance(data.get("model_values"), dict) else {}
    for field, target in expected.items():
        value = digits(data.get(field))
        if value == target:
            continue
        if field in (data.get("corrected_fields") or []):
            return data
        # Repair a missing or repeated character only against the complete printed block.
        single_error = one_digit_apart(value, target)
        if not single_error and (value or data.get(field) or data.get("source_text_method") != "pdf_text"):
            return data
        original.setdefault(field, data.get(field))
    if any(not isinstance(flag, dict) or flag.get("field") not in expected for flag in data.get("trn_review") or []):
        return data
    return reconcile_tax_fields({**data, **expected, "model_values": original, "trn_review": []}, our_trn)


def recheck_tax_evidence(original, trn, recovered=None):
    """Re-evaluate only source-backed tax corrections on previously assessed records."""
    from app.services.document_intelligence import assess
    result = dict(reconcile_note(recovered if recovered is not None else original, trn))
    changed = {k for k in ("vendor_trn", "buyer_trn", "vendor_gstin", "buyer_gstin", "vendor_name",
                            "buyer_name", "total_amount", "currency", "settles_invoice_number", "bank_account")
               if result.get(k) != original.get(k)}
    # A tax warning that just ended also needs its field assessed again.
    flagged = lambda data: {f.get("field") for f in data.get("trn_review") or [] if isinstance(f, dict)}
    changed |= (flagged(original) - flagged(result)) & {"vendor_trn", "buyer_trn"}
    prior = original.get("intelligence")
    if changed and prior and "profile" in prior and "fields" in prior and "issues" in prior:
        # Keep unrelated warnings, manually reviewed data, page locations and holds.
        fresh = assess(result, prior["profile"], [])
        fields = [f for f in prior["fields"] if f["field"] not in changed]
        fields.extend(f for f in fresh["fields"] if f["field"] in changed)
        issues = [i for i in prior["issues"] if i.partition(":")[0] not in changed]
        issues.extend(i for i in fresh["issues"] if i.partition(":")[0] in changed)
        result["intelligence"] = {**prior, "fields": fields, "issues": issues}
    return result


def resolve_side(text: str, our_trn) -> dict:
    """Return role ('issuer' or 'buyer'), the counterparty TRN and name, and the evidence used."""
    text=canonical_digits(text)
    ours = digits(our_trn)
    lines = (text or "").splitlines()
    blocks = _labelled_blocks(lines)
    head = _letterhead(lines)
    bill_to = [b for b in blocks if b["kind"] == "buyer"]
    party = [b for b in blocks if b["kind"] == "party" and b["trn"] != ours]

    if (len(ours) != 15 or len(set(TRN_RE.findall(text or ""))) > 2
            or len({b["trn"] for b in bill_to}) > 1):
        return {"role": None, "reason": "Ambiguous company or counterparty TRNs"}
    if bill_to and bill_to[0]["trn"] == ours:
        counter = party[0] if party else (head if head and head["trn"] != ours else None)
        if counter and counter["name"] and not looks_like_address(counter["name"]):
            return {"role": "buyer", "counterparty_trn": counter["trn"], "counterparty_name": counter["name"],
                    "evidence": "our TRN in the Bill to block", **_counterparty_mailing(counter)}
        return {"role": None, "reason": "we are the buyer but no counterparty block was found"}

    if head and head["trn"] == ours:
        counter = party[0] if party else (bill_to[0] if bill_to and bill_to[0]["trn"] != ours else None)
        if counter and counter["name"] and not looks_like_address(counter["name"]):
            return {"role": "issuer", "counterparty_trn": counter["trn"], "counterparty_name": counter["name"],
                    "evidence": "our TRN in the letterhead", **_counterparty_mailing(counter)}
        return {"role": None, "reason": "we are the issuer but no counterparty block was found"}

    return {"role": None, "reason": "our TRN is not on this document's letterhead or Bill to block"}


def reviewed_identity(doc, resolved):
    """Keep the source role and TRN binding even when a reviewer corrects spelling."""
    changes = getattr(doc, "corrections", None) or {}
    prefix = "vendor" if resolved.get("role") == "buyer" else "buyer"
    if not resolved.get("role"):
        return resolved
    trn = changes.get(prefix + "_trn", resolved["counterparty_trn"])
    name = str(changes.get(prefix + "_name", resolved["counterparty_name"]) or "").strip()
    if trn != resolved["counterparty_trn"] or not name or looks_like_address(name):
        return {"role": None, "reason": "Verify corrected party name and TRN against the invoice"}
    return {**resolved, "counterparty_name": name}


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
    if kind not in ('purchase_invoice', 'sales_invoice', 'tax_invoice', 'credit_note', 'purchase_order'):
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
    counter = resolved['counterparty_name']
    counter_trn = resolved['counterparty_trn']
    if kind == 'purchase_order':
        # A purchase order is issued by the buyer to its supplier. The company
        # may therefore appear either in the letterhead/issuer block or in a
        # buyer block in the source text. In both cases the other verified
        # party is the supplier and must occupy vendor_name.
        result['document_type'] = 'purchase_order'
        result['verified_declared_side'] = 'purchase_order'
        result.update(vendor_name=counter, vendor_trn=counter_trn,
                      buyer_trn=digits(our_trn))
        if own_name:
            result['buyer_name'] = own_name
        prefix = 'vendor'
        for field in ('address', 'city', 'country'):
            key = f'{prefix}_{field}'
            originals.setdefault(key, result.get(key))
            value = resolved.get(f'counterparty_{field}')
            if not value and digits(data.get(prefix+'_trn')) == counter_trn and str(data.get(prefix+'_name') or '').casefold() == counter.casefold():
                value = data.get(key)
            result[key] = value
        result['model_values'] = originals
        result['party_resolution'] = resolved
        return result
    if kind == 'credit_note':
        result['document_type'] = 'credit_note'
        result['verified_declared_side'] = 'supplier_credit_note' if buyer else 'our_credit_note'
    else:
        result['document_type'] = 'purchase_invoice' if buyer else 'sales_invoice'
        result['verified_declared_side'] = 'supplier_invoice' if buyer else 'our_sales_invoice'
    result['party_resolution'] = resolved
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
        value = resolved.get(f'counterparty_{field}')
        if not value and digits(data.get(prefix+'_trn')) == counter_trn and str(data.get(prefix+'_name') or '').casefold() == counter.casefold():
            value = data.get(key)
        result[key] = value
    return result
