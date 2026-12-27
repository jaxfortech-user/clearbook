"""Conservative recovery from independently extracted PDF text."""
import re
from datetime import date, datetime
from decimal import Decimal

MONEY = r"-?(?:\d{1,13}|\d{1,3}(?:,\d{3}){1,4})\.\d{2}"
ISO = r"\d{4}-\d{2}-\d{2}"


def _norm(value):
    return " ".join(str(value or "").casefold().split())


def _record(data, updates, reason):
    changes = {k: v for k, v in updates.items() if data.get(k) != v}
    if not changes or set(changes).intersection(data.get("corrected_fields") or []):
        return data
    originals = dict(data["model_values"]) if isinstance(data.get("model_values"), dict) else {}
    for field in changes:
        originals.setdefault(field, data.get(field))
    return {**data, **changes, "model_values": originals,
            "source_recovery": {**(data.get("source_recovery") or {}),
                                **dict.fromkeys(changes, reason)}}


def _identities(source, company):
    from app.services.party_resolution import digits, canonical_digits
    if len(digits(company)) != 15:
        return {}
    lines = [s.strip() for s in canonical_digits(source).splitlines() if s.strip()]
    matches = [(i, m[1]) for i, line in enumerate(lines)
               if (m := re.fullmatch(r"(?:TRN|رقم التسجيل الضريبي|الرقم الضريبي)\s*[:#-]?\s*(\d{15})", line, re.I))]
    if (len(matches) != 2 or len({v for _, v in matches}) != 2
            or digits(company) not in {v for _, v in matches}
            or len(re.findall(r"\bTRN\b|رقم التسجيل الضريبي|الرقم الضريبي", source, re.I)) != 2):
        return {}
    return {v: lines[max(0, i-4, matches[j-1][0]+1 if j else 0):i]
            for j, (i, v) in enumerate(matches)}


def recover_tax(data, company):
    from app.services.party_resolution import looks_like_address, LABEL_WORDS
    if data.get("source_text_method") != "pdf_text" or data.get("source_evidence_review"):
        return data
    fields = {"vendor_trn", "buyer_trn"}
    if any(not isinstance(flag, dict) or flag.get("field") not in fields for flag in data.get("trn_review") or []):
        return data
    blocks = _identities(data.get("source_text") or "", company)
    if not blocks:
        return data
    updates = {}
    for side in ("vendor", "buyer"):
        name = _norm(data.get(side + "_name"))
        field = side + "_trn"
        hits = [v for v, lines in blocks.items() for line in lines if name == _norm(line)]
        if len(hits) != 1 or len(name) < 3 or looks_like_address(name) or name in LABEL_WORDS:
            return data
        old = re.sub(r"[\s-]", "", str(data.get(field) or ""))
        if old != hits[0]:
            if field in (data.get("corrected_fields") or []):
                return data
            long, short = sorted([old, hits[0]], key=len, reverse=True)
            if old and not (old.isdecimal() and len(long) == len(short)+1 and
                            any(long[:i]+long[i+1:] == short for i in range(len(long)))):
                return data
        updates[field] = hits[0]
    if len(set(updates.values())) != 2:
        return data
    result = _record(data, updates, "Named PDF party blocks and company TRN")
    if result is data:
        return data
    result["trn_review"] = []
    return result


