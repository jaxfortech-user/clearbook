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

TRN_RE = re.compile(r"TRN[:\s#.\-]*(\d{15})(?!\d)", re.IGNORECASE)
BILL_TO_RE = re.compile(r"^\s*(?:bill\s+to|buyer\s*/\s*bill\s+to)\s*:?\s*(.*)$", re.IGNORECASE)
PARTY_LABEL_RE = re.compile(
    r"^\s*(party|issued\s+to|customer(?:\s*/\s*consignee)?|sold\s+to|supplier(?:\s*/\s*(?:invoice\s+)?issuer)?|vendor|seller|bill\s+from|received\s+from|paid\s+to)(?:\s*:\s*|\s{2,}|(?=\s*$))\s*(.*)$",
    re.IGNORECASE)
LABEL_WORDS = {"party", "bill to", "buyer / bill to", "issued to", "customer", "customer / consignee", "supplier", "supplier / issuer", "vendor", "seller", "sold to", "bill from",
               "supplier / invoice issuer", "received from", "paid to", "tax invoice", "supplier tax invoice", "credit note"}
MAX_TEXT = 20000


def digits(value) -> str:
    return re.sub(r"\D", "", str(value or ""))


def extract_text(path: str) -> str:
    """Text layer of a PDF in reading order; empty when there is none or the file can't be read."""
    if not str(path).lower().endswith(".pdf"):
        return ""
    try:
        import pymupdf  # PyMuPDF, already a backend dependency
        with pymupdf.open(path) as doc:
            return "\n".join(page.get_text("text") for page in doc)[:MAX_TEXT]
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
            blocks.append({"kind": kind, "trn": found.group(1), "name": name})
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
                    "evidence": "our TRN in the Bill to block"}
        return {"role": None, "reason": "we are the buyer but no counterparty block was found"}

    if head and head["trn"] == ours:
        counter = party[0] if party else (bill_to[0] if bill_to and bill_to[0]["trn"] != ours else None)
        if counter:
            return {"role": "issuer", "counterparty_trn": counter["trn"], "counterparty_name": counter["name"],
                    "evidence": "our TRN in the letterhead"}
        return {"role": None, "reason": "we are the issuer but no counterparty block was found"}

    return {"role": None, "reason": "our TRN is not on this document's letterhead or Bill to block"}
