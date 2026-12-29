"""Source-backed field checks. Scores express evidence strength, not probabilities."""
import hashlib
import re
import unicodedata
from datetime import date
from decimal import Decimal, InvalidOperation
from io import BytesIO
from pathlib import Path
from pydantic import BaseModel, Field, ConfigDict


class ExtractedDocument(BaseModel):
    """Stable shared fields alongside document-specific logistics and banking extensions."""
    model_config = ConfigDict(extra="allow", coerce_numbers_to_str=True)
    document_type: str | None = None
    document_number: str | None = None
    document_date: str | None = None
    vendor_name: str | None = None
    buyer_name: str | None = None
    vendor_trn: str | None = None
    buyer_trn: str | None = None
    buyer_gstin: str | None = None
    vendor_gstin: str | None = None
    currency: str | None = None
    line_items: list[dict] | None = None
    is_handwritten: bool | None = None
    mixed_writing: bool | None = None
    multiple_invoices: bool | None = None
    language: str | None = None
    uncertain_fields: list[str] | None = None


class Evidence(BaseModel):
    page: int
    text: str
    box: list[float] = Field(default_factory=list)
    confidence: float = 100


class FieldCheck(BaseModel):
    field: str
    value: str = ""
    strength: int
    evidence: Evidence | None = None
    reason: str = ""
    corrected: bool = False


class Assessment(BaseModel):
    version: int = 1
    kind: str
    profile: dict
    fields: list[FieldCheck]
    issues: list[str]
    blocked: bool
    memory: dict = Field(default_factory=dict)


def normal(value):
    text = unicodedata.normalize("NFKC", str(value)).casefold()
    text = "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in text)
    return " ".join(text.translate(str.maketrans({"\u066b": ".", "\u066c": ",", "\u200f": "", "\u200e": ""})).split())


def enhance(path):
    from PIL import Image, ImageOps, ImageStat
    with Image.open(path) as original:
        if original.width * original.height > 24000000 or getattr(original,"n_frames",1) != 1:
            raise ValueError("Submit one still image under 24 megapixels or a PDF")
        original.thumbnail((2800, 2800))
        image = ImageOps.exif_transpose(original).convert("RGB")
        if "A" in original.getbands() or "transparency" in original.info:
            rgba = ImageOps.exif_transpose(original).convert("RGBA")
            image.paste("white", (0, 0, *image.size), ImageOps.invert(rgba.getchannel("A")))
        spread = ImageStat.Stat(image.convert("L")).stddev[0]
        out = BytesIO()
        image = ImageOps.autocontrast(image, preserve_tone=True)
        # Estimate slight page skew from horizontal text projections on a thumbnail.
        # Preserve the entire frame and leave ambiguous or blank images alone.
        angle = 0
        if spread >= 12:
            sample = image.convert("L")
            sample.thumbnail((500,500))
            def projection(degrees):
                strip = sample.rotate(degrees, fillcolor=255).resize((1,sample.height), Image.Resampling.BOX)
                return ImageStat.Stat(strip).var[0]
            angles = {a:projection(a) for a in range(-4,5)}
            best = max(angles, key=angles.get)
            if best and angles[best] > angles[0]*1.35:
                angle = best
                image = image.rotate(angle, Image.Resampling.BICUBIC, expand=True, fillcolor="white")
        image.save(out, format="PNG")
        return out.getvalue(), {"size": list(image.size), "deskew_degrees": angle, "low_contrast": spread < 12,
                                "low_resolution": max(image.size) < 600}