def recover_payment(data, company):
    from app.services.batch_review import _amount
    from app.services.party_resolution import digits
    if (data.get("document_type") not in {"petty_cash", "payment_voucher", "other", "cash_payment_voucher"}
            or data.get("source_text_method") != "pdf_text" or data.get("source_evidence_review")
            or data.get("_reviewed_allocations") or data.get("corrected_fields")):
        return data
    text = data.get("source_text") or ""
    if len(re.findall(r"(?im)^\s*petty cash payment (?:voucher|advice)\s*$", text)) != 1:
        return data
    accounts = re.findall(r"(?im)^\s*Account\s*:\s*([^\r\n]+)", text)
    refs = re.findall(r"(?im)^\s*Against (?:document|invoice)\s*[:#]?\s*([\w/-]+)\s*$", text)
    amounts = re.findall(r"(?i)\bAmount\s+([A-Z]{3})\s+Cash\s+("+MONEY+r")(?=\s|$)", text)
    amounts += re.findall(r"(?im)^[ \t]*Payment method[ \t]*:[ \t]*Cash[ \t]*\r?\n"
                          r"[ \t]*Amount[ \t]*:[ \t]*([A-Z]{3})[ \t]+("+MONEY+r")[ \t]*\r?$",text)
    if (len(re.findall(r"(?im)^\s*Amount\b",text))>1 or
            data.get("payment_method") and _norm(data["payment_method"]) not in {"cash","petty cash"}):
        return data
    blocks = _identities(text, company)
    if (len(accounts) != 1 or not re.fullmatch(r"petty cash(?: [\w -]+)?", accounts[0].strip(), re.I)
            or len(refs) != 1 or len(amounts) != 1 or not blocks or next(iter(blocks)) != digits(company)):
        return data
    currency, amount = amounts[0]
    value = Decimal(amount.replace(",", ""))
    other = list(blocks)[1]
    names = [data.get(k) for k in ("vendor_name","buyer_name")
             if _norm(data.get(k)) in {_norm(s) for s in blocks[other]}]
    if (len(names) != 1 or value <= 0 or len(_norm(names[0])) < 3
            or data.get("party_trn") and digits(data["party_trn"]) != other
            or data.get("party_name") and _norm(data["party_name"]) != _norm(names[0])
            or not any(_norm(data.get(k)) in {_norm(s) for s in blocks[digits(company)]}
                       for k in ("vendor_name", "buyer_name"))
            or _norm(data.get("payment_method")) not in {"","cash","petty cash"}
            or _norm(data.get("bank_account")) not in {"","cash",_norm(accounts[0])}
            or data.get("currency") and _norm(data["currency"]) != currency.lower()
            or data.get("total_amount") is not None and _amount(data["total_amount"]) != value):
        return data
    if any(data.get(k) and _norm(data[k]) != _norm(refs[0])
           for k in ("settles_invoice_number", "related_invoice_number", "reference_invoice_number")):
        return {**data, "settlement_reference_review": "Check the printed petty cash invoice reference."}
    parts = data.get("settlement_allocations") or []
    if parts and (not isinstance(parts, list) or len(parts) != 1 or not isinstance(parts[0], dict)
                  or _norm(parts[0].get("reference")) != _norm(refs[0])
                  or _amount(parts[0].get("amount")) != value):
        return {**data, "settlement_reference_review": "Check the printed petty cash allocation."}
    updates = dict(document_type="payment_voucher", payment_method="cash", bank_account=accounts[0].strip(),
                   settles_invoice_number=refs[0], total_amount=float(value), currency=currency.upper())
    if _norm(data.get("buyer_name")) == _norm(names[0]):
        for suffix in ("name","trn","address","gstin"):
            for a,b in (("vendor","buyer"),("buyer","vendor")):
                updates[a+"_"+suffix] = data.get(b+"_"+suffix)
    elif _norm(data.get("vendor_name")) != _norm(names[0]):
        return data
    result = recover_tax(_record(data, updates, "Printed petty cash payment, payee, invoice and cash account"), company)
    if digits(result.get("vendor_trn")) != other or digits(result.get("buyer_trn")) != digits(company):
        return data
    return {**result, "petty_cash_verified": True}


def _movement_date(raw, start, end):
    if re.fullmatch(ISO, raw):
        return date.fromisoformat(raw)
    if "/" in raw:
        candidates = set()
        for fmt in ("%d/%m/%Y", "%m/%d/%Y"):
            try:
                value = datetime.strptime(raw, fmt).date()
                if start <= value <= end:
                    candidates.add(value)
            except ValueError:
                pass
        if len(candidates) != 1:
            raise ValueError
        return candidates.pop()
    if end.year - start.year > 1:
        raise ValueError
    choices = []
    for year in range(start.year, end.year+1):
        for fmt in ("%b %d", "%d %b"):
            try:
                day = datetime.strptime(f"{raw} {year}", fmt+" %Y").date()
            except ValueError:
                continue
            if start <= day <= end:
                choices.append(day)
    if len(choices) != 1:
        raise ValueError
    return choices[0]


