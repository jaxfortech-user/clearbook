"""Company inventory discovery and durable, explicitly approved master setup."""
import copy
import hashlib
import json
import time
from datetime import date, datetime
from fastapi import HTTPException
from sqlalchemy import select
from app.models.voucher import Voucher
from app.models.tally_setup_job import TallySetupJob
from app.services.linked_tally import TallyGateway, inventory_key, company_post_lock, xml_root, _unit_equivalent, stock_group_name
from app.services.trading_details import normalize_stock_items, require_xml_text
from app.services.audit_service import log as audit_log
from app.core.tally_routing import route_tally_xml

async def refresh_company(db, client, *, automatic=False):
    if not client.tally_company:
        raise HTTPException(409, "Select the Tally company first")
    if automatic:
        binding=(client.tenant_id,client.id,client.tally_company,client.connector_id,
                 (client.tally_setup or {}).get("company_guid"))
    gateway = TallyGateway(client, client.tally_company, date.today(), date.today())
    catalog = await gateway.inventory_masters()
    previous = client.tally_setup or {}
    if previous.get("company_guid") and previous["company_guid"] != catalog["company_guid"]:
        raise HTTPException(409, "The Tally company identity changed. Review and explicitly reconnect this company before continuing")
    # Cache only a complete, identity-bound name export. Inventory remains usable
    # when the ledger export is unavailable. Never carry a prior list forward.
    from app.services.ledger_import import live
    try:
        chart=await live(client,catalog["company_guid"])
        catalog["ledger_names"] = sorted(chart)
        if isinstance(chart,dict):
            from app.services.linked_tally import txt
            catalog["ledger_groups"]={name:txt(node,"PARENT") for name,node in chart.items()
                                      if hasattr(node,"find")}
    except HTTPException as exc:
        if exc.status_code==409:
            raise
        catalog["ledger_names_unavailable"]=True
    except Exception:
        catalog["ledger_names_unavailable"]=True
    if automatic:
        from app.services.linked_tally import txt
        identity=await gateway.object("Company",binding[2],["Name","GUID"])
        await db.refresh(client,with_for_update=True)
        if (not client.is_active or not binding[4] or txt(identity,"GUID")!=binding[4]
                or (identity.get("NAME") or txt(identity,"NAME"))!=binding[2]
                or catalog.get("company")!=binding[2] or client.tally_setup!=previous
                or binding!=(client.tenant_id,client.id,client.tally_company,client.connector_id,
                             (client.tally_setup or {}).get("company_guid"))):
            raise HTTPException(409,"Tally connection changed during discovery. Refresh the company.")
        if catalog.get("ledger_names_unavailable") or catalog.get("master_warnings"):
            raise HTTPException(503,"Incomplete company catalog. Retry discovery.")
    client.tally_setup = {**previous, "company_guid": catalog["company_guid"], "company": catalog["company"],
        "status": "needs_review" if catalog.get("master_warnings") else ("inventory_empty" if not catalog["stock_items"] else "inventory_discovered"),
        "checked_at": catalog["synced_at"], "catalog": catalog}
    client.tally_last_sync = datetime.utcnow()
    await db.commit()
    return catalog

async def requirements(db, client, catalog):
    vouchers = (await db.execute(select(Voucher).where(Voucher.client_id == client.id,
        Voucher.tenant_id == client.tenant_id, Voucher.status.in_(["draft", "pending_approval", "approved"]),
        Voucher.invoice_subtype == "item_invoice"))).scalars().all()
    masters = {inventory_key(item["name"]): item for item in catalog["stock_items"]}
    maps = (client.tally_inventory_mappings or {}).get(catalog["company_guid"], {})
    result = {}
    for voucher in vouchers:
        for item in normalize_stock_items(voucher.stock_items, voucher.voucher_type):
            key = inventory_key(item["name"])
            alias = maps.get("stock_items", {}).get(key)
            target = alias.get("name") if isinstance(alias, dict) else alias
            master = masters.get(inventory_key(target or item["name"]))
            entry = result.setdefault((key, item["per"]), {"name": item["name"], "unit": item["per"],
                "status": "matched" if master else "missing", "tally_name": master["name"] if master else None,
                "voucher_ids": []})
            entry["voucher_ids"].append(voucher.id)
            if master and not _unit_equivalent(master["unit"], item["per"]):
                entry["status"] = "unit_review"
    return list(result.values())

