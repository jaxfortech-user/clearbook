"""Conservative company policy suggestions from a bound live Tally export."""
import re
import hashlib
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone
from fastapi import HTTPException
from app.services.currency_names import CODES
from app.core.tally_guard import POLICY_SCALARS

from app.services.master_catalog import TTL, timestamp


POLICY_COMPANY_FIELDS = ["Name", "GUID", "BaseCurrencyName", "IsTrackingOn",
                         "BaseCurrencySymbol", "BaseCurrencyFormalName",
                         "CurrencyName", "VATRegNo", "VATTRN", "TRN", "IsVATEnabled",
                         "VATRegistrationDate", "VATRegDate", "VATRegistrationStatus", "VATRegistrationNumber", "VATStandardRate", *POLICY_SCALARS]

# Tally commonly exports the configured formal currency name rather than its
# ISO code. Only map exact, unambiguous names. A custom or ambiguous name stays
# unresolved and is shown for review.
CURRENCY_NAMES = {
    **CODES,
    "united arab emirates dirham": "AED",
    "united arab emirates dirhams": "AED",
    "uae dirham": "AED",
    "uae dirhams": "AED",
    "emirati dirham": "AED",
    "emirati dirhams": "AED",
    "us dollar": "USD",
    "us dollars": "USD",
    "united states dollar": "USD",
    "united states dollars": "USD",
    "pound sterling": "GBP",
    "british pound": "GBP",
    "british pounds": "GBP",
    "euro": "EUR",
    "euros": "EUR",
    "indian rupee": "INR",
    "indian rupees": "INR",
    "saudi riyal": "SAR",
    "saudi riyals": "SAR",
    "qatari riyal": "QAR",
    "qatari riyals": "QAR",
    "kuwaiti dinar": "KWD",
    "kuwaiti dinars": "KWD",
    "bahraini dinar": "BHD",
    "bahraini dinars": "BHD",
    "omani rial": "OMR",
    "omani rials": "OMR",
    "japanese yen": "JPY",
    "canadian dollar": "CAD",
    "canadian dollars": "CAD",
    "australian dollar": "AUD",
    "australian dollars": "AUD",
    "swiss franc": "CHF",
    "swiss francs": "CHF",
}


def tax_identity_key(trn):
    normalized = tax_id(trn)
    return hashlib.sha256(normalized.encode()).hexdigest() if normalized else None


def tax_id(value):
    return re.sub(r"\s", "", str(value or "")).upper()


def valid_tax_id(value):
    return bool(re.fullmatch(r"[A-Z0-9][A-Z0-9-]{3,30}[A-Z0-9]", value))


def values(node, *keys):
    children = {(child.text or "").strip() for child in node
                if child.tag.rsplit("}", 1)[-1].upper() in keys and (child.text or "").strip()}
    return children | {v.strip() for k,v in node.attrib.items()
                       if k.upper() in keys and v.strip()}


def normalized_symbol(name):
    import unicodedata
    name = unicodedata.normalize("NFKC",name).strip()
    return "" if "?" in name or "\ufffd" in name else name


def currency_codes(names):
    return {code for raw in names if (name := normalized_symbol(raw))
            if (code := (name.upper() if name.upper() in CODES.values()
                         else CURRENCY_NAMES.get(" ".join(name.lower().split()))))}