def statement_from_text(text):
    """Consume the entire transaction table or defer to the existing extractor."""
    metadata = {}
    for label, field in (("Account holder", "account_holder"), ("Bank ledger", "bank_account"),
                         ("Bank name", "bank_name"), ("Account number", "account_number")):
        matches = re.findall(r"(?im)^\s*"+label+r"\s*:[ \t]*([^\r\n]+)", text)
        if len(matches) > 1:
            return None
        if matches:
            metadata[field] = matches[0].strip()
    text = " ".join(text.split())
    text = re.sub(r"\b(?:Transaction |Posting )?Date (?:Ref(?:erence)?\.?|Transaction ID) ", "Date Reference ", text, flags=re.I)
    text = re.sub(r"\bDate Reference Withdrawals? Deposits? (?:Running )?Balance\b", "Date Reference Debit Credit Balance", text, flags=re.I)
    headers = list(re.finditer(r"\bDate Reference (?:(Credit(?: in)?|Debit(?: out)?) (Credit(?: in)?|Debit(?: out)?)|(?:Signed )?Amount) (?:Running )?Balance\b", text, re.I))
    periods = re.findall(r"\b(?:Statement )?period\s*:?\s*("+ISO+r")\s+to\s+("+ISO+r")", text, re.I)
    opening, closing = [list(re.finditer(r"\b"+kind+r" balance\s*:?\s*([A-Z]{3})\s+("+MONEY+r")(?![\d,])", text, re.I))
                        for kind in ("opening","closing")]
    if not (len(headers) == len(periods) == len(opening) == len(closing) == 1):
        return None
    header, first, last = headers[0], opening[0], closing[0]
    if first[1].upper() != last[1].upper() or (header[1] and header[1][0].lower() == header[2][0].lower()):
        return None
    def number(s):
        return Decimal(s.replace(",", ""))
    balance = number(first[2])
    table = text[header.end():last.start()].strip()
    row = re.compile(r"("+ISO+r"|\d{1,2}/\d{1,2}/\d{4}|[A-Za-z]{3} \d{1,2}|\d{1,2} [A-Za-z]{3}) ([\w./-]{1,100})"
                     + (r" ("+MONEY+r")")*(3 if header[1] else 2) + r"(?: |$)")
    transactions = []
    pos = 0
    try:
        start, end = map(date.fromisoformat, periods[0])
        while pos < len(table):
            match = row.match(table, pos)
            if not match:
                return None
            pos = match.end()
            day = _movement_date(match[1], start, end)
            value = number(match[3])
            credit, debit = (value, number(match[4])) if header[1] else (max(value,0),max(-value,0))
            if header[1] and header[1].lower().startswith("debit"):
                debit, credit = credit, debit
            if min(credit, debit) < 0 or bool(credit) == bool(debit) or not start <= day <= end:
                return None
            balance += credit - debit
            if balance != number(match[5 if header[1] else 4]):
                return None
            transactions.append(dict(date=day.isoformat(), reference=match[2], description=match[2],
                                     source_row=match[0].strip(),
                                     debit=str(debit), credit=str(credit), balance=str(balance)))
    except (ValueError, OverflowError):
        return None
    if not transactions or balance != number(last[2]):
        return None
    return dict(**metadata, period_start=start.isoformat(), period_end=end.isoformat(), currency=first[1].upper(),
                opening_balance=str(number(first[2])), closing_balance=str(balance), transactions=transactions)


def recover_statement(data):
    from app.services.batch_review import _amount
    if (data.get("document_type") != "bank_statement" or data.get("source_text_method") != "pdf_text"
            or data.get("corrected_fields") or data.get("source_evidence_review")
            or data.get("extraction_coverage") and not data["extraction_coverage"].get("complete")):
        return data
    text = data.get("source_text") or ""
    parsed = statement_from_text(text)
    if not parsed:
        if (re.search(r"\bDate\s+Reference\s+(?:Credit|Debit)\b", text, re.I)
                and re.search(r"\bopening\s+balance\b", text, re.I)
                and re.search(r"\bclosing\s+balance\b", text, re.I)):
            return {**data, "statement_review": "Check the statement table, period and running balances against the PDF."}
        return data
    for field in parsed:
        if field == "transactions" or data.get(field) in (None,""):
            continue
        if field.endswith("balance"):
            agrees = _amount(data[field]) == Decimal(parsed[field])
        else:
            agrees = _norm(data[field]) == _norm(parsed[field])
        if not agrees:
            return {**data, "statement_review": "Check the printed statement " + field.replace("_"," ") + "."}
    if data.get("transactions"):
        rows = data["transactions"]
        if not isinstance(rows,list) or len(rows) != len(parsed["transactions"]) or any(
            not isinstance(a,dict) or a.get("date") != b["date"]
            or a.get("reference") and _norm(a["reference"]) != _norm(b["reference"])
            or any(_amount(a.get(k) or 0) != Decimal(b[k]) for k in ("debit","credit"))
            or a.get("balance") is not None and _amount(a["balance"]) != Decimal(b["balance"])
            for a,b in zip(rows,parsed["transactions"])):
            return {**data, "statement_review": "Extracted movements differ from the balanced PDF table."}
        parsed["transactions"] = [{**a, **b, "description": a.get("description") or b["description"]}
                                  for a,b in zip(rows,parsed["transactions"])]
    return _record(data, parsed, "PDF statement table checked against every running balance and closing total")


