"""Conservative company policy suggestions from a bound live Tally export."""
import re
import hashlib
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone
from fastapi import HTTPException
from app.services.currency_names import CODES

from app.services.master_catalog import TTL, timestamp


POLICY_COMPANY_FIELDS = ["Name", "GUID", "BaseCurrencyName", "IsTrackingOn",
                         "BaseCurrencySymbol", "BaseCurrencyFormalName",
                         "CurrencyName", "VATRegNo", "VATTRN", "TRN", "IsVATEnabled",
                         "VATRegistrationDate", "VATRegDate", "VATRegistrationStatus", "VATRegistrationNumber", "VATStandardRate"]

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
    return {(child.text or "").strip() for child in node
            if child.tag.rsplit("}", 1)[-1].upper() in keys and (child.text or "").strip()}


def currency_codes(names):
    return {code for name in names
            if (code := (name.upper() if name.upper() in CODES.values()
                         else CURRENCY_NAMES.get(" ".join(name.lower().split()))))}


def registration_current(dates):
    if len(dates) != 1:
        return False
    for fmt in ("%Y%m%d", "%Y-%m-%d", "%d-%b-%Y"):
        try:
            return datetime.strptime(next(iter(dates)), fmt).date() <= datetime.now(timezone.utc).date()
        except ValueError:
            continue
    return False


async def discover_facts(gateway, company, client):
    from app.services.linked_tally import LinkedPostingError, txt
    facts = tally_facts(company, getattr(client, "trn", None))
    if "currency" in facts or facts.get("currency_evidence_conflict"):
        return facts
    guid = txt(company, "GUID")
    if not guid:
        raise LinkedPostingError("Missing company identity for currency discovery")
    try:
        rows = await gateway.collection("PolicyCurrencies", "Currency",
            ["Name", "FormalName", "OriginalName", "ISOCurrencyCode", "IsBaseCurrency"])
    except LinkedPostingError:
        # Unsupported optional master. Never escalate to a complete company export.
        return facts
    identity = await gateway.object("Company", client.tally_company, ["Name", "GUID"])
    if txt(identity, "GUID") != guid:
        raise LinkedPostingError("Company changed during currency discovery")
    symbols = values(company, "CURRENCYNAME", "BASECURRENCYSYMBOL", "BASECURRENCYNAME") - {"?", "\ufffd"}
    candidates = []
    for row in rows:
        if row.tag.rsplit("}", 1)[-1].upper() != "CURRENCY":
            continue
        names = values(row, "NAME") | {(row.get("NAME") or "").strip()}
        flags = {x.lower() for x in values(row, "ISBASECURRENCY")}
        if "yes" in flags or symbols & names:
            if flags and flags != {"yes"}:
                return {**facts, "currency_evidence_conflict": True}
            candidates.append(currency_codes(names | values(row, "FORMALNAME", "ORIGINALNAME", "ISOCURRENCYCODE")))
    if len(candidates) > 1 or candidates and len(candidates[0]) > 1:
        facts["currency_evidence_conflict"] = True
    elif candidates and candidates[0]:
        facts["currency"] = next(iter(candidates[0]))
    return facts


