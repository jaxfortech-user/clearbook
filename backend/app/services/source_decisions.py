"""Read printed accounting tables without selecting a company or writing to Tally."""
import re
from decimal import Decimal, InvalidOperation

from app.services.source_recovery import MONEY

TABLE_MONEY = re.compile(rf"(?:{MONEY}|-?\d{{1,13}})")


def usable(data):
    coverage = data.get("extraction_coverage")
    return (data.get("source_text_method") == "pdf_text" and isinstance(data.get("source_text"), str)
            and bool(data["source_text"].strip())
            and not any(data.get(k) for k in ("source_evidence_review", "multiple_invoices",
                        "mixed_writing", "is_handwritten", "corrected_fields"))
            and (not coverage or (isinstance(coverage, dict) and coverage.get("complete")
                 and coverage.get("processed_pages") == coverage.get("total_pages"))))


def amount(value):
    try:
        result = Decimal(str(value).replace(",", ""))
        return result if result.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def named_cash(name):
    return bool(re.fullmatch(r"(?:petty cash|cash on hand|cash in hand|cash box)(?: [\w -]+)?|cash [-–] [\w -]+",
                             str(name or "").strip(), re.I))


def account_table(data):
    """A single complete row, exact currency, amount and direction. Never infer a default bank."""
    kind = data.get("document_type")
    if kind not in ("contra_voucher", "bank_charges_voucher"):
        return data
    if data.get("account_review") and data.get("corrected_fields"):
        return data
    data = dict(data)
    for field in ("account_evidence", "transfer_direction", "account_review"):
        data.pop(field, None)
    if kind == "contra_voucher" and data.get("cash_account"):
        data["account_review"] = "Verify the named cash account and transfer direction."
    if not usable(data):
        return data
    lines = [" ".join(s.split()) for s in data["source_text"].splitlines() if s.strip()]
    contra = kind == "contra_voucher"
    header = ["from", "to"] if contra else ["account"]
    n = len(header)
    starts = [i+n for i in range(len(lines)-n)
              if [s.lower() for s in lines[i:i+n]] == header
              and re.fullmatch(("Amount" if contra else "Charge") + r" [A-Z]{3}", lines[i+n], re.I)]
    if not starts:
        if not contra:
            return data
        # Some PDF generators put every label and value on the same line.
        pairs = {}
        for text in lines:
            labelled = re.fullmatch(r"(From|To|Amount)\s*:\s*(.+)",text,re.I)
            if labelled:
                pairs.setdefault(labelled[1].casefold(),[]).append(labelled[2])
        if set(pairs)!={"from","to","amount"} or any(len(v)!=1 for v in pairs.values()):
            return data
        money=re.fullmatch(r"([A-Z]{3})\s+("+TABLE_MONEY.pattern+r")",pairs["amount"][0])
        if not money or any(TABLE_MONEY.fullmatch(x) for x in lines):
            return data
        lines=["From","To","Amount "+money[1],pairs["from"][0],pairs["to"][0],money[2]]
        starts=[2]
    hold = {**data, "account_review": "Check the printed account, transfer direction, currency and amount."}
    i = starts[0]
    if len(starts) != 1 or i+n+1 >= len(lines):
        return hold
    currency = lines[i].split()[-1].upper()
    accounts = lines[i+1:i+n+1]
    value = lines[i+n+1]
    if (not TABLE_MONEY.fullmatch(value) or amount(value) <= 0
            or any(TABLE_MONEY.fullmatch(v) for v in lines[i+n+2:])
            or any(data.get(k) not in (None, "") and amount(data[k]) != amount(value)
                   for k in ("total_amount", "amount"))
            or str(data.get("currency") or currency).upper() != currency):
        return hold
    changes = {}
    bank = accounts[0]
    if contra:
        cash = [s for s in accounts if s.casefold() == "cash" or named_cash(s)]
        if len(cash) != 1:
            return hold
        deposit = accounts[0] == cash[0]
        bank = accounts[1] if deposit else accounts[0]
        if (re.search(r"\b(?:withdrawal|withdrawn)\b" if deposit else r"\bdeposit(?:ed)?\b",
                      data["source_text"], re.I)
                or str(data.get("cash_account") or cash[0]).casefold() != cash[0].casefold()):
            return hold
        changes.update(cash_account=cash[0], transfer_direction="deposit" if deposit else "withdrawal")
    if (not re.search(r"\bbank\b", bank, re.I) or bank.casefold() in {"bank", "bank account"}
            or len(bank) > 255 or str(data.get("bank_account") or bank).strip().casefold() != bank.casefold()):
        return hold
    data.pop("account_review", None)
    return {**data, **changes, "bank_account": bank, "currency": currency,
            "total_amount": data.get("total_amount") or str(amount(value)),
            "account_evidence": " | ".join(lines[i-n:i+n+2])}