def recover_order(data):
    """Fill absent amounts only when all printed rows and the net order value agree."""
    from app.services.document_intelligence import number, order_calculations
    lines = data.get("line_items")
    if not isinstance(lines, list) or not lines or len(lines) > 500:
        return data
    candidate = []
    for row in lines:
        if not isinstance(row, dict):
            return data
        if row.get("amount") is None:
            qty, price = number(row.get("quantity")), number(row.get("unit_price"))
            if not qty or not price:
                return data
            row = {**row, "amount": format(qty * price, "f")}
        candidate.append(row)
    profile = (data.get("intelligence") or {}).get("profile") or {}
    if candidate != lines and order_calculations({**data, "line_items": candidate}, profile):
        return _record(data, {"line_items": candidate}, "Calculated quantities × rates checked against printed order value")
    return data


def recover_single_rate(data):
    """Require a complete single-row printed table with matching header and net amount."""
    from app.services.source_decisions import amount, usable
    rows=data.get("line_items")
    if (not usable(data) or not isinstance(rows,list) or len(rows)!=1 or not isinstance(rows[0],dict)
            or data.get("document_type") not in {"purchase_invoice","sales_invoice","credit_note",
                                                 "supplier_credit_note","our_credit_note"}):
        return data
    row=rows[0]
    if row.get("unit_price") is not None or row.get("discount_amount") or row.get("rate") is not None:
        return data
    text=" ".join(data["source_text"].split())
    desc=" ".join(str(row.get("description") or "").split())
    if not desc or len(desc)>250 or len(re.findall(r"(?i)\bRate [A-Z]{3}\b",text))!=1:
        return data
    table=re.search(r"\bQty Rate ([A-Z]{3}) VAT % Net \1 "+re.escape(desc)+
                    r"(?: / [\w.-]+(?: / batch [\w/-]+)?)? (\d{1,12}(?:\.\d{1,6})?) ("+MONEY+
                    r") (\d{1,3}(?:\.\d+)?) ("+MONEY+r") Subtotal \1 ("+MONEY+r")(?= |$)",text,re.I)
    if not table or table[1].upper()!=str(data.get("currency") or "").upper():
        return data
    qty,rate,tax,net,subtotal=map(amount,table.groups()[1:])
    if (not 0<qty or not 0<rate or qty!=amount(row.get("quantity")) or net!=amount(row.get("amount"))
            or net!=subtotal or qty*rate!=net or tax>100
            or row.get("vat_rate") is not None and amount(row["vat_rate"])!=tax
            or data.get("subtotal") is not None and amount(data["subtotal"])!=net):
        return data
    return _record(data,{"line_items":[{**row,"unit_price":str(rate)}]},
                   "Single printed quantity, rate, line amount and subtotal agree")


def recover_source(data, company):
    """Reconcile independent evidence without trusting model-supplied review decisions."""
    coverage = data.get("extraction_coverage")
    if (data.get("source_text_method") != "pdf_text" or not isinstance(data.get("source_text"), str)
            or data.get("source_evidence_review")
            or data.get("multiple_invoices") or data.get("is_handwritten") or data.get("mixed_writing")
            or data.get("corrected_fields") or data.get("_reviewed_tax") or data.get("_reviewed_allocations")
            or coverage and (not isinstance(coverage, dict) or not coverage.get("complete")
                             or coverage.get("processed_pages") != coverage.get("total_pages"))):
        return data
    from app.services.document_intelligence import repair_wrapped_fields
    if data.get("document_type") == "purchase_order":
        data = recover_order(data)
    from app.services.resolution import recover_names, printed_details
    result = recover_tax(recover_names(repair_wrapped_fields(recover_single_rate(data)),company), company)
    if result.get("document_type") in {"credit_note","supplier_credit_note","our_credit_note"}:
        result = printed_details(result,result["document_type"])
    if result.get("petty_cash_verified"):
        result = {k: v for k, v in result.items() if k != "petty_cash_verified"}
    result = recover_payment(result, company)
    if result.get("document_type") in ("contra_voucher", "bank_charges_voucher"):
        from app.services.source_decisions import account_table
        parsed = account_table(result)
        if parsed != result:
            result = _record(result, parsed, "Printed account and amount table")
    if (result.get("document_type") in {"petty_cash", "payment_voucher", "cash_payment_voucher"}
            and re.search(r"(?im)^\s*petty cash payment (?:voucher|advice)\s*$", data.get("source_text") or "")
            and not result.get("petty_cash_verified")):
        return {**result, "settlement_reference_review": "Verify the petty cash account, payee, amount and invoice."}
    return recover_statement(result)