def registration_date(dates):
    if len(dates) != 1:
        return None
    raw = next(iter(dates))
    if raw.isdigit() and len(raw)!=8:
        return None
    for fmt in ("%Y%m%d", "%Y-%m-%d", "%d-%b-%Y", "%d-%b-%y", "%d %b %Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


def registration_current(dates):
    start = registration_date(dates)
    return start is not None and start <= datetime.now(timezone.utc).date()


def statutory_record(company):
    """Select a single active VAT period. Never pick by XML order."""
    from xml.etree.ElementTree import Element
    records = [n for n in company if n.tag.rsplit("}",1)[-1].upper() in
               ("VATREGISTRATION.LIST","VATREGISTRATIONDETAILS.LIST","VATREGISTRATION")]
    if not records:
        records = [company]
    today = datetime.now(timezone.utc).date()
    active = []
    for record in records:
        starts = values(record,"VATREGISTRATIONDATE","VATREGDATE","VATAPPLICABLEFROM")
        ends = values(record,"VATDEREGISTRATIONDATE","VATREGISTRATIONENDDATE")
        if record is not company:
            starts |= values(record,"REGISTRATIONDATE","APPLICABLEFROM")
            ends |= values(record,"DEREGISTRATIONDATE","APPLICABLETO")
        start, end = registration_date(starts), registration_date(ends)
        if ends and (not end or start and end <= start):
            return None
        if len(records)>1 and not start:
            return None
        if end and end <= today or len(records)>1 and start > today:
            continue
        active.append((record,starts,end))
    if len(active)!=1:
        return None
    record, _, end = active[0]
    if record is not company:
        company_ends = values(company,"VATDEREGISTRATIONDATE","VATREGISTRATIONENDDATE")
        if company_ends:
            company_end = registration_date(company_ends)
            if not company_end or company_end <= today or end and end != company_end:
                return None
            end = company_end
    merged = Element("COMPANY",company.attrib)
    merged.extend(company)
    if record is not company:
        from xml.etree.ElementTree import SubElement
        merged.extend(record)
        for k,v in record.attrib.items():
            SubElement(merged,k).text = v
        for key, aliases in {
            "VATREGNO": ("REGISTRATIONNUMBER",),
            "VATREGISTRATIONSTATUS": ("REGISTRATIONSTATUS",),
            "VATREGISTRATIONDATE": ("REGISTRATIONDATE","APPLICABLEFROM"),
        }.items():
            for value in values(record,*aliases):
                SubElement(merged,key).text = value
    return merged,end


async def discover_facts(gateway, company, client, trace=None):
    from app.services.linked_tally import LinkedPostingError, txt
    facts = tally_facts(company, getattr(client, "trn", None))
    if trace is None:
        trace = {}
    trace["returned_fields"] = sorted(key for key in POLICY_COMPANY_FIELDS
                                      if key not in ("Name","GUID") and values(company,key.upper()))
    trace["statutory_records"] = sum(1 for node in company if node.tag.rsplit("}",1)[-1].upper()
                                     in ("VATREGISTRATION.LIST","VATREGISTRATIONDETAILS.LIST","VATREGISTRATION"))
    trace["currency_lookup"] = "company" if "currency" in facts else "unresolved"
    trace["vat_record"] = ("conflicting" if facts.get("tax_identity_mismatch") else
                           "verified" if "tax_registered" in facts else "incomplete")
    if "currency" in facts or facts.get("currency_evidence_conflict"):
        return facts
    guid = txt(company, "GUID")
    if not guid:
        raise LinkedPostingError("Missing company identity for currency discovery")
    try:
        rows = await gateway.collection("PolicyCurrencies", "Currency",
            ["Name", "FormalName", "OriginalName", "ISOCurrencyCode", "IsBaseCurrency",
             "CurrencyCode", "ISOCode", "IsBase"])
    except LinkedPostingError:
        trace["currency_lookup"] = "unavailable"
        # Unsupported optional master. Never escalate to a complete company export.
        return facts
    identity = await gateway.object("Company", client.tally_company, ["Name", "GUID"])
    if txt(identity, "GUID") != guid:
        raise LinkedPostingError("Company changed during currency discovery")
    symbols = {normalized_symbol(n) for n in values(company,"CURRENCYNAME","BASECURRENCYSYMBOL","BASECURRENCYNAME")
               if normalized_symbol(n)}
    trace["currency_lookup"] = "no_match" if symbols else "unreadable_symbol"
    candidates = []
    trace["currency_records"] = len(rows)
    for row in rows:
        if row.tag.rsplit("}", 1)[-1].upper() != "CURRENCY":
            continue
        names = values(row, "NAME")
        flags = {x.lower() for x in values(row, "ISBASECURRENCY","ISBASE")}
        aliases = {normalized_symbol(n) for n in names | values(row,"ORIGINALNAME")}
        if flags & {"yes","true","1"} or symbols & aliases:
            if flags and not flags <= {"yes","true","1"}:
                return {**facts, "currency_evidence_conflict": True}
            candidates.append(currency_codes(names | values(row, "FORMALNAME", "ORIGINALNAME", "ISOCURRENCYCODE","CURRENCYCODE","ISOCODE")))
    if len(candidates) > 1 or candidates and len(candidates[0]) > 1:
        facts["currency_evidence_conflict"] = True
    elif candidates and candidates[0]:
        facts["currency"] = next(iter(candidates[0]))
        trace["currency_lookup"] = "currency_master"
    return facts


def tally_facts(company, client_trn=None):
    # Read direct company fields only. Missing values and currency symbols do
    # not establish an ISO currency, tax registration or accounting policy.
    def field(name):
        found = values(company,name)
        return next(iter(found)) if len(found)==1 else ""
    facts = {}
    codes = currency_codes(values(company, "BASECURRENCYNAME", "BASECURRENCYFORMALNAME",
                                  "BASECURRENCYSYMBOL", "CURRENCYNAME", "BASECURRENCYCODE",
                                  "BASECURRENCYISOCODE", "CURRENCYFORMALNAME", "BASECURRENCY"))
    for base in company:
        if base.tag.rsplit("}",1)[-1].upper() in ("BASECURRENCY","BASECURRENCY.LIST","BASECURRENCYNAME","CURRENCYNAME"):
            codes.update(currency_codes(values(base,"FORMALNAME","ISOCURRENCYCODE","ISOCODE","CURRENCYCODE")))
    if len(codes) == 1:
        facts["currency"] = next(iter(codes))
    elif codes:
        facts["currency_evidence_conflict"] = True
    tracking = field("ISTRACKINGON").casefold()
    if tracking in ("yes","no","true","false","0","1"):
        facts["inventory_tracking"] = tracking in ("yes","true","1")
    # Registration must be explicit and bound to this client's tax identity.
    # Restrict statutory parsing to direct fields or one explicit company VAT record.
    current = statutory_record(company)
    if current is None:
        return {**facts,"tax_identity_mismatch":True}
    company, expiry = current
    statuses = {s.casefold() for s in values(company,"VATREGISTRATIONSTATUS")}
    statuses.update(s.casefold() for s in values(company,"VATREGISTRATIONTYPE")
                    if s.casefold() in ("registered","unregistered","not registered"))
    if "unregistered" in statuses:
        statuses.discard("unregistered")
        statuses.add("not registered")
    status = next(iter(statuses),"")
    numbers = {tax_id(v) for v in values(company, "VATREGISTRATIONNUMBER", "VATREGISTRATIONNO", "VATREGNO", "VATTRN", "TRN")}
    number = next(iter(numbers), "")
    expected = tax_id(client_trn)
    dates = values(company, "VATREGISTRATIONDATE", "VATREGDATE", "VATAPPLICABLEFROM")
    enabled = field("ISVATENABLED").lower()
    if (len(numbers) > 1 or number and expected and number != expected
            or status == "not registered" and (number or dates)
            or len(statuses) > 1
            or len(values(company, "ISVATENABLED")) > 1
            or len(values(company, "VATSTANDARDRATE")) > 1
            or len(dates)>1
            or (status == "registered" and dates and not registration_current(dates))
            or enabled in ("no","false","0") and (number or status == "registered")):
        facts["tax_identity_mismatch"] = True
    elif (valid_tax_id(number) and (not dates or registration_current(dates))
          and (status == "registered" or (not status and enabled in ("yes","true","1") and dates and expected == number))):
        facts["tax_registered"] = True
        if expiry:
            facts["registration_until"] = expiry.isoformat()
    elif status == "not registered" and not number:
        # A missing number alone cannot establish non-registration.
        facts["tax_registered"] = False
    if facts.get("tax_registered") is True:
        rate = field("VATSTANDARDRATE").removesuffix("%").strip()
        if re.fullmatch(r"\d{1,3},\d{1,3}",rate):
            rate = rate.replace(",",".")
        if not re.fullmatch(r"\d{1,3}(?:\.\d{1,6})?",rate):
            return facts
        try:
            value = Decimal(rate)
            if value.is_finite() and 0 <= value <= 100:
                facts["vat_rate"] = float(value)
        except InvalidOperation:
            pass
    return facts


def suggestions(client, now=None):
    setup = client.tally_setup or {}
    catalog = setup.get("catalog") or {}
    stamp = timestamp(catalog.get("synced_at"))
    now = now or datetime.now(timezone.utc)
    if (not setup.get("company_guid") or catalog.get("company_guid") != setup["company_guid"]
            or catalog.get("company") != client.tally_company
            or catalog.get("connector_id") != getattr(client, "connector_id", None)
            or setup.get("refresh_requested") or not stamp or not now-TTL < stamp <= now):
        return {}
    facts = catalog.get("policy_facts") or {}
    if catalog.get("policy_tax_identity") != tax_identity_key(getattr(client, "trn", None)):
        facts = {k: v for k, v in facts.items() if k not in ("tax_registered", "vat_rate", "tax_identity_mismatch", "registration_until")}
    result = {}
    if facts.get("currency_evidence_conflict") is True:
        result["currency_evidence_conflict"] = True
    if isinstance(facts.get("currency"), str) and facts["currency"] in CODES.values():
        result["currency"] = facts["currency"]
    if type(facts.get("inventory_tracking")) is bool:
        result["inventory_tracking"] = facts["inventory_tracking"]
    until = facts.get("registration_until")
    expired = until is not None and (not isinstance(until,str) or not registration_date({until})
                                     or registration_date({until}) <= now.date())
    if expired:
        result["tax_identity_mismatch"] = True
    elif type(facts.get("tax_registered")) is bool:
        result["tax_registered"] = facts["tax_registered"]
    rate = facts.get("vat_rate")
    if result.get("tax_registered") is True and type(rate) in (int, float) and 0 <= rate <= 100:
        result["vat_rate"] = rate
    if facts.get("tax_identity_mismatch") is True:
        result["tax_identity_mismatch"] = True
    return result


def effective_policy(approved, facts):
    """Approved values retain precedence; live disagreements must be reviewed."""
    result = {**{k:v for k,v in facts.items() if k in ("currency","inventory_tracking","tax_registered","vat_rate")},
              **{k:v for k,v in (approved or {}).items() if v is not None}}
    if result.get("tax_registered") is False:
        result.pop("vat_rate",None)
    return result


def inline_rates(data, client_trn):
    """Return printed VAT rates as corroboration only, never as a standard rate."""
    from app.services.source_decisions import usable
    trn = tax_id(client_trn)
    if not isinstance(data, dict) or not valid_tax_id(trn) or not usable(data):
        return []
    import unicodedata
    text = unicodedata.normalize("NFKC", data["source_text"]).replace("\u066a", "%").replace("\u066b", ".")
    if not re.search(r"(?<![A-Za-z0-9-])" + r"[ \t]*".join(map(re.escape, trn)) + r"(?![A-Za-z0-9-])", text, re.I):
        return []
    rates = set()
    label = r"(?:\bVAT\b|\bvalue\s+added\s+tax\b|\u0636\u0631\u064a\u0628\u0629\s+\u0627\u0644\u0642\u064a\u0645\u0629\s+\u0627\u0644\u0645\u0636\u0627\u0641\u0629)"
    percent = r"(?<![\d.,-])(\d{1,3}(?:[.,]\d{1,3})?)\s*%"
    for pattern in (label + r"\s*(?:rate\s*)?(?:at\s+|[:(@]\s*)?" + percent,
                    percent + r"[ \t]+" + label + r"(?!\s*\d)"):
        for match in re.finditer(pattern, text, re.I):
            value = Decimal(match[1].replace(",", "."))
            if 0 <= value <= 100:
                rates.add(float(value))
    return sorted(rates)


def document_rates(data, client_trn):
    from app.services.policy_evidence import observation, document_scope
    if isinstance(data,dict) and document_scope(data) != "tax":
        return []
    if isinstance(data, dict) and ("vat_rate" in data or "subtotal" in data or "policy_vat_cells" in data):
        return observation(data,client_trn).get("rates",[])
    return inline_rates(data,client_trn) or observation(data,client_trn).get("rates",[])


async def rate_evidence(db, client):
    import asyncio
    from sqlalchemy import select
    from app.models.document import Document
    from app.services.policy_evidence import summarize
    rows = (await db.execute(select(Document.id, Document.file_name, Document.document_type, Document.extracted_data, Document.updated_at,
        Document.content_hash, Document.shared_source_hash, Document.source_document_id,
        Document.corrections, Document.is_handwritten).where(
        Document.tenant_id == client.tenant_id, Document.client_id == client.id,
        Document.status != "archived", Document.extracted_data.is_not(None))
        .order_by(Document.updated_at.desc(), Document.id).limit(201))).all()
    return await asyncio.to_thread(summarize, rows[:200], client.trn, truncated=len(rows)>200)


def policy_diagnostics(client, unresolved, facts):
    setup = client.tally_setup or {}
    catalog = setup.get("catalog") or {}
    history = {}
    trace = {}
    if (setup.get("company_guid") and setup["company_guid"] == catalog.get("company_guid")
            and catalog.get("company") == client.tally_company
            and catalog.get("connector_id") == getattr(client, "connector_id", None)):
        trace = dict(catalog.get("policy_trace") or {})
        trace["synced_at"] = catalog.get("synced_at")
        if catalog.get("policy_tax_identity") != tax_identity_key(getattr(client,"trn",None)):
            trace.pop("vat_record",None)
        for key in unresolved:
            if key in ("tax_registered", "vat_rate") and catalog.get("policy_tax_identity") != tax_identity_key(client.trn):
                continue
            if key in (catalog.get("policy_facts") or {}):
                history[key] = {"value": catalog["policy_facts"][key], "at": catalog.get("synced_at")}
            elif key in (catalog.get("last_policy_facts") or {}):
                history[key] = catalog["last_policy_facts"][key]
    reasons = {
        "currency": "Conflicting currency records." if facts.get("currency_evidence_conflict") else
                    "No unambiguous base currency code or matching currency master.",
        "inventory_tracking": "No current inventory setting was verified.",
        "tax_registered": "Conflicting company tax records." if facts.get("tax_identity_mismatch") else
                          "No current registration status or matching dated VAT record.",
        "vat_rate": "No approved or verified standard rate. Invoice rates only corroborate policy.",
        "capitalization_threshold": "Use approved company policy when asset classification requires it.",
    }
    if trace.get("currency_lookup") == "unavailable":
        reasons["currency"] = "Tally did not return a usable currency master list."
    if trace.get("currency_lookup") == "unreadable_symbol" and not facts.get("currency_evidence_conflict"):
        reasons["currency"] = "Tally returned no readable base symbol and no uniquely marked base currency."
    return {"reasons": {key: reasons[key] for key in unresolved}, "previous": history, "tally_trace":trace}


def conflicts(policy, facts):
    return [key for key, value in facts.items()
            if key in ("tax_identity_mismatch", "currency_evidence_conflict")
            or key in ("tax_registered","currency","inventory_tracking","vat_rate")
            and policy.get(key) is not None and policy[key] != value]


async def check_live_policy(client, policy):
    """Check identity and explicit Tally facts before an authorized write."""
    from datetime import date
    from app.services.linked_tally import TallyGateway, txt
    gateway = TallyGateway(client, client.tally_company, date.today(), date.today())
    company = await gateway.object("Company", client.tally_company, POLICY_COMPANY_FIELDS)
    if txt(company, "GUID") != (client.tally_setup or {}).get("company_guid"):
        raise HTTPException(409, "The connected Tally company changed.")
    if conflicts(policy, await discover_facts(gateway, company, client)):
        raise HTTPException(409, "Tally settings conflict with the approved company policy. Review the policy.")
