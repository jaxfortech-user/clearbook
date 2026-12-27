"""Evidence-backed cross-document review for a company's uploaded document batch.

This service is intentionally read-only. It never creates accounting links or
changes a voucher; it returns explainable candidates for the review UI.
"""
from __future__ import annotations

import re
from collections import defaultdict
import unicodedata
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


def _text(value):
    return " ".join(str(value or "").casefold().split())


def _key(value):
    value = unicodedata.normalize("NFKC", _text(value))
    return re.sub(r"[^\w]+", "", value, flags=re.UNICODE)


def _amount(value):
    try:
        result = Decimal(str(value).replace(",", "").strip())
        return result if result.is_finite() else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def _doc_data(doc):
    data = getattr(doc, "extracted_data", None)
    return data if isinstance(data, dict) else {}


def _type(doc):
    data = _doc_data(doc)
    side = getattr(doc, "declared_side", None) or data.get("verified_declared_side")
    return {"our_sales_invoice": "sales_invoice", "supplier_invoice": "purchase_invoice",
            "our_receipt_voucher": "receipt", "our_payment_voucher": "payment_voucher",
            "our_credit_note": "our_credit_note", "supplier_credit_note": "supplier_credit_note"}.get(
                side, _text(data.get("document_type") or getattr(doc, "document_type", "")).replace(" ", "_").replace("-", "_"))


def field_evidence(doc, data, fields):
    """Return source-backed field evidence without inventing a page or quote."""
    checks = ((data.get("intelligence") or {}).get("fields") or [])
    result = []
    indexed = {r["field"]:r for r in checks if isinstance(r,dict) and isinstance(r.get("field"),str)}
    for wanted in fields:
        check = indexed.get(wanted)
        evidence = check.get("evidence") if check else None
        value = data
        for part in wanted.split("."):
            if isinstance(value, list) and part.isdigit() and int(part) < len(value):
                value = value[int(part)]
            else:
                value = value.get(part) if isinstance(value, dict) else None
        if value is None:
            value = (check or {}).get("value")
        if value is None or isinstance(value, (dict, list)):
            continue
        quote = evidence.get("text") if isinstance(evidence, dict) else None
        if (not quote and wanted.startswith("transactions.") and
                (data.get("source_recovery") or {}).get("transactions")):
            quote = _value_at(data, wanted.rsplit(".", 1)[0] + ".source_row")
        scores = data.get("confidence_scores") if isinstance(data.get("confidence_scores"), dict) else {}
        strength = check.get("strength") if check else scores.get(wanted)
        if not check and isinstance(strength,(float,int)) and 0 <= strength <= 1:
            strength = round(strength * 100)
        result.append({
            "document_id": getattr(doc, "id", None),
            "file": doc.file_name,
            "field": wanted,
            "value": value,
            "confidence": strength,
            "page": evidence.get("page") if isinstance(evidence, dict) else None,
            "text": quote,
        })
    return result


def _line_identity(line):
    if not isinstance(line, dict):
        return ""
    for field in ("item_code", "product_code", "sku"):
        result = _key(line.get(field))
        if result:
            return "code:" + result
    label = str(line.get("description") or line.get("name") or "")
    match = re.match(r"^\s*([A-Z]{1,8}[-_][A-Z0-9]{1,16})\s+(.*)$", label, re.I)
    if match:
        return "code:" + _key(match.group(1)) + "|" + _key(match.group(2))
    return "name:" + _key(label)