def job_dict(job):
    return {"id": job.id, "company_guid": job.company_guid, "state": job.state,
        "payload": job.payload, "progress": job.progress, "updated_at": job.updated_at.isoformat()}

async def execute_master_job(db, client, job, actor):
    from app.api.v1.tally import _create_unit_xml, _create_stock_item_xml
    async with company_post_lock(client, client.tally_company):
        catalog = await refresh_company(db, client)
        if catalog["company_guid"] != job.company_guid:
            raise HTTPException(409, "Setup operation belongs to a different Tally company")
        progress = copy.deepcopy(job.progress or {})
        job.state = "running"
        await db.commit()
        started = time.monotonic()
        try:
            if job.payload.get("kind") == "master_import":
                from app.api.v1.tally import _create_stock_group_xml
                from app.services.master_import import check_inventory
                changes = check_inventory(job.payload["items"], catalog)
                if (set(changes["units"]) - set(job.payload["units"])
                        or set(job.payload["existing_items"]) - set(changes["existing_items"])):
                    raise ValueError("An existing unit or item disappeared. Review both files again.")
                from app.services.warehouse_review import create_xml, verify_target
                for row in job.payload.get("warehouses", []):
                    if not verify_target(row, catalog, job.company_guid):
                        xml_root(await route_tally_xml(client, create_xml(client.tally_company,row["target"])))
                        catalog = await refresh_company(db, client)
                        if not verify_target(row, catalog, job.company_guid):
                            raise ValueError(f"Tally did not verify warehouse {row['target']}")
                for group in changes["groups"]:
                    if group not in job.payload["groups"] or inventory_key(group) == "primary":
                        raise ValueError(f"Review missing stock group {group} again")
                    xml_root(await route_tally_xml(client, _create_stock_group_xml(client.tally_company, group)))
                    catalog = await refresh_company(db, client)
                    if group not in catalog["stock_groups"] or catalog.get("master_warnings"):
                        raise ValueError(f"Tally did not verify stock group {group}")
                    job.state = "pending"
                    await db.commit()
                    return job_dict(job)
            for item in job.payload["items"]:
                name, unit, parent = item["name"], item["unit"], item["parent_group"]
                step_key = inventory_key(name)
                step = progress.setdefault(step_key, {})
                existing = next((row for row in catalog["stock_items"] if inventory_key(row["name"]) == step_key), None)
                if step.get("state") == "verified":
                    if not existing or inventory_key(existing.get("unit")) != inventory_key(unit) or inventory_key(stock_group_name(existing.get("parent"))) != inventory_key(stock_group_name(parent)) or bool(existing.get("batchwise", False)) != bool(item.get("batchwise", False)):
                        raise ValueError(f"Previously verified master {name} changed; review it before resuming")
                    continue
                if time.monotonic() - started > 15:
                    job.state = "pending"
                    job.progress = copy.deepcopy(progress)
                    await db.commit()
                    return job_dict(job)
                if not existing:
                    if parent not in catalog["stock_groups"]:
                        raise ValueError(f"Stock group '{parent}' is no longer available")
                    if catalog.get("master_warnings"):
                        raise ValueError("Some company masters could not be read. Refresh the complete catalog before creating masters")
                    if not any(inventory_key(u) == inventory_key(unit) for u in catalog["units"]):
                        step.update(state="creating_unit", unit=unit)
                        job.progress = copy.deepcopy(progress)
                        await db.commit()
                        xml_root(await route_tally_xml(client, _create_unit_xml(client.tally_company, unit, item.get("decimal_places", 6))))
                        catalog = await refresh_company(db, client)
                        unit_node = await TallyGateway(client, client.tally_company, date.today(), date.today()).object("Unit", unit, ["Name", "DecimalPlaces"])
                        from app.services.linked_tally import txt
                        if txt(unit_node, "DECIMALPLACES") != str(item.get("decimal_places", 6)):
                            raise ValueError(f"Tally did not verify the approved unit precision for {unit}")
                        if not any(inventory_key(u) == inventory_key(unit) for u in catalog["units"]):
                            raise ValueError(f"Tally did not verify unit '{unit}'. Refresh before resuming")
                    if step.get("unit"):
                        from app.services.linked_tally import txt
                        unit_node = await TallyGateway(client, client.tally_company, date.today(), date.today()).object("Unit", unit, ["Name", "DecimalPlaces"])
                        if txt(unit_node, "DECIMALPLACES") != str(item.get("decimal_places", 6)):
                            raise ValueError(f"Unit {unit} differs from the approved precision; review before creating {name}")
                    step.update(state="creating_item")
                    job.progress = copy.deepcopy(progress)
                    await db.commit()
                    xml_root(await route_tally_xml(client, _create_stock_item_xml(client.tally_company, name, unit, parent, item.get("batchwise", False))))
                    catalog = await refresh_company(db, client)
                    existing = next((row for row in catalog["stock_items"] if inventory_key(row["name"]) == step_key), None)
                if not existing or inventory_key(existing.get("unit")) != inventory_key(unit) or inventory_key(stock_group_name(existing.get("parent"))) != inventory_key(stock_group_name(parent)) or bool(existing.get("batchwise", False)) != bool(item.get("batchwise", False)):
                    raise ValueError(f"Item '{name}' has not been verified with the approved unit and group. Review its Tally master")
                step.update(state="verified", tally_name=existing["name"], unit=existing["unit"], parent_group=stock_group_name(existing.get("parent")))
                job.progress = copy.deepcopy(progress)
                await db.commit()
            if job.payload.get("warehouses"):
                await db.refresh(client, with_for_update=True)
                if (client.tally_setup or {}).get("company_guid") != job.company_guid or client.tally_company != job.payload["company"]:
                    raise ValueError("Company changed while verifying warehouses.")
                mappings = copy.deepcopy(client.tally_inventory_mappings or {})
                places = mappings.setdefault(job.company_guid, {}).setdefault("godowns", {})
                for row in job.payload["warehouses"]:
                    source = inventory_key(row["source"])
                    if source in places and places[source] != row["target"]:
                        raise ValueError("Warehouse mapping changed. Refresh company setup.")
                    if not verify_target(row, catalog, job.company_guid):
                        raise ValueError("Warehouse disappeared during verification.")
                    if not row["create"]:
                        places[source] = row["target"]
                client.tally_inventory_mappings = mappings
                await audit_log(db,"client",client.id,"warehouses_verified",tenant_id=client.tenant_id,
                    client_id=client.id,actor=actor,details={"job_id":job.id,"warehouses":job.payload["warehouses"]})
            job.state = "verified"
            await audit_log(db, "client", client.id, "tally_setup_verified", tenant_id=client.tenant_id,
                client_id=client.id, actor=actor, details={"job_id": job.id, "company_guid": job.company_guid, "items": progress})
        except Exception as exc:
            job.state = "needs_attention"
            progress["error"] = str(exc)[:700]
            job.progress = copy.deepcopy(progress)
            await db.commit()
            return job_dict(job)
        progress.pop("error", None)
        job.progress = copy.deepcopy(progress)
        await db.commit()
        return job_dict(job)