def inspect_source(path):
    if Path(path).suffix.lower() != ".pdf":
        return {"format": "image", "pages": 1}, []
    import pymupdf as fitz
    rows, readable, shape = [], 0, []
    with fitz.open(path) as pdf:
        if len(pdf) > 80:
            raise ValueError("Split documents over 80 pages")
        images = False
        for n, page in enumerate(pdf, 1):
            images |= bool(page.get_images())
            groups = {}
            for x, y, r, b, word, block, line, *_ in page.get_text("words"):
                groups.setdefault((block, line), []).append((x, y, r, b, word))
            readable += int(sum(len(g) for g in groups.values()) >= 6)
            for words in groups.values():
                rect = fitz.Rect(min(w[0] for w in words), min(w[1] for w in words),
                                 max(w[2] for w in words), max(w[3] for w in words)) * page.rotation_matrix
                box = [round(v, 4) for v in (rect.x0/page.rect.width, rect.y0/page.rect.height,
                                           rect.width/page.rect.width, rect.height/page.rect.height)]
                text = " ".join(w[4] for w in words)
                shape.append((n, round(box[0], 2), round(box[1], 2), re.sub(r"\d+", "#", normal(text))))
                rows.append(dict(page=n, box=box, text=text[:500]))
                if len(rows) > 12000:
                    raise ValueError("Too many text lines for safe verification")
        return dict(format="digital" if readable == len(pdf) else "mixed" if readable else "scan",
                    pages=len(pdf), images=images,
                    layout=hashlib.sha256(repr(shape).encode()).hexdigest()), rows


def number(v):
    try:
        d = Decimal(normal(v))
        if d.is_finite() and abs(d) < Decimal("1e16") and d.as_tuple().exponent >= -10:
            return d
    except (InvalidOperation, ValueError):
        pass
    return None


def wrapped_descriptions(data, rows=None):
    """Join adjacent printed cells only when the next two numbers identify this row."""
    from app.services.source_decisions import usable, amount, TABLE_MONEY
    coverage = data.get("source_text_coverage") or {}
    ocr = (data.get("source_text_method") == "textract" and rows and coverage.get("complete")
           and coverage.get("total_pages") and usable({**data, "source_text_method":"pdf_text"}))
    if not (usable(data) or ocr) or data.get("document_type") not in {
            "purchase_invoice","sales_invoice","credit_note","debit_note","tax_invoice"}:
        return {}
    if not rows:
        rows = [{"text":s} for s in data["source_text"].splitlines()[:12000]]
    seen = {}
    for i in range(2,len(rows)-1):
        qty, price = (str(r["text"]).strip() for r in rows[i:i+2])
        if not all(TABLE_MONEY.fullmatch(s) for s in (qty,price)) or amount(qty)<=0:
            continue
        for width in (2,3):
            if i < width:
                continue
            block = rows[i-width:i+2]
            if ocr and any(not r.get("page") or not isinstance(r.get("confidence"), (int,float))
                           or not 95 <= r["confidence"] <= 100 for r in block):
                continue
            if len({r.get("page") for r in block}) != 1 or any(not str(r["text"]).strip() for r in block):
                continue
            quote = " ".join(r["text"].strip() for r in block[:-2])
            if len(quote)>256:
                continue
            key = (normal(quote),amount(qty),amount(price))
            seen[key] = None if key in seen else dict(text=quote,page=block[0].get("page") or 0,
                confidence=min(int(r.get("confidence",100)) for r in block))
    matches = {}
    for i, line in enumerate((data.get("line_items") or [])[:500] if isinstance(data.get("line_items"),list) else []):
        if not isinstance(line,dict):
            continue
        found = seen.get((normal(line.get("description") or ""),amount(line.get("quantity")),amount(line.get("unit_price"))))
        if found:
            matches[f"line_items.{i}.description"] = found
    return matches


def wrapped_unit_checks(data, wrapped, checks):
    known = {r.field if isinstance(r, FieldCheck) else r.get("field") for r in checks}
    for path, evidence in wrapped.items():
        prefix = path.rsplit(".", 1)[0]
        field = prefix + ".unit"
        item = data["line_items"][int(prefix.split(".")[1])]
        unit = item.get("unit") or item.get("per")
        if (field in known or field in (data.get("uncertain_fields") or [])
                or path in (data.get("uncertain_fields") or []) or not isinstance(unit, str)
                or not normal(unit) or evidence["confidence"] < 85):
            continue
        cells = [normal(cell) for cell in evidence["text"].split("/")[1:]]
        if cells.count(normal(unit)) == 1:
            yield FieldCheck(field=field, value=unit, evidence=evidence, strength=evidence["confidence"])