def _reconcile_document(doc):
    data = _doc_data(doc)
    findings = []
    total = _amount(data.get("total_amount"))
    subtotal = _amount(data.get("subtotal"))
    tax = _amount(data.get("vat_amount") or data.get("gst_amount")) or Decimal(0)
    discount = _amount(data.get("discount_amount")) or Decimal(0)
    if total is not None and subtotal is not None:
        charges = sum((_amount(r.get("amount")) or Decimal(0) for r in data.get("additional_charges") or [] if isinstance(r, dict)), Decimal(0))
        expected = subtotal + tax + charges - discount
        delta = total - expected
        if abs(delta) > Decimal("0.01"):
            findings.append({"code": "header_total_mismatch", "status": "conflict",
                "message": f"Header total differs from subtotal + tax + charges - discount by {delta:.2f}.",
                "evidence": field_evidence(doc, data, ("subtotal", "vat_amount", "total_amount", "discount_amount"))})
    lines = [row for row in (data.get("line_items") or []) if isinstance(row, dict)]
    line_amounts = [_amount(row.get("amount")) for row in lines]
    if total is not None and lines and all(value is not None for value in line_amounts):
        line_total = sum(line_amounts, Decimal(0))
        # Source line amounts are normally net amounts; accept header subtotal or
        # total, and report only when neither is consistent.
        if abs(line_total + tax - discount - total) > Decimal("0.01") and abs(line_total-total) > Decimal("0.01") and (subtotal is None or abs(line_total-subtotal) > Decimal("0.01")):
            findings.append({"code": "line_total_mismatch", "status": "conflict",
                "message": f"Line amounts total {line_total:.2f}; this differs from both the header total and subtotal.",
                "evidence": field_evidence(doc, data, _fields(data))})
    for index, row in enumerate(lines):
        quantity, price, amount = (_amount(row.get(k)) for k in ("quantity", "unit_price", "amount"))
        if None not in (quantity, price, amount) and data.get("price_includes_vat") and _amount(row.get("vat_rate")) is not None:
            if abs(quantity*price - amount*(1+_amount(row["vat_rate"])/100)) <= CENT:
                continue
        if None not in (quantity, price, amount) and abs(quantity * price - (_amount(row.get("discount_amount")) or 0) - amount) > Decimal("0.01"):
            findings.append({"code": "line_extension_mismatch", "status": "conflict",
                "message": f"Line {index + 1}: quantity times unit price less discount differs from the extracted line amount.",
                "evidence": field_evidence(doc, data, (f"line_items.{index}.quantity", f"line_items.{index}.unit_price", f"line_items.{index}.amount"))})
    taxes = [_amount(row.get("vat_amount")) for row in lines]
    tax_fields = [f"line_items.{i}.vat_amount" for i in range(len(lines))]
    if lines and all(v is None for v in taxes) and not discount and not data.get("price_includes_vat"):
        rates = [_amount(r.get("vat_rate")) for r in lines]
        if all(v is not None for v in line_amounts + rates):
            taxes = [(a * r / 100).quantize(CENT, rounding=ROUND_HALF_UP) for a,r in zip(line_amounts,rates)]
            tax_fields = [f"line_items.{i}.{k}" for i in range(len(lines)) for k in ("amount","vat_rate")]
    if lines and all(v is not None for v in taxes) and _amount(data.get("vat_amount")) is not None and not data.get("additional_charges"):
        delta = sum(taxes) - tax
        findings.append({"code": "line_vat", "status": "conflict" if abs(delta) > CENT else "matched",
                         "message": f"Line VAT {sum(taxes):.2f}, header VAT {tax:.2f}, difference {delta:.2f}.",
                         "evidence": field_evidence(doc, data, ["vat_amount"] + tax_fields)})
    return findings



CENT = Decimal("0.01")
INVOICES = {"purchase_invoice", "sales_invoice", "tax_invoice", "invoice"}
CREDITS = {"credit_note", "our_credit_note", "supplier_credit_note"}
PAYMENTS = {"receipt", "receipt_voucher", "payment_voucher", "cash_payment_voucher", "payment"}
RETURNS = {"supplier_return_note", "customer_return_note"}
LOGISTICS = {"purchase_order", "grn", "receipt_note", "goods_received_note", "delivery_note"}
SALES = {"sales_invoice", "our_credit_note", "customer_return_note", "delivery_note", "receipt", "receipt_voucher"}
PURCHASES = {"purchase_invoice", "supplier_credit_note", "supplier_return_note", "purchase_order",
             "receipt_note", "goods_received_note", "grn", "payment_voucher", "cash_payment_voucher", "payment"}
REFS = ("settles_invoice_number", "reference_invoice_number", "related_invoice_number",
        "original_invoice_number", "original_document_number", "bill_ref")
NUMBERS = ("document_number", "invoice_number")
FIELDS = (*NUMBERS, *REFS, "purchase_order_number", "receipt_note_number", "delivery_note_number",
          "payment_reference", "reference", "vendor_name", "buyer_name", "party_name", "vendor_trn",
          "buyer_trn", "total_amount", "amount", "currency", "bank_account")


def _total(d):
    value = _amount(d.get("total_amount") if d.get("total_amount") is not None else d.get("amount"))
    if value is None and d.get("journal_entries"):
        entries = [e for e in d["journal_entries"] if isinstance(e,dict)]
        debit,credit = [sum(_amount(e.get(k)) or 0 for e in entries) for k in ("debit","credit")]
        if debit == credit and debit > 0:
            return debit
    return value


def _party_prefix(doc):
    # Select the counterparty from the document's direction. A customer return
    # is issued by the customer, while a supplier return is issued by us.
    t = _type(doc)
    return {
        "sales_invoice": "buyer", "tax_invoice": "buyer", "invoice": "buyer",
        # In our receipt vouchers the extractor labels the external customer
        # as vendor_name because the voucher is laid out as issuer/recipient.
        "receipt": "vendor", "receipt_voucher": "vendor",
        "our_credit_note": "buyer", "credit_note": "buyer", "customer_return_note": "vendor",
        "purchase_invoice": "vendor", "payment": "vendor", "payment_voucher": "vendor",
        "cash_payment_voucher": "vendor", "supplier_credit_note": "vendor",
        "supplier_return_note": "buyer", "purchase_order": "vendor",
        "grn": "vendor", "goods_received_note": "vendor", "receipt_note": "vendor",
        "delivery_note": "buyer",
    }.get(t, "vendor")


def _party(doc):
    d = _doc_data(doc)
    if d.get("party_name"):
        return _key(d["party_name"]), _key(d.get("party_trn"))
    prefix = _party_prefix(doc)
    return _key(d.get(prefix + "_name")), _key(d.get(prefix + "_trn"))


