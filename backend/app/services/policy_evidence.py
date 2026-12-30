"""Reproducible document observations. No document grants authority to change books."""
import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from app.services.autonomous_policy import tax_id, valid_tax_id, currency_codes, inline_rates
from app.services.source_decisions import usable

HEADER = re.compile(r"(?:VAT|value added tax)(?:\s+rate)?\s*\(?\s*%\s*\)?", re.I)
END = re.compile(r"^(?:sub\s*total|total|taxable amount|grand total|net total)\b", re.I)
ROLE = re.compile(r"^(supplier|issuer|seller|vendor|from|bill to|buyer|recipient|customer|sold to)\s*:?\s*$", re.I)
ID = re.compile(r"^(?:TRN|VAT(?:\s*(?:reg(?:istration)?|tax))?\s*(?:ID|number|no\.?|#)?|tax ID|GSTIN)\s*[:#-]?\s*([A-Z0-9][A-Z0-9 -]{3,40})$", re.I)


def normalized(text):
    return unicodedata.normalize("NFKC", text).replace("\u066a", "%").replace("\u066b", ".")


def number(value, *, rate=False):
    if isinstance(value, bool) or value is None:
        return None
    text = normalized(str(value)).strip()
    if rate:
        text = text.removesuffix("%").strip().replace(",", ".")
    elif re.fullmatch(r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?", text):
        text = text.replace(",", "")
    if not re.fullmatch(r"-?\d{1,16}(?:\.\d{1,8})?", text):
        return None
    try:
        n = Decimal(text)
        if n.is_finite() and (not rate or 0 <= n <= 100):
            return n
    except InvalidOperation:
        pass
    return None


def vat_cells(rows):
    """Keep only numeric cells aligned with a percentage heading and a line amount."""
    pages = defaultdict(list)
    for row in rows:
        if len(row.get("box") or []) == 4:
            pages[row["page"]].append(row)
    cells = []
    for page, lines in pages.items():
        lines.sort(key=lambda r: r["box"][1])
        headers = [r for r in lines if HEADER.fullmatch(normalized(r["text"]).strip())]
        if len(headers) != 1:
            continue
        left, top, width, height = headers[0]["box"]
        if width > .20 or height <= 0:
            continue
        numeric = defaultdict(list)
        for line in lines:
            x, y, w, h = line["box"]
            if y <= top + height / 2:
                continue
            if END.match(line["text"].strip()):
                break
            text = normalized(line["text"]).strip()
            if number(text.removesuffix("%")) is not None or number(text, rate=True) is not None:
                numeric[round((y+h/2)*1000)].append((x+w/2, line))
        for y, group in numeric.items():
            aligned = [r for x,r in group if left-.004 <= x <= left+width+.004]
            if len(aligned) != 1 or len(group) < 2:
                continue
            rate = number(aligned[0]["text"], rate=True)
            if rate is not None:
                cells.append(dict(page=page, box=aligned[0]["box"], rate=str(rate)))
                if len(cells) > 500:
                    return []
    return cells


def legacy_table(lines):
    """Recover a flattened quantity / price / percentage / net table only with row arithmetic."""
    found = []
    for i, label in enumerate(lines):
        if i < 2 or i+1 >= len(lines) or not HEADER.fullmatch(label):
            continue
        if not (re.fullmatch(r"qty|quantity", lines[i-2], re.I)
                and re.fullmatch(r"(?:unit )?(?:price|rate)(?: [A-Z]{3})?", lines[i-1], re.I)
                and re.fullmatch(r"(?:net|amount|net amount)(?: [A-Z]{3})?", lines[i+1], re.I)):
            continue
        row = []
        for cell in lines[i+2:i+3002]:
            if END.match(cell):
                return found if not row else []
            if number(cell.removesuffix("%")) is None and number(cell, rate=True) is None:
                if row:
                    return []
                continue
            row.append(cell)
            if len(row) == 4:
                q, price, rate, net = number(row[0]), number(row[1]), number(row[2], rate=True), number(row[3])
                if None in (q, price, rate, net) or not q or abs(q*price-net) > Decimal(".01"):
                    return []
                found.append((rate,net))
                row = []
        return []
    return []


def identity(lines, data, expected, diagnostics=None):
    """Bind labelled tax numbers in source order, including two adjacent party headers."""
    def conflict(message):
        if diagnostics is not None:
            diagnostics["detail"] = message
        return "conflict"

    expected = tax_id(expected)
    if not valid_tax_id(expected):
        return None
    queue, roles = [], defaultdict(set)
    for line in lines:
        # Inline role and registration labels can also occur on the same line.
        inline = re.fullmatch(r"(Supplier|Issuer|Seller|Vendor|Bill to|Buyer|Recipient|Customer)\s*:?\s+(.+)",line,re.I)
        if inline and ID.fullmatch(inline[2]):
            queue.append("issuer" if inline[1].lower() in {"supplier","issuer","seller","vendor"} else "buyer")
            line = inline[2]
        if HEADER.fullmatch(line) or END.match(line):
            break
        heading = ROLE.fullmatch(line)
        if heading:
            queue.append("issuer" if heading[1].lower() in {"supplier","issuer","seller","vendor","from"} else "buyer")
        match = ID.fullmatch(line)
        if match and queue:
            value = tax_id(match[1])
            if valid_tax_id(value):
                roles[queue.pop(0)].add(value)
    for role, key in (("issuer","vendor_trn"),("buyer","buyer_trn")):
        extracted = tax_id(data.get(key))
        if len(roles[role]) > 1:
            return conflict(f"Multiple printed tax IDs for the {role}.")
        if roles[role] and extracted and extracted not in roles[role]:
            return conflict(f"The extracted {role} tax ID differs from the printed ID.")
    matched = [k for k,v in roles.items() if expected in v]
    if len(matched) > 1:
        return conflict("The company appears on both sides of the tax document.")
    if matched:
        other = "buyer_trn" if matched[0] == "issuer" else "vendor_trn"
        if tax_id(data.get(other)) == expected:
            return conflict("The extracted counterparty uses the company tax ID.")
        return matched[0]
    if roles["issuer"] or roles["buyer"]:
        return None
    # Reuse verified letterhead handling when labels are absent.
    from app.services.party_resolution import resolve_side
    role = resolve_side("\n".join(lines),expected).get("role") if expected.isdigit() else None
    if role in ("issuer","buyer"):
        own, other = ("vendor_trn","buyer_trn") if role == "issuer" else ("buyer_trn","vendor_trn")
        if tax_id(data.get(own)) not in ("",expected) or tax_id(data.get(other)) == expected:
            return conflict("The letterhead and extracted party IDs disagree.")
        return role
    return None


def amounts(data, lines, currency):
    # Recover printed totals for legacy documents. Reject disagreements with structured values.
    values = {}
    for key, label in (("subtotal",r"sub\s*total|taxable amount"),("vat_amount",r"VAT|VAT amount"),
                       ("total_amount",r"(?:grand )?total(?: payable| credit| due)?")):
        printed = set()
        for i,line in enumerate(lines[:-1]):
            if re.fullmatch(label,line,re.I):
                part = re.fullmatch(r"(?:([A-Z]{3})\s+)?(-?[\d,.]+)",lines[i+1])
                if part and (not part[1] or part[1] == currency):
                    printed.add(number(part[2]))
        value = number(data.get(key))
        if len(printed)>1 or None in printed or (value is not None and printed and value not in printed):
            return None
        if data.get(key) is not None and value is None:
            return None
        values[key] = value if value is not None else next(iter(printed),None)
    return values


# Only explicit trading documents can vote on a company rate. Historic rows
# without a type still go through full source, identity and arithmetic checks.
TAX_DOCUMENTS = frozenset({
    "purchase_invoice", "supplier_invoice", "sales_invoice", "sale_invoice", "our_credit_note", "supplier_credit_note", "invoice", "tax_invoice",
    "credit_note", "debit_note", "purchase_credit_note", "sales_credit_note",
    "purchase_debit_note", "sales_debit_note", "tax_credit_note", "tax_debit_note",
})
SUPPORTING = frozenset({
    "payment_voucher", "receipt", "receipt_voucher", "purchase_order", "sales_order",
    "bank_statement", "contra_voucher", "journal_voucher", "bank_charges_voucher",
    "supplier_return_note", "customer_return_note", "receipt_note", "delivery_note",
    "goods_receipt_note", "payment_advice", "payment", "refund_receipt",
})
PARTY_LABELS = {
    "issued by": "issuer", "issued to": "recipient", "payer": "payer",
    "paid by": "payer", "paid to": "payee", "payee": "payee",
    "received from": "payer", "received by": "payee", "recipient": "recipient",
    "buyer": "buyer", "customer": "buyer", "supplier": "supplier", "vendor": "supplier",
    "seller": "supplier", "bill to": "buyer", "sold to": "buyer",
}


def supporting_roles(lines, expected):
    """Keep printed roles independent of the extraction's invoice-shaped fields."""
    target = tax_id(expected)
    if not valid_tax_id(target):
        return []
    pending, bound = [], defaultdict(set)
    for line in lines[:60]:
        label = line.rstrip(":").strip().casefold()
        if label in PARTY_LABELS:
            pending.append(PARTY_LABELS[label])
        elif END.match(line) or HEADER.fullmatch(line):
            break
        elif match := ID.fullmatch(line):
            value = tax_id(match[1])
            if not pending or not valid_tax_id(value):
                return []
            bound[pending.pop(0)].add(value)
    if pending or any(len(ids) != 1 for ids in bound.values()):
        return []
    roles = [role for role, ids in bound.items() if target in ids]
    if any(a in roles and b in roles for a,b in
           (("issuer","recipient"),("payer","payee"),("buyer","supplier"))):
        return []
    return roles


def document_scope(data, document_type=None):
    kind = str(document_type or data.get("document_type") or "").strip().lower()
    if kind in SUPPORTING:
        return "supporting"
    if kind and kind not in TAX_DOCUMENTS:
        return "unclassified"
    return "tax"


def supporting_rate(data, text, trn):
    """The one VAT rate a supporting record prints, or None when its readings disagree."""
    found = {number(r,rate=True) for r in re.findall(r"\bVAT\b(?:\s+at)?\s*\(?\s*(\d{1,2}(?:\.\d{1,2})?)\s*%", text, re.I)}
    found |= {Decimal(str(r)) for r in inline_rates(data,trn)}
    if data.get("vat_rate") is not None:
        found.add(number(data["vat_rate"],rate=True))
    found |= {number(line["vat_rate"],rate=True) for line in data.get("line_items") or []
              if isinstance(line,dict) and line.get("vat_rate") is not None}
    return float(next(iter(found))) if len(found) == 1 and None not in found else None


# Faults inside one document's own sums. Identity, direction, rate and reference
# conflicts are not here: those can mean the document says something else.
ARITHMETIC = frozenset({"tax_conflict", "total_conflict", "line_conflict"})


def observation(data, trn, document_type=None):
    if not isinstance(data,dict) or not usable(data):
        return {"issue":"unverified_source"}
    text = normalized(data["source_text"])
    lines = [" ".join(s.split()) for s in text.splitlines() if s.strip()]
    scope = document_scope(data, document_type)
    if scope != "tax":
        # A receipt or order can mention tax. Never silently disregard
        # contradictory tax evidence just because a classifier said "receipt".
        tax_signal = (any(data.get(k) is not None for k in ("vat_amount","vat_rate"))
                      or bool(data.get("policy_vat_cells"))
                      or any(isinstance(line,dict) and line.get("vat_rate") is not None
                             for line in (data["line_items"] if isinstance(data.get("line_items"),list) else []))
                      or bool(re.search(r"\b(?:VAT|value added tax)\b", text, re.I)
                              and "%" in text) or bool(inline_rates(data,trn)))
        roles = supporting_roles(lines,trn)
        result = {"issue": "tax_scope_conflict" if tax_signal else scope+"_document",
                  "document_roles":roles, "scope":scope}
        if tax_signal and scope == "supporting" and (rate := supporting_rate(data,text,trn)) is not None:
            result["supporting_rate"] = rate
        return result
    diagnostics = {}
    role = identity(lines,data,trn,diagnostics)
    kind = str(document_type or data.get("document_type") or "").strip().lower()
    if role not in ("issuer","buyer"):
        return {"issue":"identity_conflict" if role else "unbound_identity", **diagnostics}
    if (kind in {"purchase_invoice","supplier_invoice","supplier_credit_note"} and role!="buyer"
            or kind in {"sale_invoice","sales_invoice","our_credit_note"} and role!="issuer"):
        return {"issue":"direction_conflict"}
    result = {"role":role}
    codes = currency_codes([str(data.get("currency") or "").strip()])
    currency = next(iter(codes),None)
    if currency and re.search(r"(?<!\w)"+currency+r"(?!\w)",text):
        result["currency"] = currency
    cells = data.get("policy_vat_cells") or []
    table = legacy_table(lines)
    sources = {"printed": {Decimal(str(r)) for r in inline_rates(data,trn)},
               "table": {rate for rate,_ in table},
               "coordinates": {number(c.get("rate"),rate=True) for c in cells if isinstance(c,dict)}
               if isinstance(cells,list) else set()}
    sources = {k:v for k,v in sources.items() if v}
    rates = set().union(*sources.values())
    structured = number(data.get("vat_rate"),rate=True)
    if (None in rates or any(v != rates for v in sources.values())
            or data.get("vat_rate") is not None and (structured is None or rates and structured not in rates)):
        return {**result,"issue":"rate_conflict"}
    line_items = data.get("line_items")
    if isinstance(line_items,list):
        line_rates = [number(row["vat_rate"],rate=True) for row in line_items
                      if isinstance(row,dict) and row.get("vat_rate") is not None]
        if line_rates and rates and (not set(line_rates) <= rates or
                table and len(line_rates)==len(table) and line_rates!=[r for r,_ in table]):
            return {**result,"issue":"rate_conflict"}
    if not rates:
        return {**result,"issue":"missing_printed_rate"}
    # Kept even when the arithmetic fails, so a different rate is never hidden.
    result["printed_rates"] = sorted(map(float,rates))
    if structured is not None:
        sources["structured"] = {structured}
    totals = amounts(data,lines,currency)
    if not totals or any(v is None for v in totals.values()):
        return {**result,"issue":"unverified_totals"}
    net,tax,total = (totals[k] for k in ("subtotal","vat_amount","total_amount"))
    discount = number(data.get("discount_amount",0) or 0)
    if discount is None or not net or number(data.get("gst_amount") or 0) != 0:
        return {**result,"issue":"unverified_totals"}
    net -= discount
    if not net or net+tax != total:
        return {**result,"issue":"total_conflict"}
    if table and sum(n for _,n in table) != net:
        return {**result,"issue":"line_conflict"}
    if len(rates)>1 and not table:
        return {**result,"issue":"mixed_lines_unverified"}
    expected = sum(n*r/100 for r,n in table) if table else net*next(iter(rates))/100
    quantum = Decimal(1).scaleb(min(-2,tax.as_tuple().exponent,total.as_tuple().exponent))
    # Billing systems round half a cent up, down or per line. Allow one smallest
    # unit per printed line, capped at ten, the same limit used before posting.
    count = max(1,len(table),len(line_items) if isinstance(line_items,list) else 0)
    if abs(expected.quantize(quantum,rounding=ROUND_HALF_UP)-tax) > quantum*min(10,count):
        return {**result,"issue":"tax_conflict"}
    return {**result,"rates":sorted(map(float,rates)), "methods":sorted(sources)}


def stamp(value):
    if not value:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def summarize(documents, trn, *, truncated=False):
    rates, issuer_rates, currencies, issues = Counter(), Counter(), Counter(), Counter()
    from app.services.line_classification import line_kind
    sources, seen, references = [], set(), {}
    assets = False
    for doc in documents:
        data = doc.extracted_data
        kind = getattr(doc, "document_type", None)
        source = dict(document_id=str(doc.id),file_name=getattr(doc,"file_name",None),
                      document_type=kind, observed_at=stamp(getattr(doc,"updated_at",None)))
        sources.append(source)
        if getattr(doc,"corrections",None) or getattr(doc,"is_handwritten",False):
            source["issue"] = "reviewed_or_handwritten"
            issues["reviewed_or_handwritten"] += 1
            continue
        if not isinstance(data,dict) or not usable(data):
            source["issue"] = "unverified_source"
            issues["unverified_source"] += 1
            continue
        lines = data.get("line_items")
        if isinstance(lines,list) and any(isinstance(line,dict) and line_kind(line)=="asset" for line in lines):
            assets = True
        fingerprint = hashlib.sha256(" ".join(data["source_text"].split()).encode()).hexdigest()
        keys = {("text",fingerprint)}
        for field in ("content_hash","source_document_id","shared_source_hash"):
            if getattr(doc,field,None):
                keys.add(("file" if field!="source_document_id" else "source",getattr(doc,field)))
        ref = str(data.get("invoice_number") or "").strip().casefold()
        vendor = tax_id(data.get("vendor_trn"))
        if document_scope(data,kind) == "tax" and ref and valid_tax_id(vendor):
            # Same reference with different text requires reconciliation.
            # Never let ordering hide a conflicting duplicate.
            prior = references.setdefault((vendor,ref),fingerprint)
            if prior != fingerprint:
                source["issue"] = "reference_conflict"
                issues["reference_conflict"] += 1
                continue
        if seen & keys:
            source["issue"] = "duplicate"
            issues["duplicate"] += 1
            continue
        seen.update(keys)
        item = observation(data,trn,kind)
        source.update(item, fingerprint=fingerprint)
        if item.get("role"):
            source["document_roles"] = [item["role"]]
            if item["role"]=="issuer" and kind in ("sales_invoice","sale_invoice"):
                source["document_roles"].append("supplier")
        if item.get("issue"):
            issues[item["issue"]] += 1
        if item.get("currency"):
            currencies[item["currency"]] += 1
        for value in item.get("rates",[]):
            rates[str(value)] += 1
            if item["role"] == "issuer":
                issuer_rates[str(value)] += 1

    # A bank fee or an order that prints the invoices' own rate agrees with them. Any other rate still conflicts.
    for source in sources:
        if source.get("issue") == "tax_scope_conflict" and rates.keys() == {str(source.get("supporting_rate"))}:
            source["issue"] = "supporting_document"
            issues["tax_scope_conflict"] -= 1
            issues["supporting_document"] += 1
    issues = +issues
    return dict(verified_at=datetime.now(timezone.utc).isoformat(),assets=assets,rates=dict(rates),issuer_rates=dict(issuer_rates),currencies=dict(currencies),
                issues=dict(issues),sources=sources,documents_checked=len(documents),truncated=truncated,
                multiple_rates=len(rates)>1,
                reason=None if rates else "No company-bound VAT percentage reconciled to the invoice totals.")


def project(client, row, evidence):
    """Recompute after any source revision. Candidates never enter effective or approved values."""
    from app.services.autonomous_policy import suggestions, effective_policy, conflicts, policy_diagnostics
    from app.services.master_catalog import timestamp
    setup = client.tally_setup or {}
    catalog = setup.get("catalog") or {}
    facts = suggestions(client)
    approved = row.policy if row else {}
    effective = effective_policy(approved,facts)
    disagreements = conflicts(approved,facts)
    rate = effective.get("vat_rate")
    issued = evidence["issuer_rates"]
    evidence = dict(evidence, approved_rate=approved.get("vat_rate"),
                    corroborated=rate is not None and any(float(r)==rate for r in issued),
                    different_issuer_rates=[r for r in issued if rate is not None and float(r)!=rate])
    sources, provenance = {}, {}
    for key in effective:
        saved = approved.get(key) is not None
        sources[key] = "approved_policy" if saved else "verified_tally"
        provenance[key] = dict(source=sources[key],
            at=stamp(row.updated_at if saved else timestamp(catalog.get("synced_at"))),
            revision=row.revision if saved else None)
    unresolved = [key for key in ("currency","inventory_tracking","tax_registered") if effective.get(key) is None]
    if rate is None and (effective.get("tax_registered") is True or
                         effective.get("tax_registered") is None and issued):
        unresolved.append("vat_rate")
    # The capitalization threshold is optional. An asset is reviewed on its own
    # document, so a blank threshold is not an open question about the company.
    candidates = {}
    # A document whose own sums do not add up is flagged by itself. It cannot hold
    # back the company settings unless it also prints a different rate.
    printed = {float(r) for r in issued}
    set_aside = [s for s in evidence["sources"] if s.get("issue") in ARITHMETIC
                 and printed and set(s.get("printed_rates") or []) == printed]
    isolated = Counter(s["issue"] for s in set_aside)
    evidence["set_aside"] = [s.get("file_name") or s["document_id"] for s in set_aside]
    rate_blockers = sorted(k for k,n in evidence["issues"].items()
                           if n > isolated[k] and (k.endswith("_conflict") or k=="mixed_lines_unverified"))
    if evidence["issues"].get("unbound_identity"):
        rate_blockers.append("unbound_identity")
    if evidence["multiple_rates"]:
        rate_blockers.append("multiple_rates")
    if evidence["truncated"]:
        rate_blockers.append("incomplete_sample")
    if set(disagreements) & {"tax_registered","vat_rate","tax_identity_mismatch"}:
        rate_blockers.append("statutory_conflict")
    if effective.get("tax_registered") is False and issued:
        rate_blockers.append("registration_disagreement")
    evidence["rate_blockers"] = rate_blockers
    if (rate is None and effective.get("tax_registered") is not False and not rate_blockers
            and len(issued)==1):
        candidate, count = next(iter(issued.items()))
        if count >= 2 and float(candidate)>0:
            candidates["vat_rate"] = float(candidate)
    if candidates:
        provenance["suggested_vat_rate"] = {"source":"issued_documents","at":evidence["verified_at"],
            "documents":[s["document_id"] for s in evidence["sources"] if s.get("rates") and s["role"]=="issuer"]}
    # Fill in the review form from agreeing documents. These values stay candidates
    # until an administrator approves them.
    from app.services.prefill import settings as document_settings
    held = rate_blockers + (["currency_conflict"] if "currency_evidence_conflict" in disagreements else [])
    values, support = document_settings(effective,evidence,held,rate=candidates.get("vat_rate"))
    candidates.update(values)
    for key, documents in support.items():
        provenance["suggested_"+key] = {"source":"issued_documents","at":evidence["verified_at"],"documents":documents}
    # Exclude wall-clock evaluation time. Repeated checks of the same evidence
    # must not invalidate a form already under review.
    fields = {}
    for key in ("currency","inventory_tracking","tax_registered","vat_rate","capitalization_threshold"):
        conflict = (key in disagreements or
                    key=="currency" and "currency_evidence_conflict" in disagreements or
                    key in ("tax_registered","vat_rate") and "tax_identity_mismatch" in disagreements)
        status = ("conflict" if conflict else sources.get(key) or
                  ("suggested" if key in candidates else "missing" if key in unresolved else "not_required"))
        fields[key] = dict(status=status, confidence={
            "approved_policy":"approved", "verified_tally":"verified", "suggested":"corroborated"
        }.get(status,"unresolved" if status!="not_required" else "not_applicable"),
            review_required=conflict or key in unresolved or
            (key=="vat_rate" and bool(evidence["different_issuer_rates"] or "registration_disagreement" in rate_blockers)))
    payload = [17,client.tenant_id,client.id,setup.get("company_guid"),getattr(client,"connector_id",None),
               tax_id(client.trn),facts,approved,row.revision if row else 0,
               {k:v for k,v in evidence.items() if k!="verified_at"}]
    version = hashlib.sha256(json.dumps(payload,sort_keys=True,allow_nan=False).encode()).hexdigest()
    return dict(discovery_version=17,fields=fields,evidence_version=version,company_guid=setup.get("company_guid"),revision=row.revision if row else 0,
                policy=approved, suggestions=facts, effective_policy=effective, conflicts=disagreements,
                sources=sources, provenance=provenance, candidates=candidates, unresolved=unresolved,
                rate_evidence=evidence, **policy_diagnostics(client,unresolved,facts))


async def recheck(db,client,documents):
    import asyncio
    from app.services.autonomous_setup import policy_for
    guid = (client.tally_setup or {}).get("company_guid")
    row = await policy_for(db,client,guid) if guid else None
    scoped = [d for d in documents if d.tenant_id==client.tenant_id and d.client_id==client.id
              and d.status!="archived" and d.extracted_data is not None]
    scoped.sort(key=lambda d:d.id)
    scoped.sort(key=lambda d:stamp(d.updated_at) or "",reverse=True)
    evidence = await asyncio.to_thread(summarize, scoped[:200], client.trn, truncated=len(scoped)>200)
    return project(client,row,evidence)