def journal_proof(data):
    """Require the full balanced journal in printed order before scoring a journal ledger."""
    if not usable(data) or data.get("document_type") != "journal_voucher":
        return {}
    lines = [s.strip() for s in data["source_text"].splitlines() if s.strip()]
    starts = [i+3 for i, s in enumerate(lines[:-2]) if s.casefold() == "ledger"
              and re.fullmatch(r"Debit( [A-Z]{3})?", lines[i+1], re.I)
              and lines[i+2].casefold() == "credit" + lines[i+1][5:].casefold()]
    if len(starts) != 1:
        return {}
    pos = starts[0]
    if data.get("currency") and len(lines[pos-1].split()) > 1 and (
            lines[pos-1].split()[-1].upper() != str(data["currency"]).upper()):
        return {}
    totals = [Decimal(0), Decimal(0)]
    proof = {}
    for row in data.get("journal_entries") or []:
        if not isinstance(row, dict) or pos+2 >= len(lines):
            return {}
        name, debit, credit = lines[pos:pos+3]
        pos += 3
        if name.casefold() != str(row.get("ledger_name") or "").strip().casefold():
            return {}
        if any(x not in ("-", "–", "—") and not TABLE_MONEY.fullmatch(x) for x in (debit, credit)):
            return {}
        pair = [Decimal(0) if x in ("-", "–", "—") else amount(x) for x in (debit, credit)]
        if any(x is None or x < 0 for x in pair) or bool(pair[0]) == bool(pair[1]):
            return {}
        for j, field in enumerate(("debit", "credit")):
            if amount(row.get(field) or 0) != pair[j]:
                return {}
            totals[j] += pair[j]
        proof[name.casefold()] = " | ".join([name, debit, credit])
    if (totals[0] != totals[1] or not totals[0] or any(TABLE_MONEY.fullmatch(s) for s in lines[pos:])
            or data.get("total_amount") and amount(data["total_amount"]) != totals[0]):
        return {}
    return proof


def category_hint(name):
    families = (
        (r"\b(?:(?:engine|motor|gear|hydraulic|transmission) oils?|lubricants?|greases?|coolants?|(?:brake|transmission) fluids?)\b", "Lubricants"),
        (r"\b(?:(?:oil|air|fuel|cabin) filters?|brake (?:pads?|discs?|shoes?|rotors?)|(?:drive|timing|fan|serpentine) belts?|"
         r"spark plugs?|wiper blades?|clutch (?:kits?|plates?)|shock absorbers?|radiators?|alternators?|spare parts?)\b", "Spare Parts"),
        (r"\b(?:tyres?|tires?)\b", "Tyres"),
        (r"\b(?:cartons?|bubble (?:wrap|envelopes?)|mailers?|stretch film|(?:packing|sealing) tape|packaging)\b", "Packaging"),
        (r"\b(?:cables?|wires?|switchgear|circuit breakers?|electrical)\b", "Electrical Supplies"),
        (r"\b(?:tools?|wrenches|spanners?|screwdrivers?|hammers?)\b", "Tools & Equipment"),
        (r"\b(?:pipes?|elbows?|plumbing|valves?)\b", "Plumbing Supplies"),
        (r"\b(?:stationery|notebooks?|printer paper|pens?)\b", "Stationery"),
        (r"\b(?:screws?|bolts?|nuts|fasteners?)\b", "Fasteners"),
        (r"\b(?:safety helmets?|safety goggles|protective gloves|ppe)\b", "Safety Equipment"),
    )
    choices = [label for pattern, label in families if re.search(pattern, name, re.I)]
    return choices[0] if len(choices) == 1 else None


def equivalent_account(name):
    raw = " ".join(str(name or "").casefold().split())
    label = re.sub(r"[^\w%]+", " ", raw).strip()
    return {
        "delivery expense": "freight delivery expenses",
        "freight delivery expenses": "freight delivery expenses",
        "freight and delivery expenses": "freight delivery expenses",
        "warehouse rent expense": "rent expense", "warehouse rent": "rent expense",
        "rental expense": "rent expense", "rent expenses": "rent expense",
        "advertising expenses": "advertising expense",
        "sales account": "sales", "purchase account": "purchases", "goods purchases": "purchases",
        "sales returns": "sales return", "purchase returns": "purchase return",
        "courier charges": "courier expense", "courier expenses": "courier expense",
        "bank fees": "bank charges", "owners capital": "owner capital",
    }.get(label, raw)


def expense_signature(name):
    """Review-only comparison. Preserve location, department, tax and other qualifiers."""
    import unicodedata
    normalized = unicodedata.normalize("NFKC", equivalent_account(name))
    synonyms = {"rental":"rent","rentals":"rent","leasing":"lease","repairs":"repair",
                "servicing":"maintenance","shipping":"freight","transportation":"transport",
                "telecommunications":"telecom","electric":"electricity","premiums":"premium"}
    generic = {"expense","expenses","charge","charges","cost","costs","account","fees","fee","and","of","for"}
    return tuple(sorted(synonyms.get(w,w) for w in re.findall(r"\w+",normalized) if w not in generic))