def _party_trn_reliable(doc):
    d = _doc_data(doc)
    field = d.get("resolved_party_field") or ("party_trn" if d.get("party_name") else _party_prefix(doc) + "_trn")
    trn = _key(d.get(field))
    if len(trn) != 15:
        return False
    if any(isinstance(flag, dict) and flag.get("field") == field for flag in d.get("trn_review") or []):
        return False
    intelligence = d.get("intelligence") if isinstance(d.get("intelligence"), dict) else {}
    checks = intelligence.get("fields") if isinstance(intelligence.get("fields"), list) else []
    check = next((row for row in checks if isinstance(row, dict) and row.get("field") == field), None)
    strength = check.get("strength") if check else (d.get("confidence_scores") or {}).get(field)
    if strength is None:
        return True
    if not isinstance(strength, (int, float)):
        return False
    if strength <= 1:
        strength *= 100
    return strength >= 80


def _party_values(doc):
    d = _doc_data(doc)
    names = {_key(d.get(k)) for k in ("party_name", "vendor_name", "buyer_name")} - {""}
    trns = {_key(d.get(k)) for k in ("party_trn", "vendor_trn", "buyer_trn")} - {""}
    return names, trns


def _relationship_evidence(doc, target, locator=""):
    """Keep relationship evidence focused on the fields that establish the link."""
    def selected_fields(item):
        d = _doc_data(item)
        fields = [f for f in (*NUMBERS, *REFS, "purchase_order_number", "delivery_note_number",
                              "receipt_note_number", "party_name", "vendor_name", "buyer_name",
                              "vendor_trn", "buyer_trn", "party_trn", "total_amount", "amount", "currency",
                              "document_date","invoice_date","bank_account","cash_account","transfer_direction")
                  if d.get(f) not in (None, "")]
        fields.extend(f"{locator}.{key}" for key in ("reference", "amount", "date", "description", "debit", "credit", "balance")
                      if locator and _value_at(d, f"{locator}.{key}") not in (None, ""))
        for i, line in enumerate(d.get("line_items") or []):
            if isinstance(line, dict):
                fields.extend(f"line_items.{i}.{key}" for key in ("description", "item_code", "sku", "quantity", "unit")
                              if line.get(key) not in (None, ""))
        return fields[:26]
    return (field_evidence(doc, _doc_data(doc), selected_fields(doc)) +
            field_evidence(target, _doc_data(target), selected_fields(target)))


def _value_at(data, path):
    value = data
    for part in path.split("."):
        if isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            value = value.get(part) if isinstance(value, dict) else None
    return value


def _lines(d):
    return {identity.split("|")[0]: row for row in d.get("line_items") or []
            if (identity := _line_identity(row)) not in ("", "name:")}


def _fields(d):
    return [*FIELDS, *(f"{note}s.{i}.{note}_no" for note in ("delivery_note","receipt_note")
                       for i in range(len(d.get(note+"s") or []))),
            *(f"line_items.{i}.{k}" for i, _ in enumerate(d.get("line_items") or [])
                       for k in ("description", "item_code", "sku", "quantity", "unit", "amount"))]


def _summary(doc):
    return {"id": doc.id, "file": doc.file_name, "type": _type(doc)}


def _currency_evidence(data):
    """Accept a single explicit monetary label for a missing currency, never a company default."""
    from app.services.source_decisions import usable
    if not usable(data) or data.get("currency") or "currency" in (data.get("uncertain_fields") or []):
        return None
    matches = list(re.finditer(
        r"(?im)^\s*(?:currency|amount|total(?: payable| credit| amount)?|charge)\s*:?[ \t]+([A-Z]{3})\b(?=[ \t]*(?:$|[\d,]))",
        data["source_text"]))
    if not matches or len({m[1].upper() for m in matches}) != 1:
        return None
    return matches[0][1].upper(), matches[0][0].strip()


def _printed_movement(data, tx, bank, movement):
    """A reference substring or a model-supplied amount alone cannot corroborate a movement."""
    from app.services.source_decisions import TABLE_MONEY, amount
    text = str(data.get("source_text") or "")
    reference = str(tx.get("reference") or "").strip()
    if not reference or not re.search(r"(?<![\w/-])"+re.escape(reference)+r"(?![\w/-])",text,re.I):
        return False
    if not re.search(r"(?<!\w)"+re.escape(str(bank).strip())+r"(?!\w)",text,re.I):
        return False
    if not re.search(r"\b"+re.escape(str(tx.get("date")))+r"\b",text):
        return False
    if not re.search(r"\b"+re.escape(str(data.get("currency")))+r"\b",text,re.I):
        return False
    return any(amount(v)==abs(movement) for v in re.findall(
        r"(?<![\w.,/-])"+TABLE_MONEY.pattern+r"(?![\w.,/-])",text))


