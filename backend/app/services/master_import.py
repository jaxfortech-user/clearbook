"""One approved, resumable company import. No changes to existing Tally masters."""
import hashlib
import json
from datetime import date

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models.party import Party
from app.models.tally_setup_job import TallySetupJob
from app.services.audit_service import log
from app.services.company_setup import execute_master_job, job_dict
from app.services.linked_tally import TallyGateway, company_post_lock, inventory_key, stock_group_name


def check_inventory(items, catalog):
    if catalog.get("master_warnings") or not catalog.get("company_guid"):
        raise HTTPException(409, "Read the complete Tally inventory and company identity before importing")
    current = {inventory_key(r["name"]): r for r in catalog["stock_items"]}
    units = {inventory_key(u): u for u in catalog["units"]}
    groups = {inventory_key(g): g for g in catalog["stock_groups"]}
    seen, precision = set(), {}
    for row in items:
        name, unit, group = (inventory_key(row[k]) for k in ("name", "unit", "parent_group"))
        if name in seen or name in {"error", "party_import"}:
            raise HTTPException(422, f"Duplicate or reserved stock item name: {row['name']}")
        seen.add(name)
        if precision.setdefault(unit, row["decimal_places"]) != row["decimal_places"]:
            raise HTTPException(422, f"Conflicting precision for {unit}")
        for index, key, field in ((units, unit, "unit"), (groups, group, "parent_group")):
            if index.setdefault(key, row[field]) != row[field]:
                raise HTTPException(409, f"Use the exact spelling {index[key]} for {field}")
        if row["unit"] in catalog["units"] and catalog.get("unit_precision", {}).get(row["unit"]) != row["decimal_places"]:
            raise HTTPException(409, f"Check the Tally unit precision for {row['unit']}")
        old = current.get(name)
        if old and (old["name"] != row["name"] or old.get("unit") != row["unit"]
                    or stock_group_name(old.get("parent")) != row["parent_group"]
                    or bool(old.get("batchwise")) != row["batchwise"]):
            raise HTTPException(409, f"Existing Tally stock item differs: {row['name']}")
    return {
        "groups": sorted(set(groups.values()) - set(catalog["stock_groups"])),
        "units": sorted(set(units.values()) - set(catalog["units"])),
        "existing_items": [r["name"] for r in items if inventory_key(r["name"]) in current],
    }


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


async def plan_import(db, client, rows, items, catalog, *, names=None):
    changes = check_inventory(items, catalog)
    keys = [inventory_key(r["name"]) for r in rows]
    if len(set(keys)) != len(keys):
        raise HTTPException(422, "The CSV contains duplicate party names")
    saved = (await db.execute(select(Party).where(Party.client_id == client.id,
        Party.tenant_id == client.tenant_id, Party.name_key.in_(keys)).with_for_update())).scalars().all()
    by_key = {p.name_key: p for p in saved}
    for row, key in zip(rows, keys):
        if key in by_key and any(getattr(by_key[key], k) != v for k, v in row.items()):
            raise HTTPException(409, f"Saved party differs from the CSV: {row['name']}. Review it in Customers & Suppliers.")
    if names is None:
        gateway = TallyGateway(client, client.tally_company, date.today(), date.today())
        ledgers = await gateway.collection("SetupPartyNames", "Ledger", ["Name", "Parent"])
        names = {inventory_key(n.get("NAME") or n.findtext("NAME")): n for n in ledgers}
    existing = []
    for row, key in zip(rows, keys):
        if key in names:
            ledger = names[key]
            expected = "Sundry Debtors" if row["kind"] == "customer" else "Sundry Creditors"
            if (ledger.get("NAME") or ledger.findtext("NAME")) != row["name"] or ledger.findtext("PARENT") != expected:
                raise HTTPException(409, f"Review the name and group of existing Tally ledger {row['name']}")
            existing.append(row["name"])
    plan = dict(changes, client_id=client.id, company=client.tally_company, company_guid=catalog["company_guid"],
                rows=rows, items=items, existing_parties=existing)
    return {**plan, "review_key": digest(plan)}, by_key


async def reserve_import(db, client, plan, saved, actor, *, sources=None, commit=True):
    refs = []
    for row in plan["rows"]:
        key = inventory_key(row["name"])
        party = saved.get(key)
        if not party:
            party = Party(tenant_id=client.tenant_id, client_id=client.id, name_key=key, **row,
                          **(sources or {}).get(row["name"], {}))
            db.add(party)
        refs.append(party)
    try:
        await db.flush()
        payload = {"kind": "master_import", "items": plan["items"], "groups": plan["groups"],
                   "units": plan["units"], "existing_items": plan["existing_items"],
                   "existing_parties": plan["existing_parties"],
                   "company": plan["company"], "review_key": plan["review_key"],
                   "parties": [{"id": p.id, "name": p.name, "version": p.version} for p in refs]}
        if plan.get("warehouses"):
            payload["warehouses"] = plan["warehouses"]
        key = digest(payload)
        job = (await db.execute(select(TallySetupJob).where(TallySetupJob.client_id == client.id,
            TallySetupJob.company_guid == plan["company_guid"], TallySetupJob.request_key == key))).scalar_one_or_none()
        if not job:
            job = TallySetupJob(client_id=client.id, tenant_id=client.tenant_id, company_guid=plan["company_guid"],
                                request_key=key, state="pending", payload=payload, progress={})
            db.add(job)
            await db.flush()
            await log(db, "client", client.id, "master_import_approved", tenant_id=client.tenant_id,
                      client_id=client.id, actor=actor, details={"job_id": job.id, **payload})
        elif job.state == "verified":
            # Explicit new review of the same files must recheck live records.
            job.state, job.progress = "pending", {}
        if commit:
            await db.commit()
        return job_dict(job)
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "Concurrent setup detected. Reload the saved setup before retrying.")


async def advance_import(db, client, job, user):
    from app.api.v1.parties import sync_party
    if user.role not in ("ca_admin", "super_admin"):
        raise HTTPException(403, "Only a CA admin can run a company import")
    if job.company_guid != (client.tally_setup or {}).get("company_guid") or job.payload["company"] != client.tally_company:
        raise HTTPException(409, "The selected company changed. Review the import again.")
    if job.state == "verified":
        return job_dict(job)
    refs = job.payload["parties"]
    done = job.progress.get("party_import", {}).get("count", 0)
    if done == len(refs):
        return await execute_master_job(db, client, job, user.email)
    ref = refs[done]
    async with company_post_lock(client, client.tally_company):
        try:
            await sync_party(client.id, ref["id"], False, db, user, setup_guid=job.company_guid,
                             verify_only=ref["name"] in job.payload["existing_parties"],
                             expected_party_version=ref["version"])
        except HTTPException as exc:
            job.state = "needs_attention"
            job.progress = {**job.progress, "error": f"{ref['name']} — {exc.detail}"}
            await db.commit()
            return job_dict(job)
        job.progress = {**job.progress, "party_import": {"count": done + 1,
                        "state": "verified" if done + 1 == len(refs) else "running"}}
        job.progress.pop("error", None)
        job.state = "pending"
        await db.commit()
        return job_dict(job)