def order_calculations(data, profile):
    """Prove a quantity/rate-only order table against its printed net total."""
    if data.get("document_type") != "purchase_order" or data.get("source_text_method") != "pdf_text":
        return {}
    from app.services.source_decisions import usable
    lines = data.get("line_items")
    if (not usable(data) or not isinstance(lines, list) or not lines or len(lines) > 500
            or profile.get("format") in ("mixed", "scan") or profile.get("pages", 1) != 1
            or profile.get("low_contrast") or profile.get("low_resolution")
            or data.get("uncertain_fields") or number(data.get("discount_amount") or 0) != 0):
        return {}
    scores = data.get("confidence_scores")
    if isinstance(scores, dict):
        for field, value in scores.items():
            if str(field).startswith(("line_items", "currency", "total_amount", "subtotal")):
                score = number(value)
                if score is None or (score / 100 if score > 1 else score) < Decimal(".85"):
                    return {}
    text = normal(data.get("source_text") or "")
    currency = normal(data.get("currency") or "")
    if (not re.fullmatch("[a-z]{3}", currency) or not re.search(r"\bpurchase order\b", text)
            or re.search(r"\b(?:discount|freight|shipping fee|surcharge|rebate)\b", text)):
        return {}
    header = list(re.finditer(r"\b(?:item|description|product) (?:qty|quantity) (?:rate|unit price) ([a-z]{3})\b", text))
    money = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
    total = list(re.finditer(r"\border (?:value|total)[: ]+([a-z]{3}) (" + money +
                             r") (?:before|excluding) (?:vat|tax|gst)\b", text))
    if len(header) != 1 or len(total) != 1 or not header[0].group(1) == currency == total[0].group(1):
        return {}
    net = number(total[0].group(2).replace(",", ""))
    if not net or any(data.get(k) is not None and number(data[k]) != net for k in ("subtotal", "total_amount")):
        return {}
    body = text[header[0].end():total[0].start()].strip()
    proofs, seen, running = {}, set(), Decimal(0)
    for i, line in enumerate(lines):
        if not isinstance(line, dict):
            return {}
        label = normal(line.get("description") or "")
        if not label or len(label)>256 or label in seen or number(line.get("discount_amount") or 0) != 0:
            return {}
        seen.add(label)
        match = re.match(re.escape(label) + rf" ({money}) ({money})(?= |$)", body)
        if not match:
            return {}
        qty, rate = (number(v.replace(",", "")) for v in match.groups())
        if (not qty or not rate or qty != number(line.get("quantity"))
                or rate != number(line.get("unit_price")) or qty * rate != number(line.get("amount"))):
            return {}
        running += qty * rate
        body = body[match.end():].strip()
        proofs[f"line_items.{i}.amount"] = dict(page=1, confidence=95,
            text=f"Calculated from {match.group(0)} · {qty} × {rate} = {qty * rate} {currency.upper()} · {total[0].group(0)}")
    if running != net or body and not re.fullmatch(r"deliver to [\w &/-]{1,100}\.?", body):
        return {}
    return proofs


def no_discount(data, field, value):
    """A zero discount is an absence, not a printed number. Accept it only if the sums need no discount."""
    if number(value) != 0:
        return False
    if field == "discount_amount":
        total, net = number(data.get("total_amount")), number(data.get("subtotal"))
        taxes = [number(data.get(k) or 0) for k in ("vat_amount", "gst_amount")]
        return None not in (total, net, *taxes) and abs(net+sum(taxes)-total) <= Decimal(".01")
    match = re.fullmatch(r"line_items\.(\d+)\.discount_amount", field)
    lines = data.get("line_items")
    if not match or not isinstance(lines, list) or int(match[1]) >= len(lines) or not isinstance(lines[int(match[1])], dict):
        return False
    q, price, amount = (number(lines[int(match[1])].get(k)) for k in ("quantity", "unit_price", "amount"))
    return None not in (q, price, amount) and abs(q*price-amount) <= Decimal(".01")


def clear_zero_discounts(data):
    previous = data.get("intelligence") or {}
    clear = {r["field"] for r in previous.get("fields", []) if isinstance(r, dict) and r.get("field")
             and r.get("reason") == "No exact source match" and not r.get("corrected")
             and no_discount(data, r["field"], r.get("value"))}
    if not clear:
        return data
    return {**data, "intelligence": {**previous,
        "fields": [r for r in previous["fields"] if not (isinstance(r, dict) and r.get("field") in clear)],
        "issues": [s for s in previous.get("issues", []) if s not in {f"{k}: No exact source match" for k in clear}]}}


