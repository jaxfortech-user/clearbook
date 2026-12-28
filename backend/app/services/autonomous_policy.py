"""Conservative company policy suggestions from a bound live Tally export."""
import re
from datetime import datetime, timezone
from fastapi import HTTPException

from app.services.master_catalog import TTL, timestamp


def tally_facts(company):
    # Read direct company fields only. Missing values and currency symbols do
    # not establish an ISO currency, tax registration or accounting policy.
    def field(name):
        values = [(n.text or "").strip() for n in company if n.tag.upper() == name]
        return values[0] if len(values) == 1 else ""
    facts = {}
    currency = field("BASECURRENCYNAME")
    if re.fullmatch(r"[A-Z]{3}", currency):
        facts["currency"] = currency
    tracking = field("ISTRACKINGON").casefold()
    if tracking in ("yes", "no"):
        facts["inventory_tracking"] = tracking == "yes"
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
    result = {}
    if isinstance(facts.get("currency"), str) and re.fullmatch(r"[A-Z]{3}", facts["currency"]):
        result["currency"] = facts["currency"]
    if type(facts.get("inventory_tracking")) is bool:
        result["inventory_tracking"] = facts["inventory_tracking"]
    return result


def conflicts(policy, facts):
    return [key for key, value in facts.items()
            if policy.get(key) is not None and policy[key] != value]


async def check_live_policy(client, policy):
    """Check identity and explicit Tally facts before an authorized write."""
    from datetime import date
    from app.services.linked_tally import TallyGateway, txt
    gateway = TallyGateway(client, client.tally_company, date.today(), date.today())
    company = await gateway.object("Company", client.tally_company,
                                   ["Name", "GUID", "BaseCurrencyName", "IsTrackingOn"])
    if txt(company, "GUID") != (client.tally_setup or {}).get("company_guid"):
        raise HTTPException(409, "The connected Tally company changed.")
    if conflicts(policy, tally_facts(company)):
        raise HTTPException(409, "Tally settings conflict with the approved company policy. Review the policy.")
