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


def identity(lines, data, expected):
    """Bind labelled tax numbers in source order, including two adjacent party headers."""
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
        if len(roles[role]) > 1 or (roles[role] and extracted and extracted not in roles[role]):
            return "conflict"
    matched = [k for k,v in roles.items() if expected in v]
    if len(matched) > 1:
        return "conflict"
    if matched:
        other = "buyer_trn" if matched[0] == "issuer" else "vendor_trn"
        if tax_id(data.get(other)) == expected:
            return "conflict"
        return matched[0]
    if roles["issuer"] or roles["buyer"]:
        return None
    # Reuse verified letterhead handling when labels are absent.
    from app.services.party_resolution import resolve_side
    role = resolve_side("\n".join(lines),expected).get("role") if expected.isdigit() else None
    if role in ("issuer","buyer"):
        own, other = ("vendor_trn","buyer_trn") if role == "issuer" else ("buyer_trn","vendor_trn")
        if tax_id(data.get(own)) not in ("",expected) or tax_id(data.get(other)) == expected:
            return "conflict"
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


def observation(data, trn):
    if not isinstance(data,dict) or not usable(data):
        return {"issue":"unverified_source"}
    text = normalized(data["source_text"])
    lines = [" ".join(s.split()) for s in text.splitlines() if s.strip()]
    role = identity(lines,data,trn)
    if role not in ("issuer","buyer"):
        return {"issue":"identity_conflict" if role else "unbound_identity"}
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
    if expected.quantize(quantum,rounding=ROUND_HALF_UP) != tax:
        return {**result,"issue":"tax_conflict"}
    return {**result,"rates":sorted(map(float,rates)), "methods":sorted(sources)}


def stamp(value):
    if not value:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def summarize(documents, trn, *, truncated=False):
    rates, issuer_rates, currencies, issues = Counter(), Counter(), Counter(), Counter()
    from app.services.line_classification import line_kind
    sources, seen = [], set()
    assets = False
    for doc in documents:
        data = doc.extracted_data
        if getattr(doc,"corrections",None) or getattr(doc,"is_handwritten",False):
            issues["reviewed_or_handwritten"] += 1
            continue
        if not isinstance(data,dict) or not usable(data):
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
        if ref and valid_tax_id(vendor):
            keys.add(("invoice",vendor,ref))
        if seen & keys:
            issues["duplicate"] += 1
            continue
        seen.update(keys)
        item = observation(data,trn)
        if item.get("issue"):
            issues[item["issue"]] += 1
        if item.get("currency"):
            currencies[item["currency"]] += 1
        for value in item.get("rates",[]):
            rates[str(value)] += 1
            if item["role"] == "issuer":
                issuer_rates[str(value)] += 1
        if "role" in item:
            sources.append(dict(document_id=str(doc.id),file_name=getattr(doc,"file_name",None),
                                observed_at=stamp(getattr(doc,"updated_at",None)),
                                fingerprint=fingerprint,**item))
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
    if evidence["assets"] and effective.get("capitalization_threshold") is None:
        unresolved.append("capitalization_threshold")
    candidates = {}
    if (rate is None and effective.get("tax_registered") is not False and not disagreements
            and len(issued)==1 and not evidence["multiple_rates"] and not evidence["truncated"]
            and not any(k.endswith("conflict") for k in evidence["issues"])):
        candidate, count = next(iter(issued.items()))
        if count >= 2 and float(candidate)>0:
            candidates["vat_rate"] = float(candidate)
    if candidates:
        provenance["suggested_vat_rate"] = {"source":"issued_documents","at":evidence["verified_at"],
            "documents":[s["document_id"] for s in evidence["sources"] if s.get("rates") and s["role"]=="issuer"]}
    # Exclude wall-clock evaluation time. Repeated checks of the same evidence
    # must not invalidate a form already under review.
    payload = [client.tenant_id,client.id,setup.get("company_guid"),getattr(client,"connector_id",None),
               tax_id(client.trn),facts,approved,row.revision if row else 0,
               {k:v for k,v in evidence.items() if k!="verified_at"}]
    version = hashlib.sha256(json.dumps(payload,sort_keys=True,allow_nan=False).encode()).hexdigest()
    return dict(evidence_version=version,company_guid=setup.get("company_guid"),revision=row.revision if row else 0,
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