def repair_wrapped_fields(data):
    """Refresh only missing literal matches. Preserve corrections and unrelated exceptions."""
    data = clear_zero_discounts(data)
    previous = data.get("intelligence") or {}
    missing = {r.get("field") for r in previous.get("fields",[]) if isinstance(r,dict)
               and r.get("reason")=="No exact source match" and not r.get("corrected")}
    if not missing and not any(isinstance(r, dict) and r.get("unit") for r in data.get("line_items") or []):
        return data
    wrapped = wrapped_descriptions(data)
    hits = {k:v for k,v in wrapped.items() if k in missing and
            k not in (data.get("uncertain_fields") or []) and v["confidence"]>=85}
    for row in previous.get("fields", []):
        path = row["field"]
        if path in hits and normal(row.get("value")) != normal(hits[path]["text"]):
            hits.pop(path)
    calculated = order_calculations(data, previous.get("profile") or {})
    for row in previous.get("fields", []):
        path = row["field"]
        if path in missing and path in calculated and not row.get("corrected") and number(
                row.get("value")) == number(data["line_items"][int(path.split(".")[1])]["amount"]):
            hits[path] = calculated[path]
    eligible = {r["field"]:wrapped[r["field"]] for r in previous.get("fields", [])
                if r.get("field") in wrapped and not r.get("corrected") and
                (r["field"] in hits or (r.get("strength") or 0)>=85)}
    units = list(wrapped_unit_checks(data, eligible, previous.get("fields", [])))
    if not hits and not units:
        return data
    fields = [{**r,"evidence":hits[r["field"]],"strength":hits[r["field"]]["confidence"],"reason":""}
              if r["field"] in hits else r for r in previous["fields"]]
    issues = [s for s in previous.get("issues",[]) if s not in {f"{k}: No exact source match" for k in hits}]
    return {**data,"intelligence":{**previous,"fields":fields+[u.model_dump() for u in units],"issues":issues}}


