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
    r"^\s*(party|issued\s+to|customer(?:\s*/\s*consignee)?|sold\s+to|supplier(?:\s*/\s*issuer)?|vendor|seller|bill\s+from|received\s+from|paid\s+to)(?:\s*:\s*|\s{2,}|(?=\s*$))\s*(.*)$",
    re.IGNORECASE)
LABEL_WORDS = {"party", "bill to", "buyer / bill to", "issued to", "customer", "customer / consignee", "supplier", "supplier / issuer", "vendor", "seller", "sold to", "bill from",
               "received from", "paid to", "tax invoice", "supplier tax invoice", "credit note"}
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
    """Each labelled party block: the label, the TRN printed within the next few lines, and the name."""
    blocks = []
    for i, line in enumerate(lines):
        m = BILL_TO_RE.match(line)
        kind = "buyer" if m else None
        if not m:
            m = PARTY_LABEL_RE.match(line)
            kind = "party" if m else None
        if not m:
            continue
        inline = (m.group(m.lastindex) if m.lastindex else "").strip()
        # Address blocks put name, street and emirate between the party label
        # and TRN. Search the complete block instead of only the next 3 lines.
        window = [inline] + lines[i + 1:i + 9]
        for j, cand in enumerate(window):
            t = TRN_RE.search(cand)
            if t:
                name = _name_from_line(cand) if j == 0 else ""
                if not name:
                    # The first non-empty line after a block label is the
                    # party name. Reversing here picked the emirate/address
                    # line for PDFs that place several address lines before
                    # the TRN.
                    for prev in window[:j]:
                        if prev.strip() and not _is_label(prev) and not TRN_RE.search(prev):
                            name = _name_from_line(prev)
                            break
                blocks.append({"kind": kind, "trn": t.group(1), "name": name})
                break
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
