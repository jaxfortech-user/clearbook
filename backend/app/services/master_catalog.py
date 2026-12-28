"""Verified sections of a company-specific Tally snapshot. Empty and unknown differ."""
from datetime import datetime, timezone, timedelta
from fastapi import HTTPException
from app.services.linked_tally import inventory_key, txt

SECTIONS = ("ledger_names", "stock_items", "units", "godowns", "stock_groups")
TTL = timedelta(hours=6)


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def attach_chart(catalog, chart):
    # live() indexes by normalized keys. The original Tally name is needed for display and matching.
    names, groups = [], {}
    for key, node in chart.items():
        name = (node.get("NAME") or txt(node, "NAME")) if hasattr(node, "find") else key
        if not name or inventory_key(name) != key or key in groups:
            raise HTTPException(409, "Check ambiguous ledger names in the connected company.")
        names.append(name)
        groups[key] = txt(node, "PARENT") if hasattr(node, "find") else ""
    catalog.update(ledger_names=sorted(names, key=str.casefold), ledger_groups=groups)
    catalog.pop("ledger_names_unavailable", None)


async def read_chart(client, catalog, *, optional=False):
    from app.services.ledger_import import live
    if not catalog.get("company_guid") or catalog.get("company") != client.tally_company:
        raise HTTPException(409, "The named company could not be verified.")
    try:
        chart = await live(client, catalog["company_guid"])
        attach_chart(catalog, chart)
        return chart
    except HTTPException as exc:
        if not optional or exc.status_code == 409:
            raise
    except Exception:
        if not optional:
            raise
    catalog["ledger_names_unavailable"] = True


def sections(catalog):
    good = {key for key in SECTIONS if isinstance(catalog.get(key), list)}
    names = catalog.get("ledger_names") or []
    groups = catalog.get("ledger_groups") or {}
    if (catalog.get("ledger_names_unavailable") or not names or not isinstance(groups,dict)
            or "ledger_names" not in good or len({inventory_key(n) for n in names}) != len(names)
            or any(not isinstance(n,str) or not inventory_key(n) or inventory_key(n) not in groups for n in names)):
        good.discard("ledger_names")
    precision = catalog.get("unit_precision")
    if "units" not in good or not isinstance(precision,dict) or any(not isinstance(unit,str) or type(precision.get(unit)) is not int
                                             or precision[unit]<0 for unit in catalog.get("units") or []):
        good.discard("units")
    for key in good - {"ledger_names"}:
        items = catalog[key]
        keys = [inventory_key(r.get("name") if isinstance(r,dict) else r) for r in items]
        if ("" in keys or len(set(keys)) != len(keys)
                or any(not isinstance(r,dict if key=="stock_items" else str) for r in items)):
            good.discard(key)
    if catalog.get("master_warnings"):
        good.difference_update(catalog.get("failed_sections") or ("stock_groups", "units"))
    return good


def health(client, now=None):
    now = now or datetime.now(timezone.utc)
    setup = client.tally_setup or {}
    cat = setup.get("catalog") or {}
    bound = bool(client.tally_company and setup.get("company_guid") and
                 setup.get("company") == client.tally_company == cat.get("company") and
                 setup["company_guid"] == cat.get("company_guid") and
                 cat.get("connector_id") == getattr(client,"connector_id",None))
    valid = sections(cat) if bound else set()
    times = cat.get("section_times") if isinstance(cat.get("section_times"), dict) else {}
    fresh, missing, stale = [], [], []
    for key in SECTIONS:
        when = timestamp(times.get(key))
        if key not in valid or key in (cat.get("failed_sections") or []):
            missing.append(key)
        elif not when or not now-TTL < when <= now+timedelta(minutes=5):
            stale.append(key)
        else:
            fresh.append(key)
    if setup.get("refresh_requested"):
        stale.extend(fresh)
        fresh.clear()
    complete = len(fresh) == len(SECTIONS)
    return dict(bound=bound, complete=complete, missing=missing, stale=stale, fresh=fresh,
                times={k:times.get(k) for k in SECTIONS} if bound else {},
                counts={k:len(cat[k]) for k in fresh},
                inventory="unknown" if "stock_items" not in fresh else
                          "populated" if cat["stock_items"] else "empty")


def build_setup(client, catalog):
    previous = client.tally_setup or {}
    guid, company = catalog.get("company_guid"), catalog.get("company")
    if not guid or company != client.tally_company or previous.get("company_guid") not in (guid, None, ""):
        raise HTTPException(409, "Tally identity changed. Check the company connection.")
    stamp = catalog["synced_at"]
    old = previous.get("catalog") or {}
    connector = getattr(client,"connector_id",None)
    if (old.get("company"),old.get("company_guid"),old.get("connector_id")) != (company,guid,connector):
        old = {}
    if not timestamp(stamp) or (timestamp(old.get("synced_at")) and timestamp(stamp)<timestamp(old["synced_at"])):
        raise HTTPException(409, "A newer company snapshot is already available.")
    valid = sections(catalog)
    failed = sorted(set(SECTIONS)-valid)
    snapshot = {**catalog, "connector_id":connector, "failed_sections":failed,
                "section_times":{key:stamp for key in valid}}
    # Keep prior evidence separately. It must never authorize selection or creation.
    history = dict(old.get("last_policy_facts") or {})
    for field in ("currency", "inventory_tracking", "tax_registered", "vat_rate"):
        if field in ("tax_registered", "vat_rate") and old.get("policy_tax_identity") != catalog.get("policy_tax_identity"):
            history.pop(field, None)
            continue
        if field in (catalog.get("policy_facts") or {}):
            history.pop(field, None)
        elif field in (old.get("policy_facts") or {}) and timestamp(old.get("synced_at")):
            history[field] = {"value": old["policy_facts"][field], "at": old["synced_at"]}
    if history:
        snapshot["last_policy_facts"] = history
    saved = dict(old.get("last_verified") or {})
    old_valid = sections(old)
    for key in SECTIONS:
        if key in valid:
            saved.pop(key, None)
        elif key in old_valid and isinstance(old.get("section_times"), dict) and old["section_times"].get(key):
            extra = {"ledger_names":"ledger_groups","units":"unit_precision"}.get(key)
            saved[key] = dict(at=old["section_times"][key], values=old[key], metadata=old.get(extra))
    if saved:
        snapshot["last_verified"] = saved
    return {**{k:v for k,v in previous.items() if k!="refresh_requested"}, "company_guid":guid, "company":company, "catalog":snapshot,
            "checked_at":stamp, "status":"needs_review" if failed else
            "inventory_discovered" if catalog["stock_items"] else "inventory_empty"}