async def create_master_job(db, client, company_guid, items, actor):
    for row in items:
        require_xml_text((row["name"], row["unit"], row["parent_group"]))
    canonical = sorted(items, key=lambda row: inventory_key(row["name"]))
    if len({inventory_key(row["name"]) for row in canonical}) != len(canonical):
        raise HTTPException(422, "Review duplicate item names before creating the setup operation")
    unit_precisions = {}
    for row in canonical:
        key = inventory_key(row["unit"])
        precision = row.get("decimal_places", 6)
        if key in unit_precisions and unit_precisions[key] != precision:
            raise HTTPException(422, f"Choose one consistent precision for unit {row['unit']}")
        unit_precisions[key] = precision
    payload = {"items": canonical, "version": 1}
    key = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    # Serialize reservation and execution by the client row in the API, with the
    # company advisory lock guarding actual Tally writes across clients.
    job = (await db.execute(select(TallySetupJob).where(TallySetupJob.client_id == client.id,
        TallySetupJob.company_guid == company_guid, TallySetupJob.request_key == key))).scalar_one_or_none()
    if not job:
        job = TallySetupJob(tenant_id=client.tenant_id, client_id=client.id,
            company_guid=company_guid, request_key=key, state="prepared", payload=payload, progress={})
        db.add(job)
        await db.flush()
        await audit_log(db, "client", client.id, "tally_setup_approved", client_id=client.id,
            tenant_id=client.tenant_id, actor=actor, details={"job_id": job.id, "payload": payload, "company_guid": company_guid})
        await db.commit()
    return await execute_master_job(db, client, job, actor)