def analyze_batch(documents, decisions=None, *, compact=False):
    docs = [doc for doc in documents if _doc_data(doc)]
    decisions = decisions or {}
    relationships, findings, allocated = [], [], {}
    chains, movements, pending = [], [], defaultdict(list)
    def leg(source, target, amount, locator, state, included, reason=None):
        return dict(source=_summary(source), target=_summary(target), amount=f"{amount:.2f}" if amount is not None else None,
                    locator=locator, state=state, included=included, reason=reason)
    edges = defaultdict(list)
    invoices = [doc for doc in docs if _type(doc) in INVOICES]
    credit_docs = [doc for doc in docs if _type(doc) in CREDITS]
    credit_refs = {_key(_doc_data(doc).get(f)) for doc in credit_docs for f in NUMBERS} - {""}
    invoice_refs = {_key(_doc_data(doc).get(f)) for doc in invoices for f in NUMBERS} - {""}
    printed_currency = {doc.id:_currency_evidence(_doc_data(doc)) for doc in docs}
    def currency(doc):
        return _doc_data(doc).get("currency") or (printed_currency[doc.id] or (None,))[0]

    by_party, by_ref, by_amount = defaultdict(set), defaultdict(set), defaultdict(list)
    for target in docs:
        data = _doc_data(target)
        for value in _party(target):
            if value:
                by_party[value].add(target.id)
        for key in (*NUMBERS,*REFS,"purchase_order_number","delivery_note_number","receipt_note_number"):
            if data.get(key):
                by_ref[_key(data[key])].add(target.id)
        for label in ("delivery_note","receipt_note"):
            for note in data.get(label+"s") or []:
                if isinstance(note,dict):
                    by_ref[_key(note.get(label+"_no") or note.get("number"))].add(target.id)
        by_amount[_total(data)].append(target)
    targets_by_id = {d.id:d for d in docs}
    invoice_ids = {d.id for d in invoices}
    def finding(doc, code, status, message, fields, related=(), category="supporting_evidence"):
        findings.append(dict(document=_summary(doc), code=code, status=status, message=message,
                             category=category, related_documents=[_summary(r) for r in related],
                             evidence=field_evidence(doc, _doc_data(doc), fields)))

    def link(doc, target, kind, locator, score, reasons, fields, conflict=False):
        state = decisions.get((kind, doc.id, target.id, locator), "suggested")
        if compact:
            # Callers annotate the last candidate. Discard previous evidence in
            # background mode, which consumes findings rather than candidates.
            relationships[:] = [{"evidence": []}]
            return state
        relationships.append(dict(kind=kind, source_locator=locator, confidence=max(0,min(score, 100)),
            status="conflict" if conflict else "strong_candidate" if score >= 90 else "candidate",
            review_status=state, documents=[_summary(doc), _summary(target)], reasons=reasons,
            evidence=_relationship_evidence(doc, target, locator)))
        return state

    def support(doc, targets, kind, refs, amount, locator="", allocate=False):
        d = _doc_data(doc)
        name, trn = _party(doc)
        lines = _lines(d)
        fields = _fields(d) + ([locator + ".reference", locator + ".amount"] if locator else [])
        extra_evidence = []
        if _type(doc) in PAYMENTS and not locator:
            for line in str(d.get("source_text") or "").splitlines():
                if "against" in line.casefold() and any(ref in _key(line) for ref in refs):
                    extra_evidence.append(dict(file=doc.file_name,field="printed_reference",text=line[:500]))
        options = []
        had_conflict = False
        allowed = invoice_ids if targets is invoices else {t.id for t in targets}
        possible = by_party[name] | by_party[trn]
        for value in refs | {_key(d.get(k)) for k in (*NUMBERS,"delivery_note_number","receipt_note_number")} - {""}:
            possible.update(by_ref[value])
        for target_id in sorted(possible & allowed):
            target=targets_by_id[target_id]
            data = _doc_data(target)
            other, tax = _party(target)
            names_a, trns_a = _party_values(doc)
            names_b, trns_b = _party_values(target)
            # Return notes and generic credit notes often reverse issuer and
            # recipient columns. Their source reference plus any shared party
            # identity is the useful check; comparing only one side is wrong.
            trn_same = bool(trn and tax and trn == tax and _party_trn_reliable(doc) and _party_trn_reliable(target))
            if kind == "return_credit":
                # The return note's direction tells us which external party to
                # compare. The credit note's vendor/buyer columns may be reversed.
                same = bool(name and name in names_b or trn_same and tax in trns_b)
            else:
                same = bool(name and name == other or trn_same)
            originals = {_key(data.get(f)) for f in NUMBERS} - {""}
            if kind.startswith("order_") and not data.get("purchase_order_number") and refs and not refs & originals:
                # An order number on the order itself does not establish an
                # incompatible reference on a note that names no order.
                fallback = True
            else:
                fallback = False
            if kind.startswith("order_"):
                originals.add(_key(data.get("purchase_order_number")))
            if kind == "return_credit":
                originals.update(_key(data.get(f)) for f in REFS)
            note_field = ("delivery_note" if _type(doc)=="delivery_note" else "receipt_note"
                          if _type(doc) in {"grn","goods_received_note","receipt_note"} else "")
            reverse_match = False
            if note_field:
                note_ids = {_key(d.get(k)) for k in (*NUMBERS, note_field+"_number")} - {""}
                printed = {_key(data.get(note_field+"_number"))}
                printed.update(_key(n.get(note_field+"_no") or n.get("number"))
                               for n in data.get(note_field+"s") or [] if isinstance(n,dict))
                reverse_match = bool(printed & note_ids)
            exact = bool(refs & originals) or reverse_match
            target_lines = _lines(data)
            shared = lines.keys() & target_lines.keys()
            total = _total(data)
            equal = amount is not None and total is not None and amount == total
            partial = allocate and amount is not None and total is not None and 0 < amount < total
            if not exact and ((refs and not fallback) or not same or not (shared or equal or partial)):
                continue
            wrong_side = (_type(doc) in SALES and _type(target) in PURCHASES or
                          _type(doc) in PURCHASES and _type(target) in SALES)
            if kind == "refund_credit":
                wrong_side = (_type(target) == "supplier_credit_note" and _type(doc) not in {"receipt","receipt_voucher"} or
                              _type(target) == "our_credit_note" and _type(doc) in {"receipt","receipt_voucher"})
            if kind == "return_credit":
                expected = {"customer_return_note": {"our_credit_note", "credit_note"},
                            "supplier_return_note": {"supplier_credit_note", "credit_note"}}
                compatible = expected.get(_type(doc))
                wrong_side = bool(compatible and _type(target) not in compatible)
            if wrong_side and not exact:
                continue
            reasons = []
            score = 0
            for condition, label, points in ((exact, "Printed reference matches", 50), (same, "Same party", 30),
                    (equal, "Equal amounts", 15), (partial, "Possible partial allocation", 5),
                    (shared, "Common item code or name", 10)):
                if condition:
                    reasons.append(label)
                    score += points
            conflicts = []
            if d.get("resolution_hold") or data.get("resolution_hold"):
                conflicts.append("Check the company's role and external party against both originals")
            if reverse_match and refs and not refs & originals:
                conflicts.append("Invoice and goods note references disagree")
            reliable_trn_mismatch = bool(trn and tax and trn != tax and
                                         _party_trn_reliable(doc) and _party_trn_reliable(target))
            if wrong_side:
                conflicts.append("Transaction sides differ")
            if reliable_trn_mismatch:
                conflicts.append("Verified party TRNs differ")
            if name and other and name != other and not same:
                conflicts.append("Party names differ")
            if currency(doc) and currency(target) and _key(currency(doc)) != _key(currency(target)):
                conflicts.append("Currencies differ")
            if allocate and (d.get("settlement_reference_review") or d.get("trn_review") or data.get("trn_review")):
                conflicts.append("Unresolved reference or tax identity check")
            if allocate and len(refs)>1:
                conflicts.append("Multiple original invoice references on one allocation")
            if lines and target_lines and not shared:
                conflicts.append("No matching line identity")
            for k in sorted(shared):
                a, b = lines[k], target_lines[k]
                if a.get("unit") and b.get("unit") and _key(a["unit"]) != _key(b["unit"]):
                    conflicts.append(f"{k} units differ")
                elif _type(doc) in LOGISTICS and _amount(a.get("quantity")) is not None and _amount(b.get("quantity")) is not None and _amount(a["quantity"]) != _amount(b["quantity"]):
                    reasons.append(f"{k} quantities differ, check partial deliveries")
                    score -= 10
                elif _amount(a.get("quantity")) is not None and _amount(a["quantity"]) == _amount(b.get("quantity")):
                    reasons.append(f"{k} quantity agrees")
                    score += 3
            state = link(doc, target, kind, locator, 0 if conflicts else score, reasons + conflicts, fields, bool(conflicts))
            relationships[-1]["evidence"].extend(extra_evidence)
            for item in (doc,target):
                if printed_currency[item.id]:
                    code,quote = printed_currency[item.id]
                    relationships[-1]["evidence"].append(dict(file=item.file_name,field="printed_currency",
                        value=code,text=quote))
            if state == "rejected":
                continue
            if conflicts:
                had_conflict = True
                finding(doc, kind + "_conflict", "conflict", ", ".join(conflicts), fields, [target])
            else:
                options.append((target, state, exact and same))
        chosen = [r for r in options if r[1] == "confirmed"] or options
        if len(chosen) != 1:
            if not (had_conflict and not options) and (options or refs or allocate or _type(doc) in RETURNS | LOGISTICS):
                finding(doc, "supporting_invoice_missing" if not options else "ambiguous_link",
                        "missing" if not options else "conflict",
                        f"{kind.replace('_',' ')} needs a matching source." if not options else "Several candidates match. Confirm one link.",
                        fields, [r[0] for r in options])
            return
        target, state, exact = chosen[0]
        if allocate:
            hold = None
            if not currency(doc) or not currency(target) or not (d.get("currency") or _doc_data(target).get("currency")):
                hold = "Verify the currency against both originals before counting this allocation."
            elif state == "stale":
                hold = "Source evidence changed. Review the allocation again."
            elif state != "confirmed" and not exact:
                hold = "Verify the party and original reference before counting this allocation."
            if hold:
                finding(doc, "pending_link", "pending", hold, fields, [target])
                pending[target.id].append(leg(doc,target,amount,locator,state,False,hold))
            elif amount is None or amount <= 0:
                finding(doc, "allocation_amount", "missing", "Check the allocation amount.", fields, [target])
            else:
                allocated.setdefault(target.id, []).append((doc, amount, fields, state))
                edges[target.id].append(leg(doc,target,amount,locator,state,True))

    for doc in docs:
        d, t = _doc_data(doc), _type(doc)
        if t in INVOICES | CREDITS | {"debit_note"}:
            findings.extend(dict(document=_summary(doc), category="extraction_evidence", **row)
                            for row in _reconcile_document(doc))
        refs = {_key(d.get(k)) for k in REFS} - {""}
        if t in PAYMENTS and not d.get("settlement_allocations"):
            printed = re.findall(r"\b(?:against\s+document|refund\s+received\s+against)\s*[:#]?\s*([a-z0-9][a-z0-9/_-]*\d[a-z0-9/_-]*)", str(d.get("source_text") or ""), re.I)
            refs.update(_key(v) for v in printed)

            if refs & credit_refs and any(by_ref[ref] & invoice_ids and any(
                    ref in {_key(_doc_data(targets_by_id[i]).get(f)) for f in NUMBERS}
                    for i in by_ref[ref] & invoice_ids) for ref in refs):
                finding(doc,"reference_collision","conflict","Reference identifies both a credit and invoice. Check the source.",FIELDS)
                continue
            if refs & credit_refs:
                support(doc, credit_docs, "refund_credit", refs, _total(d), allocate=True)
                continue
        if t in PAYMENTS and d.get("settlement_allocations"):
            parts = d["settlement_allocations"]
            if not isinstance(parts, list) or not all(isinstance(p,dict) for p in parts):
                finding(doc,"allocation_shape","conflict","Review malformed payment allocations.",FIELDS)
                continue
            references = [_key(p.get("reference")) for p in parts]
            if (not all(references) or len(set(references)) != len(parts)
                    or set(references) & credit_refs & invoice_refs):
                finding(doc,"reference_collision","conflict","Check missing, repeated or ambiguous allocation references.",
                        [f"settlement_allocations.{i}.reference" for i in range(len(parts))])
                continue
            amounts = [_amount(r.get("amount")) if isinstance(r, dict) else None for r in parts]
            if not all(v and v > 0 for v in amounts) or _total(d) is None or sum(amounts) != _total(d):
                finding(doc, "allocation_total", "conflict", "Split allocations do not reconcile to the payment.",
                        [*FIELDS, *(f"settlement_allocations.{i}.amount" for i in range(len(parts)))])
                continue
            for i, part in enumerate(parts):
                refund = _key(part.get("reference")) in credit_refs
                support(doc, credit_docs if refund else invoices, "refund_credit" if refund else "settlement_invoice", {_key(part.get("reference"))} - {""},
                        amounts[i], f"settlement_allocations.{i}", True)
        elif t in PAYMENTS | CREDITS | RETURNS | LOGISTICS | {"debit_note"}:
            kind = ("settlement" if t in PAYMENTS else "credit" if t in CREDITS else
                    "order" if t == "purchase_order" else t)
            if t == "purchase_order":
                refs.update({_key(d.get(k)) for k in (*NUMBERS, "purchase_order_number")} - {""})
                support(doc, [r for r in docs if _type(r) in {"receipt_note","grn","goods_received_note"}],
                        "order_grn", refs, _total(d))
            if t in RETURNS:
                support(doc, [r for r in docs if _type(r) in CREDITS], "return_credit", refs, _total(d))
            support(doc, invoices, kind + "_invoice", refs, _total(d), allocate=t in PAYMENTS | CREDITS | {"debit_note"})

    for invoice in invoices:
        rows = allocated.get(invoice.id, [])
        total = _total(_doc_data(invoice))
        if total is None:
            finding(invoice, "invoice_amount", "missing", "Invoice total unavailable.", FIELDS, category="extraction_evidence")
            continue
        payments = sum(v for r,v,_,_ in rows if _type(r) in PAYMENTS)
        credits = sum(v for r,v,_,_ in rows if _type(r) in CREDITS)
        debits = sum(v for r,v,_,_ in rows if _type(r) == "debit_note")
        refunds = [(r,v,f,s) for credit,*_ in rows if _type(credit) in CREDITS
                   for r,v,f,s in allocated.get(credit.id,[])]
        refunded = sum(v for _,v,_,_ in refunds)
        rows = rows + refunds
        due = total + debits - payments - credits + refunded
        legs = edges[invoice.id] + pending[invoice.id]
        for edge in list(legs):
            if edge["source"]["type"] in CREDITS:
                cid = edge["source"]["id"]
                legs.extend({**child, "included":child["included"] and edge["included"],
                             "reason":child["reason"] if edge["included"] else "Review the original credit link first."}
                            for child in edges[cid] + pending[cid])
        status = ("credit_balance" if due < 0 and credits > 0 else "conflict" if due < 0 else
                  "matched" if due == 0 else "partial" if rows else "unmatched")
        basis = "Provisional" if any(state != "confirmed" for *_,state in rows) else "Reviewed" if rows else "Open"
        if any(sum(v for _,v,_,_ in allocated.get(c.id, [])) > amount
               for c,amount,*_ in rows if _type(c) in CREDITS):
            status = "conflict"
        chains.append(dict(invoice=_summary(invoice),currency=currency(invoice),
                           total=f"{total:.2f}",remaining=f"{due:.2f}",legs=legs,status=status,basis=basis))
        balance_message = (f"Credit balance {abs(due):.2f} remains for refund or future allocation."
                           if status == "credit_balance" else f"remaining {due:.2f}.")
        finding(invoice, "invoice_settlement", status,
                f"{basis} · {_doc_data(invoice).get('currency') or ''} invoice {total:.2f}, payments {payments:.2f}, credits {credits:.2f}, refunds {refunded:.2f}, debits {debits:.2f}, {balance_message}",
                FIELDS, [r for r, *_ in rows], "accounting_decision")
        for r, _, fields, _ in rows:
            findings[-1]["evidence"].extend(field_evidence(r, _doc_data(r), fields))

    for credit in credit_docs:
        refunds = allocated.get(credit.id,[])
        value = _total(_doc_data(credit))
        if refunds and value is not None and sum(v for _,v,_,_ in refunds) > value:
            finding(credit,"excess_refund","conflict","Refunds exceed the referenced credit.",FIELDS,
                    [r for r,*_ in refunds],"accounting_decision")
    used = {}
    from app.services.source_decisions import account_table, usable, named_cash
    from app.services.source_recovery import statement_from_text
    from collections import Counter
    movement_sources = Counter()
    seen_movements = {}
    for doc in docs:
        if _type(doc) != "bank_statement":
            continue
        d = _doc_data(doc)
        balance = _amount(d.get("opening_balance"))
        closing = _amount(d.get("closing_balance"))
        transactions = d.get("transactions") or []
        if d.get("statement_review") or not isinstance(transactions, list):
            finding(doc, "statement_review", "conflict", d.get("statement_review") or "Review statement rows.",
                    ["opening_balance","closing_balance"], category="bank_reconciliation")
            continue
        try:
            printed_table = statement_from_text(d["source_text"]) if usable(d) else None
        except (ValueError, InvalidOperation, OverflowError):
            printed_table = None
        for i, tx in enumerate(transactions):
            loc = f"transactions.{i}"
            fields = [loc + "." + k for k in ("date","description","reference","debit","credit","amount","balance")]
            tx = tx if isinstance(tx, dict) else {}
            debit, credit = _amount(tx.get("debit")), _amount(tx.get("credit"))
            movement = _amount(tx.get("amount")) if debit is credit is None else (credit or 0) - (debit or 0)
            if not movement or debit and credit or any(tx.get(k) not in (None,"") and (v is None or v < 0)
                    for k,v in (("debit",debit),("credit",credit))):
                balance = None
                finding(doc, "bank_direction", "conflict", f"Check movement {i+1} and direction.", fields, category="bank_reconciliation")
                continue
            if balance is not None:
                balance += movement
                printed = _amount(tx.get("balance"))
                if printed is not None and balance!=printed:
                    finding(doc, "running_balance", "conflict", f"Row {i+1} expected balance {balance:.2f}.", fields, category="bank_reconciliation")
            ref = _key(tx.get("reference") or tx.get("transaction_reference"))
            account = _key(d.get("account_number") or d.get("bank_account"))
            signature = (account, _key(d.get("currency")), str(tx.get("date")), ref, movement)
            if account and tx.get("date") and ref:
                if signature in seen_movements:
                    first_doc, first_fields = seen_movements[signature]
                    for statement, paths in ((first_doc,first_fields),(doc,fields)):
                        finding(statement,"duplicate_movement","conflict",
                                "Repeated bank reference, date and amount. Review overlapping statements.",
                                paths,category="bank_reconciliation")
                else:
                    seen_movements[signature] = (doc,fields)
            desc = _key(tx.get("description"))
            options = []
            for target in by_amount[abs(movement)]:
                td = _doc_data(target)
                if _type(target) in {"contra_voucher","bank_charges_voucher"}:
                    td = account_table(td)
                if td.get("account_review") or named_cash(td.get("bank_account")) or (
                        _type(target)!="contra_voucher" and _key(td.get("payment_method")) in {"cash", "pettycash"}):
                    continue
                internal = _type(target) in {"journal_voucher","contra_voucher"}
                if not internal and _type(target) not in ({"receipt","receipt_voucher","bank_interest_received_voucher"} if movement > 0 else
                                         {"payment","payment_voucher","bank_charges_voucher"}):
                    continue
                if d.get("bank_account") and td.get("bank_account") and _key(d["bank_account"])!=_key(td["bank_account"]):
                    continue
                if d.get("currency") and td.get("currency") and _key(d["currency"]) != _key(td["currency"]):
                    continue
                if _total(td) != abs(movement):
                    continue
                same_ref = ref and ref in {_key(td.get(k)) for k in (*NUMBERS,"reference","payment_reference","transaction_reference")}
                if internal:
                    if not same_ref:
                        continue
                    account = _key(d.get("bank_account") or td.get("bank_account"))
                    legs = [l for l in td.get("journal_entries") or [] if isinstance(l,dict)
                            and account and _key(l.get("ledger_name"))==account]
                    table_direction = td.get("transfer_direction") if _type(target)=="contra_voucher" and td.get("account_evidence") else None
                    if table_direction and (table_direction=="deposit") != (movement>0):
                        finding(doc,"bank_leg","conflict","Transfer direction differs from the bank movement.",fields,[target],"bank_reconciliation")
                        continue
                    if (legs or not table_direction) and (len(legs)!=1 or (_amount(legs[0].get("debit")) or 0)-(_amount(legs[0].get("credit")) or 0)!=movement):
                        finding(doc,"bank_leg","pending","Reference matches. Verify the bank leg and transfer direction.",fields,[target],"bank_reconciliation")
                        continue
                party = _party(target)[0]
                if not same_ref and not (len(party)>=4 and party in desc):
                    continue
                state = link(doc,target,"bank_transaction",loc,95 if same_ref else 70,
                             ["Amount and direction agree", "Reference matches" if same_ref else "Party in statement description"],fields)
                if state != "rejected":
                    movement_sources[target.id] += 1
                    original = printed_table["transactions"][i] if printed_table and len(printed_table["transactions"])==len(transactions) else {}
                    bank = d.get("bank_account")
                    source_bank = td.get("bank_account") or (bank if internal and legs else None)
                    if td.get("account_evidence"):
                        relationships[-1]["evidence"].append(dict(file=target.file_name,field="account_table",
                            text=td["account_evidence"],value=source_bank))
                    checks = [
                        (same_ref and ref==_key(original.get("reference")), "transaction reference"),
                        (usable(td) and original, "independent source and statement rows"),
                        (bank and _key(bank)==_key(source_bank)==_key((printed_table or {}).get("bank_account")), "bank account"),
                        (d.get("currency") and _key(d["currency"])==_key(td.get("currency"))==_key((printed_table or {}).get("currency")), "currency"),
                        (original.get("date") and original["date"]==tx.get("date")== (td.get("document_date") or td.get("invoice_date")), "date"),
                        ((_amount(original.get("credit")) or 0)-(_amount(original.get("debit")) or 0)==movement, "signed amount"),
                        (bank and _printed_movement(td,tx,bank,movement), "printed reference, date, currency, account and amount"),
                        (not any(td.get(k) for k in ("trn_review","settlement_reference_review","invoice_direction_review","resolution_hold")), "party or reference exception"),
                        (state!="stale","changed source evidence"),
                    ]
                    options.append((target,state,[msg for passed,msg in checks if not passed]))
            selected = [r for r in options if r[1]=="confirmed"] or options
            status = "missing" if not selected else "conflict" if len(selected)>1 else "pending"
            if len(selected)==1 and selected[0][1]=="confirmed":
                tid = selected[0][0].id
                status = "matched" if tid not in used else "conflict"
                if tid in used:
                    findings[used[tid]]["status"]="conflict"
                used[tid]=len(findings)
            movements.append(dict(statement=_summary(doc), locator=loc, date=tx.get("date"), reference=tx.get("reference"),
                amount=f"{movement:+.2f}",currency=d.get("currency"), account=d.get("bank_account"),
                source=_summary(selected[0][0]) if len(selected)==1 else None,
                checks=options[0][2] if len(options)==1 else ["competing sources" if options else "missing source"],
                corroborated=len(options)==1 and not options[0][2],index=len(findings)))
            finding(doc,"bank_movement",status,f"Movement {i+1} · {movement:+.2f} · {len(selected)} possible source(s).",
                    fields,[r[0] for r in selected],"bank_reconciliation")
        if closing is None and isinstance(transactions,list) and transactions and isinstance(transactions[-1],dict):
            closing = _amount(transactions[-1].get("balance"))
        delta = closing-balance if balance is not None and closing is not None and transactions else None
        finding(doc,"statement_balance","missing" if delta is None else "conflict" if delta!=0 else "matched",
                "Incomplete balance or movement evidence." if delta is None else f"Calculated closing balance {balance:.2f}, difference {delta:.2f}.",
                ["opening_balance","closing_balance",f"transactions.{len(transactions)-1}.balance"], category="bank_reconciliation")
    blocked = {f["document"]["id"] for f in findings if f["category"]=="bank_reconciliation"
               and f["status"] in {"conflict","missing"}}
    for row in movements:
        entry = findings[row.pop("index")]
        if row["source"] and movement_sources[row["source"]["id"]] > 1:
            entry["status"] = "conflict"
            row["checks"].append("source used by multiple movements")
        row["status"] = entry["status"]
        if row["statement"]["id"] in blocked or (row["source"] and movement_sources[row["source"]["id"]]!=1):
            row["corroborated"] = False
            if not row["checks"]:
                row["checks"].append("unresolved statement exceptions")
    if compact:
        relationships.clear()
    else:
        relationships.sort(key=lambda r:-r["confidence"])
    return dict(documents=len(docs), relationships=relationships, findings=findings,
                settlement_chains=chains, bank_movements=movements,
                summary=dict(strong_candidates=sum(r["status"]=="strong_candidate" for r in relationships),
                             candidates=sum(r["status"]=="candidate" for r in relationships),
                             conflicts=sum(r["status"]=="conflict" for r in findings),
                             missing_support=sum(r["code"]=="supporting_invoice_missing" for r in findings)))