def assess(data, profile, rows, memory=None):
    kind = data.get("document_type") or "other"
    invoice = kind in ("purchase_invoice", "sales_invoice", "credit_note", "debit_note")
    text = data.get("source_text") or ""
    profile = {**profile, "scripts": [name for name, pat in (
        ("Latin", "[a-zA-Z]"), ("Arabic", "[\u0600-\u06ff]"), ("Devanagari", "[\u0900-\u097f]"))
        if re.search(pat, text)], "language": str(data.get("language") or "unknown")[:60],
        "writing": "mixed" if data.get("mixed_writing") else "handwriting" if data.get("is_handwritten") else "print"}
    checks, issues = [], []
    if not rows:
        rows = [dict(page=0, text=line[:500]) for line in text.splitlines()[:12000]]
    indexed = [(normal(row["text"]), row) for row in rows]
    wrapped = wrapped_descriptions(data, rows)
    words = {}
    for line, row in indexed:
        for token in set(line.split()):
            words.setdefault(token, []).append((line,row))
    amounts = {}
    for line, row in indexed:
        for match in re.finditer(r"(?<![\w.,+-])[-+]?\d+(?:,\d{2,3})*(?:\.\d+)?(?!\w|[.,]\d)", line):
            value = number(match.group().replace(",", ""))
            if value is not None:
                amounts.setdefault(value, row)
    corrected = set(data.get("corrected_fields") or [])
    uncertain = {str(k) for k in (data.get("uncertain_fields") or [])}
    scores = data.get("confidence_scores")
    if isinstance(scores, dict):
        for field, raw in scores.items():
            score = number(raw)
            if data.get(field) is not None and (score is None or (score/100 if score>1 else score) < Decimal(".85")):
                uncertain.add(field)
    if profile.get("low_contrast") or profile.get("low_resolution"):
        issues.append("Poor image quality. Compare the original or request a clearer scan.")
    if profile["writing"] != "print":
        issues.append("Check handwritten entries against the original.")
    if profile.get("format") == "mixed":
        issues.append("Check both printed and scanned pages.")
    refs = set(re.findall(r"(?im)^\s*(?:tax\s+)?invoice\s*(?:no\.?|number|#)\s*[:#-]?\s*([\w/-]*\d[\w/-]*)", normal(text) if "\n" not in text else "\n".join(normal(t) for t in text.splitlines())))
    blocked = bool(data.get("multiple_invoices")) or (invoice and len(refs) > 1)
    if blocked:
        issues.append("Multiple invoice references detected. Check and split separate invoices before posting.")
    calculated = order_calculations(data, profile)
    def check(field, value, numeric=False, reason=""):
        found = None
        if value is not None and str(value).strip():
            key = normal(value)
            forms = [key]
            if field == "document_date":
                try:
                    dt = date.fromisoformat(key)
                    forms += [dt.strftime(f) for f in ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d %b %Y", "%d %B %Y")]
                    # Printed month names often use an unpadded day.
                    # Construct this explicitly for Windows strftime support.
                    forms += [f"{dt.day} {dt.strftime(month)} {dt.year}"
                              for month in ("%b", "%B")]
                except ValueError:
                    reason = "Invalid date"
            if numeric:
                found = calculated.get(field) or amounts.get(number(value))
            elif len(key) <= 256:
                pattern = re.compile(r"(?<!\w)(?:"+"|".join(re.escape(x.casefold()) for x in forms)+r")(?!\w)")
                candidates = indexed
                if len(forms)==1 and len(key.split())>=3:
                    candidates = words.get(key.split()[1], [])
                found = next((row for line, row in candidates if pattern.search(line)), None)
                if not found:
                    found = wrapped.get(field)
            if field.endswith("_trn") and not re.fullmatch(r"\d{15}", key):
                reason = "Check tax number"
            if field.endswith("_gstin") and not re.fullmatch(r"\d{2}[a-z]{5}\d{4}[a-z][a-z0-9]z[a-z0-9]", key):
                reason = "Check GSTIN"
            if field == "currency" and not re.fullmatch("[a-z]{3}", key):
                reason = "Check currency"
            if not found:
                reason = reason or "No exact source match"
        else:
            reason = "Missing value"
        if field in uncertain or (found and found.get("confidence", 100) < 85):
            reason = reason or "Unclear reading"
        if reason:
            issues.append(f"{field}: {reason}")
        checks.append(FieldCheck(field=field, value=str(value if value is not None else "")[:256], evidence=found, strength=0 if not found else
            min(60 if reason else 100, int(found.get("confidence", 100))),
            reason=reason, corrected=field in corrected or field.replace("document_", "invoice_") in corrected))
    for field in ("document_number", "document_date", "vendor_name", "buyer_name", "vendor_trn",
                  "buyer_trn", "vendor_gstin", "buyer_gstin", "currency", "subtotal", "discount_amount",
                  "vat_amount", "gst_amount", "cgst_amount", "sgst_amount", "igst_amount", "total_amount"):
        value = data.get(field)
        if not value and field.startswith("document_"):
            value = data.get(field.replace("document_", "invoice_"))
        if value is not None or (invoice and field in ("document_number", "document_date", "currency", "total_amount", "buyer_name" if kind == "sales_invoice" else "vendor_name")):
            if not no_discount(data, field, value):
                check(field, value, field.endswith("_amount") or field == "subtotal")
    # Record corroboration separately from required posting checks. A missing
    # optional account or logistics reference does not block unrelated fields.
    def corroborate(field, value):
        if not isinstance(value, str) or not value.strip() or len(value)>256:
            return
        pattern = re.compile(r"(?<!\w)" + re.escape(normal(value)) + r"(?!\w)")
        matches = [row for line,row in indexed if pattern.search(line)]
        if len(matches)==1:
            found=matches[0]
            checks.append(FieldCheck(field=field,value=value,evidence=found,
                                     strength=min(60 if field in uncertain else 100,int(found.get("confidence",100)))))
    for field in ("bank_account","bank_name","account_number","payment_reference","purchase_order_number",
                  "reference_invoice_number","related_invoice_number","settles_invoice_number",
                  "delivery_note_number","receipt_note_number"):
        corroborate(field,data.get(field))
    for i,entry in enumerate(data.get("journal_entries") or []):
        if isinstance(entry,dict):
            corroborate(f"journal_entries.{i}.ledger_name",entry.get("ledger_name"))
    lines = data.get("line_items") or []
    if not isinstance(lines, list) or len(lines) > 500:
        issues.append("Check the complete item table.")
        lines = lines[:500] if isinstance(lines, list) else []
    total, net, tax, gst, discount = [number(data.get(k)) for k in ("total_amount", "subtotal", "vat_amount", "gst_amount", "discount_amount")]
    parts = [number(data.get(k)) for k in ("cgst_amount", "sgst_amount", "igst_amount")]
    if any(v is not None for v in parts):
        components = sum(v or 0 for v in parts)
        if gst is None:
            gst = components
        elif abs(gst-components) > Decimal(".01"):
            issues.append("GST components do not reconcile to the stated tax.")
        if parts[2] and (parts[0] or parts[1]):
            issues.append("Check mixed integrated and local GST amounts.")
    if invoice and net is not None and total is not None:
        if abs(net + (tax or 0) + (gst or 0) - (discount or 0) - total) > Decimal(".01"):
            issues.append("Subtotal, discount and tax do not reconcile to total.")
        rate = number(data.get("vat_rate"))
        source_lines = data.get('line_items') or []
        line_rates = [number(row.get('vat_rate')) for row in source_lines if isinstance(row, dict)]
        if len(line_rates) == len(source_lines) and source_lines and all(r is not None for r in line_rates):
            from app.services.bookkeeping_policy import invoice_amounts
            try:
                prepared = invoice_amounts(data)
                expected_tax = sum(number(row.get('amount'))*r/100 for row,r in zip(prepared['line_items'],line_rates))
                if tax is not None and abs(expected_tax-tax) > min(Decimal('.10'),Decimal('.01')*len(line_rates)):
                    issues.append('Check taxable base and VAT rate.')
            except (ValueError, TypeError):
                issues.append('Check taxable base and VAT rate.')
        elif tax is not None and rate is not None and abs((net-(discount or 0))*rate/100-tax) > Decimal(".01"):
            issues.append("Check taxable base and VAT rate.")
    sums = []
    for i, item in enumerate(lines):
        if not isinstance(item, dict):
            issues.append("Invalid table row")
            continue
        q, price, amount, disc = [number(item.get(k)) for k in ("quantity", "unit_price", "amount", "discount_amount")]
        if amount is not None:
            sums.append(amount)
        if None not in (q, price, amount) and abs(q*price-(disc or 0)-amount) > Decimal(".01"):
            rate = number(item.get('vat_rate'))
            gross_match = (rate is not None and rate > 0 and not disc and
                           abs(q*price-amount*(1+rate/100)) <= Decimal('.01'))
            if not gross_match:
                issues.append(f"Line {i+1}: quantity, price and discount do not reconcile.")
        for k in ("unit","item_code","sku"):
            value = item.get(k)
            if isinstance(value,str) and value.strip() and item.get("description"):
                pattern = re.compile(r"(?<!\w)" + re.escape(normal(value)) + r"(?!\w)")
                hits = [row for line,row in indexed if normal(item["description"]) in line and pattern.search(line)]
                if len(hits)==1:
                    path=f"line_items.{i}.{k}"
                    checks.append(FieldCheck(field=path, value=value, evidence=hits[0],
                        strength=min(60 if path in uncertain else 100,int(hits[0].get("confidence",100)))))
        for k in ("description", "quantity", "unit_price", "discount_amount", "amount"):
            if item.get(k) is not None and not no_discount(data, f"line_items.{i}.{k}", item[k]):
                check(f"line_items.{i}.{k}", item[k], k != "description")
    checks.extend(wrapped_unit_checks(data, wrapped, checks))
    if invoice and lines and net is not None and (len(sums)!=len(lines) or abs(sum(sums)-net)>Decimal(".01")):
        issues.append("Check line totals against subtotal.")
    if invoice and data.get("invoice_subtype")=="item_invoice" and (not lines or any(
            not isinstance(row,dict) or any(row.get(k) in (None,"") for k in ("quantity","unit_price","description","amount"))
            for row in lines)):
        issues.append("Missing inventory lines, descriptions, quantities or prices.")
    if invoice and data.get("vendor_trn") and normal(data["vendor_trn"])==normal(data.get("buyer_trn")):
        issues.append("Supplier and buyer have the same tax number.")
    for k in sorted(uncertain - {c.field for c in checks}):
        issues.append(f"Check unclear field {k[:100]}")
    return Assessment(kind=kind, profile=profile, fields=checks, issues=issues,
                      blocked=blocked, memory=memory or {}).model_dump()