async def accounting_issues(db, client, voucher, *, party_preflight=False):
    """Collect party, ledger and cost-centre blockers before inventory posting."""
    issues = []
    from app.services.invoice_party_setup import ensure_invoice_party
    party_issue = await ensure_invoice_party(db, client, voucher, preflight=party_preflight)
    if party_issue:
        if party_preflight and party_issue['code'] == 'party_group_conflict':
            from app.services.party_group_review import propose_party_group_fix
            try:
                proposal = await propose_party_group_fix(db, client, voucher)
                if proposal:
                    party_issue['proposed_party_group_fix'] = proposal
            except Exception as exc:
                party_issue['message'] += f'. Correction could not be prepared: {str(exc)[:250]}'
        issues.append(party_issue)
    entries = voucher.approved_entries or voucher.ledger_entries or []
    if isinstance(entries, str): entries = json.loads(entries)
    stock = normalize_stock_items(voucher.stock_items, voucher.voucher_type)
    gateway = TallyGateway(client, client.tally_company, voucher.voucher_date, voucher.voucher_date)
    try:
        nodes = await gateway.collection("LedgerReadiness", "Ledger", ["Name", "Parent", "TaxType", "RateOfTaxCalculation"])
        from app.services.linked_tally import txt
        names = {inventory_key(txt(node, "NAME") or node.get("NAME", "")) for node in nodes}
        required = {str(row.get("ledger_name") or "").strip() for row in entries + stock if isinstance(row, dict)} - {""}
        from app.services.voucher_ledger_setup import ledger_proposals
        proposals = await ledger_proposals(db, client, voucher) if any(inventory_key(name) not in names for name in required) else {}
        for name in sorted(required):
            import re
            tax = re.fullmatch(r'(Input|Output) VAT (\d+(?:\.\d+)?)%', name, re.I)
            reviewed_rates={str(row['rate']) for row in (getattr(voucher,'accounting_context',None) or {}).get('tax_accounts',[]) if row['name']==name}
            if len(reviewed_rates)>1:
                issues.append({'code':'tax_master_conflict','message':f"Use separate tax ledgers for distinct rates: '{name}'."})
            if (tax or reviewed_rates) and inventory_key(name) in names:
                from decimal import Decimal, InvalidOperation
                node = next(n for n in nodes if inventory_key(txt(n,'NAME') or n.get('NAME','')) == inventory_key(name))
                try:
                    rate = Decimal(txt(node,'RATEOFTAXCALCULATION').rstrip('% ').strip())
                except InvalidOperation:
                    rate = None
                if (txt(node,'PARENT') != 'Duties & Taxes' or txt(node,'TAXTYPE').upper() != 'VAT'
                        or rate != Decimal(next(iter(reviewed_rates)) if reviewed_rates else tax[2])):
                    issues.append({'code':'tax_master_conflict','message':f"Review VAT duty type, group and rate for '{name}' in company master setup before posting."})
            if inventory_key(name) not in names:
                if (voucher.voucher_type or '').lower() in ('sales', 'purchase') and inventory_key(name) == inventory_key(voucher.party_name):
                    # The party-specific check above either reported its review
                    # blocker or confirmed it can be created on approved post.
                    continue
                proposal = proposals.get(inventory_key(name))
                automatic = bool(party_preflight and proposal)
                issues.append({"code": "ledger_missing", "message": f"Ledger '{name}' will be created and verified when this approved voucher is posted" if automatic else f"Ledger '{name}' is missing. Review its company master setup",
                               "fields":["ledger_name"], "subject":name,
                               "proposed_ledger": proposal, 'automatic': automatic})
        centres = {str(row.get("cost_centre") or "").strip() for row in entries + stock if isinstance(row, dict)} - {""}
        if centres:
            nodes = await gateway.collection("CostCentreReadiness", "CostCentre", ["Name"])
            names = {inventory_key(txt(node, "NAME") or node.get("NAME", "")) for node in nodes}
            for name in sorted(centres):
                if inventory_key(name) not in names:
                    issues.append({"code": "cost_centre_missing", "message": f"Cost centre '{name}' needs company setup before posting"})
    except Exception as exc:
        issues.append({"code": "accounting_catalog_unverified", "message": f"Accounting masters could not be verified: {exc}"})
    return issues