def tally_facts(company, client_trn=None):
    # Read direct company fields only. Missing values and currency symbols do
    # not establish an ISO currency, tax registration or accounting policy.
    def field(name):
        values = [(n.text or "").strip() for n in company if n.tag.rsplit("}", 1)[-1].upper() == name]
        return values[0] if len(values) == 1 else ""
    facts = {}
    codes = currency_codes(values(company, "BASECURRENCYNAME", "BASECURRENCYFORMALNAME",
                                  "BASECURRENCYSYMBOL", "CURRENCYNAME"))
    if len(codes) == 1:
        facts["currency"] = next(iter(codes))
    elif codes:
        facts["currency_evidence_conflict"] = True
    tracking = field("ISTRACKINGON").casefold()
    if tracking in ("yes", "no"):
        facts["inventory_tracking"] = tracking == "yes"
    # Registration must be explicit and bound to this client's tax identity.
    status = field("VATREGISTRATIONSTATUS").casefold()
    numbers = {tax_id(v) for v in values(company, "VATREGISTRATIONNUMBER", "VATREGNO", "VATTRN", "TRN")}
    number = next(iter(numbers), "")
    expected = tax_id(client_trn)
    dates = values(company, "VATREGISTRATIONDATE", "VATREGDATE")
    enabled = field("ISVATENABLED").lower()
    if (len(numbers) > 1 or number and expected and number != expected
            or status == "not registered" and (number or dates)
            or len(values(company, "VATREGISTRATIONSTATUS")) > 1
            or enabled == "no" and (number or status == "registered")):
        facts["tax_identity_mismatch"] = True
    elif (valid_tax_id(number) and (not dates or registration_current(dates))
          and (status == "registered" or (not status and enabled == "yes" and dates and expected == number))):
        facts["tax_registered"] = True
    elif status == "not registered" and not number:
        # A missing number alone cannot establish non-registration.
        facts["tax_registered"] = False
    if facts.get("tax_registered") is True:
        rate = field("VATSTANDARDRATE").removesuffix("%").strip()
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
        facts = {k: v for k, v in facts.items() if k not in ("tax_registered", "vat_rate", "tax_identity_mismatch")}
    result = {}
    if facts.get("currency_evidence_conflict") is True:
        result["currency_evidence_conflict"] = True
    if isinstance(facts.get("currency"), str) and facts["currency"] in CODES.values():
        result["currency"] = facts["currency"]
    if type(facts.get("inventory_tracking")) is bool:
        result["inventory_tracking"] = facts["inventory_tracking"]
    if type(facts.get("tax_registered")) is bool:
        result["tax_registered"] = facts["tax_registered"]
    rate = facts.get("vat_rate")
    if result.get("tax_registered") is True and type(rate) in (int, float) and 0 <= rate <= 100:
        result["vat_rate"] = rate
    if facts.get("tax_identity_mismatch") is True:
        result["tax_identity_mismatch"] = True
    return result


def effective_policy(approved, facts):
    """Approved values retain precedence; live disagreements must be reviewed."""
    return {**{k: v for k, v in facts.items() if k not in ("tax_identity_mismatch", "currency_evidence_conflict")},
            **{k: v for k, v in (approved or {}).items() if v is not None}}


def document_rates(data, client_trn):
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


async def rate_evidence(db, client):
    from sqlalchemy import select
    from app.models.document import Document
    # Bounded, tenant-scoped evidence. These observations never authorize a rate.
    if not valid_tax_id(tax_id(client.trn)):
        return {"rates": {}, "documents_checked": 0, "truncated": False, "reason": "A company tax ID is required to match documents."}
    rows = (await db.execute(select(Document.id, Document.extracted_data).where(
        Document.tenant_id == client.tenant_id, Document.client_id == client.id,
        Document.status != "archived").order_by(Document.created_at.desc(), Document.id).limit(201))).all()
    counts = {}
    for _, data in rows[:200]:
        for rate in document_rates(data, client.trn):
            counts[str(rate)] = counts.get(str(rate), 0) + 1
    return {"rates": counts, "documents_checked": min(len(rows), 200), "truncated": len(rows) > 200,
            "reason": None if counts else "No reliable PDF text matched both the company tax ID and an explicit VAT percentage."}


def policy_diagnostics(client, unresolved, facts):
    setup = client.tally_setup or {}
    catalog = setup.get("catalog") or {}
    history = {}
    if (setup.get("company_guid") and setup["company_guid"] == catalog.get("company_guid")
            and catalog.get("company") == client.tally_company
            and catalog.get("connector_id") == getattr(client, "connector_id", None)):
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
    return {"reasons": {key: reasons[key] for key in unresolved}, "previous": history}


def conflicts(policy, facts):
    return [key for key, value in facts.items()
            if key in ("tax_identity_mismatch", "currency_evidence_conflict")
            or policy.get(key) is not None and policy[key] != value]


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
