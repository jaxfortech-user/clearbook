"""Conservative company policy suggestions from a bound live Tally export."""
import re
import hashlib
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone
from fastapi import HTTPException

from app.services.master_catalog import TTL, timestamp


POLICY_COMPANY_FIELDS = ["Name", "GUID", "BaseCurrencyName", "IsTrackingOn",
                         "BaseCurrencySymbol", "BaseCurrencyFormalName",
                         "VATRegistrationStatus", "VATRegistrationNumber", "VATStandardRate"]

# Tally commonly exports the configured formal currency name rather than its
# ISO code. Only map exact, unambiguous names. A custom or ambiguous name stays
# unresolved and is shown for review.
CURRENCY_NAMES = {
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


def tally_facts(company, client_trn=None):
    # Read direct company fields only. Missing values and currency symbols do
    # not establish an ISO currency, tax registration or accounting policy.
    def field(name):
        values = [(n.text or "").strip() for n in company if n.tag.rsplit("}", 1)[-1].upper() == name]
        return values[0] if len(values) == 1 else ""
    facts = {}
    names = [field(key) for key in ("BASECURRENCYNAME", "BASECURRENCYFORMALNAME")]
    symbol = field("BASECURRENCYSYMBOL")
    codes = {name.upper() for name in names if re.fullmatch(r"[A-Za-z]{3}", name)}
    if re.fullmatch(r"[A-Za-z]{3}", symbol):
        codes.add(symbol.upper())
    mapped = {CURRENCY_NAMES.get(re.sub(r"\s+", " ", name.casefold()).strip())
              for name in names if name}
    mapped.discard(None)
    # A name/code disagreement or multiple aliases resolving differently is
    # evidence of customization. Preserve the source and request review.
    if len(codes | mapped) == 1:
        facts["currency"] = next(iter(codes | mapped))
    elif len(codes | mapped) > 1:
        facts["currency_evidence_conflict"] = True
    tracking = field("ISTRACKINGON").casefold()
    if tracking in ("yes", "no"):
        facts["inventory_tracking"] = tracking == "yes"
    # Registration must be explicit and bound to this client's tax identity.
    status = field("VATREGISTRATIONSTATUS").casefold()
    number = tax_id(field("VATREGISTRATIONNUMBER"))
    expected = tax_id(client_trn)
    if (number and expected and number != expected
            or status == "not registered" and number):
        facts["tax_identity_mismatch"] = True
    if status == "registered" and valid_tax_id(number) and (not expected or number == expected):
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
    if isinstance(facts.get("currency"), str) and re.fullmatch(r"[A-Z]{3}", facts["currency"]):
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
    return {**{k: v for k, v in facts.items() if k != "tax_identity_mismatch"},
            **{k: v for k, v in (approved or {}).items() if v is not None}}


def document_rates(data, client_trn):
    """Return printed VAT rates as corroboration only, never as a standard rate."""
    from app.services.source_decisions import usable
    trn = tax_id(client_trn)
    if not isinstance(data, dict) or not valid_tax_id(trn) or not usable(data):
        return []
    text = data["source_text"]
    if not re.search(r"(?<![A-Za-z0-9-])" + re.escape(trn) + r"(?![A-Za-z0-9-])", text, re.I):
        return []
    rates = set()
    for match in re.finditer(r"\bVAT\s*(?:rate\s*)?[:(]?\s*(\d{1,3}(?:\.\d{1,3})?)\s*%", text, re.I):
        value = Decimal(match[1])
        if 0 <= value <= 100:
            rates.add(float(value))
    return sorted(rates)


async def rate_evidence(db, client):
    from sqlalchemy import select
    from app.models.document import Document
    # Bounded, tenant-scoped evidence. These observations never authorize a rate.
    if not valid_tax_id(tax_id(client.trn)):
        return {"rates": {}, "documents_checked": 0, "truncated": False}
    rows = (await db.execute(select(Document.id, Document.extracted_data).where(
        Document.tenant_id == client.tenant_id, Document.client_id == client.id,
        Document.status != "archived").order_by(Document.created_at.desc(), Document.id).limit(201))).all()
    counts = {}
    for _, data in rows[:200]:
        for rate in document_rates(data, client.trn):
            counts[str(rate)] = counts.get(str(rate), 0) + 1
    return {"rates": counts, "documents_checked": min(len(rows), 200), "truncated": len(rows) > 200}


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
    if conflicts(policy, tally_facts(company, getattr(client, "trn", None))):
        raise HTTPException(409, "Tally settings conflict with the approved company policy. Review the policy.")
