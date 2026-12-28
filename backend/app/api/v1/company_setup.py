"""One company-level entry point for inventory setup and recovery."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, ConfigDict, model_validator
from sqlalchemy import select
from app.core.database import get_db
from app.core.deps import get_current_user
from app.models.client import Client
from app.api.v1.parties import PartyInput
from app.models.tally_setup_job import TallySetupJob
from app.services.trading_details import require_xml_text
from app.services.company_setup import refresh_company, requirements, create_master_job, execute_master_job, job_dict

router = APIRouter()

async def scoped_client(client_id, db, user, lock=False):
    query = select(Client).where(Client.id == client_id)
    if user.role != "super_admin":
        query = query.where(Client.tenant_id == user.tenant_id)
    if lock: query = query.with_for_update()
    client = (await db.execute(query)).scalar_one_or_none()
    if not client: raise HTTPException(404, "Client not found")
    return client

class MasterItem(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=255)
    unit: str = Field(min_length=1, max_length=32)
    parent_group: str = Field(min_length=1, max_length=255)
    batchwise: bool = False
    decimal_places: int = Field(default=6, ge=0, le=6)
    @model_validator(mode="after")
    def xml_safe(self):
        require_xml_text((self.name, self.unit, self.parent_group))
        return self

class MasterApproval(BaseModel):
    company_guid: str = Field(min_length=1, max_length=255)
    items: list[MasterItem] = Field(min_length=1, max_length=500)


class CombinedImport(BaseModel):
    party_csv: str = Field(min_length=1, max_length=2_000_000)
    items: list[MasterItem] = Field(min_length=1, max_length=500)
    review_key: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")


class ChartRequest(BaseModel):
    ledger_csv: str = Field(min_length=1, max_length=1_000_000)
    review_key: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")
    generation_key: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")


class WarehouseDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str = Field(min_length=1, max_length=80)
    target: str = Field(min_length=1, max_length=255)
    create: bool = Field(strict=True)


class GeneratedSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    unified: bool = False
    warehouses: list[WarehouseDecision] = Field(default_factory=list, max_length=500)
    ledger_csv: str | None = Field(default=None, max_length=1_000_000)
    generation_key: str = Field(pattern="^[a-f0-9]{64}$")
    parties: list[PartyInput] = Field(max_length=500)
    items: list[MasterItem] = Field(max_length=500)
    review_key: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")


async def proposals(db, client, user, expected=None):
    from app.services.master_proposals import generate
    try:
        result, catalog, nodes, saved = await generate(db, client, user)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, "Could not read company masters. Check Tally and refresh setup.") from exc
    if expected and result["generation_key"] != expected:
        raise HTTPException(409, "Company records changed. Generate accounting masters again.")
    return result, catalog, nodes, saved


@router.post("/{client_id}/tally-setup/generate-masters")
async def generate_masters(client_id: str, db=Depends(get_db), user=Depends(get_current_user)):
    result, *_ = await proposals(db, await scoped_client(client_id, db, user), user)
    return result


@router.post("/{client_id}/tally-setup/generated-import")
async def generated_import(client_id: str, body: GeneratedSelection, db=Depends(get_db), user=Depends(get_current_user)):
    return await generated_import_internal(client_id, body, db, user)


async def generated_import_internal(client_id, body, db, user, authority=None):
    from app.services.master_import import plan_import, reserve_import
    from app.services.linked_tally import inventory_key
    if body.warehouses and not body.unified:
        raise HTTPException(422, "Use the combined review for warehouses.")
    if not body.parties and not body.items and not (body.unified and (body.ledger_csv or body.warehouses)):
        raise HTTPException(422, "Select a party, stock item or ledger.")
    client = await scoped_client(client_id, db, user, lock=True)
    if authority:
        from app.services.autonomous_setup import assert_authority
        await assert_authority(db,client,user,authority)
    result, catalog, nodes, local = await proposals(db, client, user, body.generation_key)
    if authority:
        from app.services.autonomous_setup import eligible, policy_for, authorized, eligible_party
        from app.services.ledger_import import parse_chart
        grant = await assert_authority(db,client,user,authority)
        policy = await policy_for(db,client,grant.company_guid)
        allowed = {(r["name"],r["group"]) for r in result["ledgers"] if authorized(r,grant.specs)}
        current = {(r["name"],r["group"]) for r in result["ledgers"]
                   if eligible(r,policy.policy) and r["action"]=="Create"}
        requested = {(r["name"],r["group"]) for r in parse_chart(body.ledger_csv or "")}
        party_candidates={p["data"]["name"]:p for p in result["parties"] if eligible_party(p,grant.specs)}
        if (body.items or body.warehouses or not (requested or body.parties) or not requested <= allowed & current
                or any(p.name not in party_candidates or p.model_dump()!=PartyInput.model_validate(
                    party_candidates[p.name]["data"]).model_dump() for p in body.parties)):
            raise HTTPException(409,"The selection is outside the current automation authorization.")
    candidates = {p["data"]["name"]: p for p in result["parties"] if not p["conflict"]}
    sources = {}
    for party in body.parties:
        p = candidates.get(party.name)
        if (not p or party.kind != p["data"]["kind"] or party.trn != p["data"]["trn"]
                or inventory_key(party.name) == inventory_key(client.name)
                or (party.trn and party.trn == client.trn)):
            raise HTTPException(409, "Review the counterparty identity and role.")
        if not p["saved"]:
            sources[party.name] = {"source_document_id": p["document_id"], "source_data_hash": p["source_hash"]}
    available = {(i["name"], i["unit"]) for i in result["items"]}
    from app.services.review_controls import require_dependencies
    require_dependencies(result, body.items, [w.model_dump() for w in body.warehouses])
    if any((item.name, item.unit) not in available for item in body.items):
        raise HTTPException(409, "Review stock names and units again.")
    plan, saved = await plan_import(db, client, [p.model_dump() for p in body.parties],
                                    [i.model_dump() for i in body.items], catalog, names=nodes)
    if body.unified:
        if body.warehouses:
            from app.services.warehouse_review import validate
            from app.services.master_import import digest
            choices = [w.model_dump() for w in body.warehouses]
            validate(choices, result, catalog)
            plan["warehouses"] = choices
            plan["review_key"] = digest({k:v for k,v in plan.items() if k!="review_key"})
        from app.services import ledger_import as chart
        from app.services.master_workflow import queue_batch
        ledger_plan = None
        if body.ledger_csv:
            from app.services.master_proposals import equivalent_account
            ledger_plan = await chart.review(db, client, user, body.ledger_csv, None, snapshot=(nodes, local))
            allowed = {(row["name"], row["group"]) for row in result["ledgers"] if row["action"] != "Conflict"}
            editable = {row["group"] for row in result["ledgers"]
                        if row["source"] == "Starter suggestion" or row["action"] == "Review"}
            blocked = {inventory_key(row["name"]) for row in result["ledgers"] if row["action"] == "Conflict"}
            party_keys = {inventory_key(p["data"]["name"]) for p in result["parties"]}
            stock_keys = {inventory_key(i.name) for i in body.items}
            accounts = {}
            for row in ledger_plan["rows"]:
                k = inventory_key(row["name"])
                if k in stock_keys:
                    raise HTTPException(409, f"Choose either stock or a ledger for {row['name']}.")
                if row["group"] not in chart.PARTIES:
                    alias = equivalent_account(row["name"])
                    if alias in accounts:
                        raise HTTPException(409, f"Review equivalent accounts: {accounts[alias]} and {row['name']}. Select one.")
                    accounts[alias] = row["name"]
                if (k in blocked or (k in party_keys and row["group"] not in chart.PARTIES)
                        or ((row["name"], row["group"]) not in allowed and row["group"] not in editable)
                        or row["action"] == "Conflict"):
                    raise HTTPException(409, f"Review {row['name']} before approval: {row['note']}")
        combined = {"masters": plan, "ledgers": ledger_plan, "generation_key": body.generation_key}
        approval = chart.fingerprint(combined)
        if not body.review_key:
            from app.services.review_controls import affected_documents
            targets = affected_documents(result,plan,ledger_plan)
            files = result.get("source_files",{})
            from app.services.company_readiness import impact
            from app.services.linked_tally import inventory_key
            projection = result.get("readiness") or {"masters":[]}
            selected_names = {inventory_key(p.name) for p in body.parties}
            selected_names.update(inventory_key(i.name) for i in body.items)
            if ledger_plan:
                selected_names.update(inventory_key(r["name"]) for r in ledger_plan["rows"])
            selected_warehouses = {inventory_key(w.source) for w in body.warehouses}
            selected_ids = [r["id"] for r in projection["masters"]
                if inventory_key(r["label"]) in (selected_warehouses if r["kind"]=="warehouses" else selected_names)]
            return {**combined, "review_key": approval,
                    "readiness_impact": impact(projection, selected_ids) if "version" in projection else None,
                    "impact": {"scope":"company" if targets is None else "direct",
                               "files":sorted(files[k] for k in (files if targets is None else targets))}}
        if approval != body.review_key:
            raise HTTPException(409, "Selection changed. Review the complete setup again.")
        return await queue_batch(db, client, user, result, plan if body.parties or body.items or body.warehouses else None,
                                 saved, sources, ledger_plan, body.ledger_csv, (nodes, local), approval, authority=authority)
    if not body.review_key:
        return plan
    if body.review_key != plan["review_key"]:
        raise HTTPException(409, "The proposed masters changed. Review again.")
    return await reserve_import(db, client, plan, saved, user.email, sources=sources)


@router.get("/{client_id}/tally-setup/automation")
async def automation_status(client_id: str, db=Depends(get_db), user=Depends(get_current_user)):
    from app.services.master_workflow import status
    client = await scoped_client(client_id, db, user)
    if user.role not in ("ca_admin", "super_admin"):
        raise HTTPException(403, "A CA administrator must review company setup.")
    return await status(db, client)


@router.post("/{client_id}/tally-setup/automation/{job_id}/retry")
async def retry_automation(client_id: str, job_id: str, db=Depends(get_db), user=Depends(get_current_user)):
    from app.services.master_workflow import retry
    return await retry(db, await scoped_client(client_id, db, user, lock=True), user, job_id)


@router.post("/{client_id}/tally-setup/ledger-import")
async def import_ledgers(client_id: str, body: ChartRequest, db=Depends(get_db), user=Depends(get_current_user)):
    from app.services.ledger_import import review
    client = await scoped_client(client_id, db, user, lock=True)
    snapshot = None
    if body.generation_key:
        _, _, nodes, saved = await proposals(db, client, user, body.generation_key)
        snapshot = (nodes, saved)
    try:
        return await review(db, client, user, body.ledger_csv, body.review_key, snapshot=snapshot)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, "Ledger review failed. Check Tally and refresh company setup.") from exc


@router.post("/{client_id}/tally-setup/master-import")
async def master_import(client_id: str, body: CombinedImport, db=Depends(get_db), user=Depends(get_current_user)):
    from app.api.v1.parties import parse_party_csv
    from app.services.master_import import plan_import, reserve_import
    from app.services.linked_tally import TallyGateway
    if user.role not in ("ca_admin", "super_admin"):
        raise HTTPException(403, "A CA admin must review and approve company imports")
    client = await scoped_client(client_id, db, user, lock=True)
    if not client.tally_company:
        raise HTTPException(409, "Select the client's Tally company first")
    data = body.party_csv.encode()
    if len(data) > 2_000_000:
        raise HTTPException(413, "Maximum CSV size is 2 MB")
    parsed = parse_party_csv(data)
    if parsed["errors"]:
        first = parsed["errors"][0]
        raise HTTPException(422, f"CSV row {first['row']} — {first['error'][:350]}")
    try:
        if body.review_key:
            catalog = await TallyGateway(client, client.tally_company, date.today(), date.today()).inventory_masters()
            if catalog.get("company_guid") != (client.tally_setup or {}).get("company_guid"):
                raise HTTPException(409, "The connected company changed. Review the import again.")
        else:
            catalog = await refresh_company(db, client)
        plan, saved = await plan_import(db, client, parsed["rows"], [r.model_dump() for r in body.items], catalog)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, f"Could not check live company masters. {str(exc)[:250]}")
    if not body.review_key:
        return plan
    if plan["review_key"] != body.review_key:
        raise HTTPException(409, "The company, masters or files changed. Review both files again.")
    return await reserve_import(db, client, plan, saved, user.email)

@router.get("/{client_id}/tally-setup")
async def get_setup(client_id: str, db=Depends(get_db), user=Depends(get_current_user)):
    client = await scoped_client(client_id, db, user)
    jobs = (await db.execute(select(TallySetupJob).where(TallySetupJob.client_id == client.id,
        TallySetupJob.tenant_id == client.tenant_id).order_by(TallySetupJob.created_at.desc()).limit(30))).scalars().all()
    catalog = (client.tally_setup or {}).get("catalog")
    return {"configured": bool(client.tally_company), "setup": client.tally_setup or {}, "requirements": await requirements(db, client, catalog) if catalog else [],
        "jobs": [job_dict(job) for job in jobs]}

@router.post("/{client_id}/tally-setup/refresh")
async def refresh_setup(client_id: str, db=Depends(get_db), user=Depends(get_current_user)):
    from uuid import uuid4
    from app.models.accounting_work import AccountingReview
    from app.models.voucher import Voucher
    from app.services.accounting_jobs import enqueue
    client = await scoped_client(client_id, db, user)
    try:
        catalog = await refresh_company(db, client)
    except HTTPException: raise
    except Exception as exc: raise HTTPException(503, f"Company discovery failed: {exc}")
    from app.models.document import Document
    # Include unprepared sources and non-inventory drafts with master dependencies.
    # Do not regenerate approved, posted or independently reviewed work.
    blocked = (await db.execute(select(AccountingReview.document_id).join(
        Document, AccountingReview.document_id == Document.id).where(
        Document.tenant_id == client.tenant_id, Document.client_id == client.id,
        Document.status.in_(["extracted","needs_review","voucher_created","reviewed"]),
        AccountingReview.tenant_id == client.tenant_id, AccountingReview.client_id == client.id,
        AccountingReview.state.in_(['needs_attention','awaiting_purchase']),
        AccountingReview.reviewed_by.is_(None),
        ~select(Voucher.id).where(Voucher.document_id==Document.id,
            Voucher.tenant_id==client.tenant_id,Voucher.client_id==client.id,
            Voucher.status!='draft').exists()
    ).distinct())).scalars().all()
    for doc_id in blocked:
        await enqueue(db, tenant_id=client.tenant_id, client_id=client.id, actor_id=user.id,
                      action='prepare', target_id=doc_id, request_key=f'prepare:{doc_id}:{uuid4()}')
    if blocked:
        await db.commit()
    return {"setup": client.tally_setup, "requirements": await requirements(db, client, catalog)}


async def live_bank_accounts(client):
    from app.core.tally_routing import dashboard_tally_read
    async with dashboard_tally_read(client):
        return await _read_bank_accounts(client)


async def _read_bank_accounts(client):
    from datetime import date
    from app.services.linked_tally import TallyGateway, txt
    gateway=TallyGateway(client,client.tally_company,date.today(),date.today())
    company=await gateway.object("Company",client.tally_company,["Name","GUID"])
    if not txt(company,"GUID") or txt(company,"GUID")!=(client.tally_setup or {}).get("company_guid"):
        raise HTTPException(409,"Verify this company's identity in Tally setup first")
    groups={n.get("NAME") or txt(n,"NAME"):txt(n,"PARENT") for n in
        await gateway.collection("BankGroups","Group",["Name","Parent"])}
    names=[]
    for node in await gateway.collection("BankLedgers","Ledger",["Name","Parent"]):
        parent=txt(node,"PARENT"); seen=set()
        while parent and parent not in seen:
            if parent in ("Bank Accounts","Bank OD A/c","Bank OCC A/c"):
                names.append(node.get("NAME") or txt(node,"NAME"));break
            seen.add(parent);parent=groups.get(parent)
    return sorted(names)


@router.get("/{client_id}/tally-setup/bank-accounts")
async def bank_accounts(client_id: str, db=Depends(get_db), user=Depends(get_current_user)):
    client=await scoped_client(client_id,db,user)
    try: return {"accounts":await live_bank_accounts(client)}
    except HTTPException:raise
    except Exception as exc:raise HTTPException(503,f"Bank account discovery failed: {exc}")

async def recheck_verified(db, client, user, result):
    """Standalone master changes need the same scoped preparation as combined approval."""
    if result.get("state") == "verified" and user.tenant_id == client.tenant_id:
        from app.services.accounting_jobs import enqueue_company_preparation
        from app.services.ledger_import import fingerprint
        event = fingerprint([result["id"],str(result.get("updated_at"))])
        await enqueue_company_preparation(db,client.id,client.tenant_id,user.id,event)
        await db.commit()
    return result


@router.post("/{client_id}/tally-setup/approve")
async def approve_setup(client_id: str, body: MasterApproval, db=Depends(get_db), user=Depends(get_current_user)):
    client = await scoped_client(client_id, db, user, lock=True)
    catalog = (client.tally_setup or {}).get("catalog", {})
    if catalog.get("company_guid") != body.company_guid:
        raise HTTPException(409, "Refresh and review the selected company's inventory first")
    result = await create_master_job(db, client, body.company_guid, [row.model_dump() for row in body.items], user.email)
    return await recheck_verified(db,client,user,result)

@router.post("/{client_id}/tally-setup/jobs/{job_id}/resume")
async def resume_setup(client_id: str, job_id: str, db=Depends(get_db), user=Depends(get_current_user)):
    client = await scoped_client(client_id, db, user, lock=True)
    job = (await db.execute(select(TallySetupJob).where(TallySetupJob.id == job_id,
        TallySetupJob.client_id == client.id, TallySetupJob.tenant_id == client.tenant_id))).scalar_one_or_none()
    if not job: raise HTTPException(404, "Setup operation not found")
    if job.payload.get("kind") == "automatic_setup":
        raise HTTPException(409, "Resume this batch from automatic master review.")
    if job.payload.get("kind") in ("ledger_import", "master_import"):
        from app.services.master_workflow import work_query, ACTIVE
        from app.models.accounting_work import AccountingJob
        running = (await db.execute(work_query(client, "master_setup").where(
            AccountingJob.state.in_(ACTIVE)))).scalar_one_or_none()
        if running:
            raise HTTPException(409, "Automatic setup is running. Check its progress before resuming manually.")
        batches = (await db.execute(select(TallySetupJob.payload).where(
            TallySetupJob.client_id == client.id, TallySetupJob.tenant_id == client.tenant_id,
            TallySetupJob.company_guid == job.company_guid, TallySetupJob.state != "verified",
            TallySetupJob.payload["kind"].as_string() == "automatic_setup"))).scalars()
        if any(job.id in batch["children"] for batch in batches):
            raise HTTPException(409, "Resume this batch from automatic master review or regenerate after a correction.")
    if job.payload.get("kind") == "ledger_import":
        from app.services.ledger_import import advance
        from app.services.linked_tally import LinkedPostingError
        try:
            return await recheck_verified(db,client,user,await advance(db, client, user, job))
        except LinkedPostingError as exc:
            raise HTTPException(409, str(exc)) from exc
    if job.payload.get("kind") == "master_import":
        from app.services.master_import import advance_import
        return await recheck_verified(db,client,user,await advance_import(db, client, job, user))
    if job.payload.get("kind") == "company_opening":
        if user.role not in ("ca_admin", "super_admin"):
            raise HTTPException(403, "Only a CA admin can resume an approved opening operation")
        from app.services.opening_plan import execute
        return await execute(db, client, job, user.email)
    if job.payload.get("kind") == "inventory_opening":
        from app.services.inventory_opening import execute_opening_job
        return await execute_opening_job(db, client, job, user.email)
    return await recheck_verified(db,client,user,await execute_master_job(db, client, job, user.email))


from datetime import date
from decimal import Decimal

class OpeningInventoryLine(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=255)
    unit: str = Field(min_length=1, max_length=32)
    godown: str = Field(min_length=1, max_length=255)
    batch: str = Field(default="", max_length=255)
    quantity: Decimal = Field(gt=0, max_digits=18, decimal_places=6)
    value: Decimal = Field(gt=0, max_digits=15, decimal_places=2)
    @model_validator(mode="after")
    def xml_safe(self):
        require_xml_text((self.name, self.unit, self.godown, self.batch))
        return self

class OpeningInventoryApproval(BaseModel):
    company_guid: str = Field(min_length=1, max_length=255)
    books_begin: date
    source_document_id: str = Field(min_length=1, max_length=36)
    lines: list[OpeningInventoryLine] = Field(min_length=1, max_length=500)
    @model_validator(mode="after")
    def unique_allocations(self):
        keys = [(row.name, row.godown, row.batch) for row in self.lines]
        if len(keys) != len(set(keys)): raise ValueError("Combine duplicate item/godown/batch opening allocations")
        return self

@router.post("/{client_id}/tally-setup/opening-inventory")
async def approve_opening_inventory(client_id: str, body: OpeningInventoryApproval,
        db=Depends(get_db), user=Depends(get_current_user)):
    client = await scoped_client(client_id, db, user, lock=True)
    raise HTTPException(409, "Use the integrated company opening plan so stock, ledger totals and bill references reconcile together")


class CompanyMapping(BaseModel):
    source_name: str = Field(min_length=1, max_length=255)
    source_unit: str = Field(min_length=1, max_length=32)
    tally_name: str = Field(min_length=1, max_length=255)
    company_guid: str = Field(min_length=1, max_length=255)

@router.post("/{client_id}/tally-setup/mappings")
async def company_mapping(client_id: str, body: CompanyMapping, db=Depends(get_db), user=Depends(get_current_user)):
    client = await scoped_client(client_id, db, user, lock=True)
    catalog = await refresh_company(db, client)
    if catalog["company_guid"] != body.company_guid: raise HTTPException(409, "Company identity changed; refresh before confirming")
    from app.services.linked_tally import inventory_key, _unit_equivalent
    import copy
    master = next((row for row in catalog["stock_items"] if row["name"] == body.tally_name), None)
    if not master or not _unit_equivalent(body.source_unit, master["unit"]):
        raise HTTPException(422, "Choose a live equivalent item with a compatible unit; quantity conversions require a separate review")
    maps = copy.deepcopy(client.tally_inventory_mappings or {})
    company = maps.setdefault(catalog["company_guid"], {})
    company.setdefault("stock_items", {})[inventory_key(body.source_name)] = {"name": master["name"], "unit": master["unit"]}
    client.tally_inventory_mappings = maps
    from app.services.audit_service import log
    await log(db, "client", client.id, "inventory_mapping_confirmed", tenant_id=client.tenant_id,
        client_id=client.id, actor=user.email, details=body.model_dump())
    if user.tenant_id == client.tenant_id:
        from app.services.accounting_jobs import enqueue_company_preparation
        from uuid import uuid4
        await enqueue_company_preparation(db,client.id,client.tenant_id,user.id,str(uuid4()))
    await db.commit()
    return {"saved": True}


@router.get("/{client_id}/tally-setup/identity")
async def inspect_company_identity(client_id: str, db=Depends(get_db), user=Depends(get_current_user)):
    client = await scoped_client(client_id, db, user)
    from app.services.linked_tally import TallyGateway, txt
    from datetime import date
    node = await TallyGateway(client, client.tally_company, date.today(), date.today()).object("Company", client.tally_company, ["Name", "GUID"])
    return {"company": client.tally_company, "company_guid": txt(node, "GUID"),
            "previous_guid": (client.tally_setup or {}).get("company_guid")}

class ReconnectApproval(BaseModel):
    previous_guid: str
    company_guid: str = Field(min_length=1, max_length=255)

@router.post("/{client_id}/tally-setup/reconnect")
async def reconnect_company(client_id: str, body: ReconnectApproval, db=Depends(get_db), user=Depends(get_current_user)):
    client = await scoped_client(client_id, db, user, lock=True)
    from app.models.voucher import Voucher
    active_rows = (await db.execute(select(Voucher).where(Voucher.client_id == client.id,
        Voucher.tenant_id == client.tenant_id))).scalars().all()
    if any(row.status == "posting_to_tally" or ((row.tally_linked_posting or {}).get("steps") and
        not (row.tally_linked_posting or {}).get("verified") and not (row.tally_linked_posting or {}).get("cancelled_at")) for row in active_rows):
        raise HTTPException(409, "Reconcile the company's incomplete posting operations before reconnecting")
    identity = await inspect_company_identity(client_id, db, user)
    if identity["company_guid"] != body.company_guid or (identity["previous_guid"] or "") != body.previous_guid:
        raise HTTPException(409, "Company identity changed again; inspect and review it first")
    client.tally_setup = {}
    from app.services.audit_service import log
    await log(db, "client", client.id, "tally_company_reconnected", tenant_id=client.tenant_id,
        client_id=client.id, actor=user.email, details=body.model_dump())
    await db.commit()
    await refresh_company(db, client)
    return {"setup": client.tally_setup}

class PolicyApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    company_guid: str = Field(min_length=1, max_length=255)
    expected_revision: int = Field(ge=0)
    confirmed: bool = Field(strict=True)
    currency: str = Field(pattern="^[A-Z]{3}$")
    tax_registered: bool | None = None
    vat_rate: float | None = Field(default=None, ge=0, le=100)
    capitalization_threshold: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    inventory_tracking: bool | None = None


@router.get("/{client_id}/tally-setup/discovery-health")
async def read_discovery_health(client_id: str, db=Depends(get_db), user=Depends(get_current_user)):
    from app.core.tally_routing import discovery_health
    return await discovery_health(await scoped_client(client_id, db, user))


@router.get("/{client_id}/tally-setup/accounting-policy")
async def read_policy(client_id: str, db=Depends(get_db), user=Depends(get_current_user)):
    from app.models.company_policy import CompanyPolicy
    from app.services.autonomous_policy import suggestions, conflicts, effective_policy, rate_evidence, policy_diagnostics
    client = await scoped_client(client_id, db, user)
    guid = (client.tally_setup or {}).get("company_guid")
    row = await db.scalar(select(CompanyPolicy).filter_by(tenant_id=client.tenant_id,
        client_id=client.id, company_guid=guid)) if guid else None
    facts=suggestions(client)
    approved=row.policy if row else {}
    effective=effective_policy(approved,facts)
    evidence=await rate_evidence(db,client)
    rate=approved.get("vat_rate")
    evidence["approved_rate"]=rate
    evidence["corroborated"]=rate is not None and any(float(r)==rate for r in evidence["rates"])
    sources={key:("approved_policy" if approved.get(key) is not None else "verified_tally")
             for key in effective}
    unresolved=[key for key in ("currency","inventory_tracking","tax_registered")
                if effective.get(key) is None]
    if effective.get("tax_registered") is True and effective.get("vat_rate") is None:
        unresolved.append("vat_rate")
    if effective.get("capitalization_threshold") is None:
        unresolved.append("capitalization_threshold")
    return {"company_guid":guid, "revision":row.revision if row else 0, "policy":row.policy if row else {},
            "suggestions":facts,"conflicts":conflicts(approved,facts), "effective_policy":effective,
            **policy_diagnostics(client, unresolved, facts),
            "sources":sources,"unresolved":unresolved,"rate_evidence":evidence}


@router.put("/{client_id}/tally-setup/accounting-policy")
async def approve_policy(client_id: str, body: PolicyApproval, db=Depends(get_db), user=Depends(get_current_user)):
    from app.models.company_policy import CompanyPolicy
    from app.services.audit_service import log
    from datetime import datetime
    if user.role != "ca_admin" or not user.is_active or not user.tenant_id:
        raise HTTPException(403, "A company administrator must approve accounting policies.")
    client = await scoped_client(client_id, db, user, lock=True)
    if client.tenant_id != user.tenant_id or not body.confirmed:
        raise HTTPException(403, "Confirm the policy for your own company.")
    if not body.company_guid or body.company_guid != (client.tally_setup or {}).get("company_guid"):
        raise HTTPException(409, "Verify the connected company first.")
    row = await db.scalar(select(CompanyPolicy).filter_by(tenant_id=client.tenant_id,
        client_id=client.id, company_guid=body.company_guid).with_for_update())
    if (row.revision if row else 0) != body.expected_revision:
        raise HTTPException(409, "Policy changed. Reload before approving.")
    if body.vat_rate is not None and body.tax_registered is not True:
        raise HTTPException(422, "Confirm tax registration before setting a tax rate.")
    policy = body.model_dump(exclude={"company_guid","expected_revision","confirmed"})
    from app.services.autonomous_policy import suggestions, conflicts
    if conflicts(policy,suggestions(client)):
        raise HTTPException(409, "Policy conflicts with verified Tally settings. Refresh and review the differences.")
    previous = row.policy if row else {}
    if not row:
        row = CompanyPolicy(tenant_id=client.tenant_id,client_id=client.id,company_guid=body.company_guid,
                            revision=1,policy=policy,verified_by=user.id,updated_at=datetime.utcnow())
        db.add(row)
    else:
        row.revision += 1
        row.policy, row.verified_by, row.updated_at = policy,user.id,datetime.utcnow()
    await log(db,"client",client.id,"accounting_policy_approved",tenant_id=client.tenant_id,
              client_id=client.id,actor=user.email,details={"company_guid":body.company_guid,
              "revision":row.revision,"previous":previous,"policy":policy})
    from sqlalchemy import text
    await db.execute(text("INSERT INTO validation_changes(tenant_id,client_id) VALUES (:t,:c) ON CONFLICT DO NOTHING"),
                     {"t":client.tenant_id,"c":client.id})
    from app.services.master_workflow import schedule_discovery
    await schedule_discovery(db,client.id,client.tenant_id,user.id)
    await db.commit()
    return {"revision":row.revision,"policy":policy}

class AutomationApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    generation_key: str = Field(pattern="^[a-f0-9]{64}$")
    names: list[str] = Field(default_factory=list,max_length=100)
    future_groups: list[str] = Field(default_factory=list,max_length=6)
    party_kinds: list[str] = Field(default_factory=list,max_length=2)
    confirmed: bool = Field(strict=True)


@router.post("/{client_id}/tally-setup/automation-authorization")
async def authorize_automation(client_id: str, body: AutomationApproval, db=Depends(get_db), user=Depends(get_current_user)):
    from app.models.automation_grant import AutomationGrant
    from app.services.autonomous_setup import policy_for, eligible, spec, FUTURE_GROUPS
    from app.services.audit_service import log
    from app.services.master_workflow import schedule_discovery
    from datetime import datetime, timedelta
    if user.role!="ca_admin" or not user.is_active or not user.tenant_id or not body.confirmed:
        raise HTTPException(403,"A company administrator must explicitly authorize automatic ledger creation.")
    client=await scoped_client(client_id,db,user,lock=True)
    if client.tenant_id!=user.tenant_id or not client.is_active:
        raise HTTPException(403,"Company unavailable.")
    guid=(client.tally_setup or {}).get("company_guid")
    policy=await policy_for(db,client,guid) if guid else None
    if not policy:
        raise HTTPException(409,"Approve the company accounting policy first.")
    result,*_=await proposals(db,client,user,body.generation_key)
    rows=[r for r in result["ledgers"] if r["name"] in set(body.names) and eligible(r,policy.policy)]
    if (not body.names and not body.future_groups and not body.party_kinds or len(set(body.names))!=len(body.names)
            or len(rows)!=len(body.names) or len(set(body.future_groups))!=len(body.future_groups)
            or not set(body.future_groups)<=FUTURE_GROUPS or len(set(body.party_kinds))!=len(body.party_kinds)
            or not set(body.party_kinds)<={"customer","supplier"}):
        raise HTTPException(409,"Only eligible, evidence-backed ledger selections can be authorized.")
    grant=(await db.execute(select(AutomationGrant).filter_by(tenant_id=client.tenant_id,
        client_id=client.id,company_guid=guid).with_for_update())).scalar_one_or_none()
    if not grant:
        grant=AutomationGrant(tenant_id=client.tenant_id,client_id=client.id,company_guid=guid,revision=1)
        db.add(grant)
    else:
        grant.revision+=1
    grant.actor_id,grant.policy_revision=user.id,policy.revision
    grant.specs,grant.active,grant.expires_at=([spec(r) for r in rows] +
        [{"group":g,"future":True} for g in sorted(body.future_groups)] +
        [{"party_kind":k,"future":True} for k in sorted(body.party_kinds)]),True,datetime.utcnow()+timedelta(days=30)
    await log(db,"client",client.id,"automation_authorized",tenant_id=client.tenant_id,client_id=client.id,
              actor=user.email,details={"specs":grant.specs,"revision":grant.revision,"expires_at":grant.expires_at.isoformat()})
    await schedule_discovery(db,client.id,client.tenant_id,user.id)
    await db.commit()
    return {"revision":grant.revision,"expires_at":grant.expires_at,"specs":grant.specs}


@router.delete("/{client_id}/tally-setup/automation-authorization")
async def revoke_automation(client_id: str, db=Depends(get_db), user=Depends(get_current_user)):
    from app.models.automation_grant import AutomationGrant
    from app.services.audit_service import log
    if user.role!="ca_admin" or not user.is_active or not user.tenant_id:
        raise HTTPException(403,"A company administrator must revoke authorization.")
    client=await scoped_client(client_id,db,user,lock=True)
    if client.tenant_id!=user.tenant_id:
        raise HTTPException(403,"Company unavailable.")
    grant=(await db.execute(select(AutomationGrant).filter_by(tenant_id=client.tenant_id,client_id=client.id,
        company_guid=(client.tally_setup or {}).get("company_guid")).with_for_update())).scalar_one_or_none()
    if grant:
        grant.active=False
        grant.revision+=1
        await log(db,"client",client.id,"automation_revoked",tenant_id=client.tenant_id,client_id=client.id,
                  actor=user.email,details={"revision":grant.revision})
    await db.commit()
    return {"revoked":True}

@router.get("/{client_id}/tally-setup/automation-authorization")
async def automation_status(client_id: str, db=Depends(get_db), user=Depends(get_current_user)):
    from app.services.autonomous_setup import valid_grant
    client=await scoped_client(client_id,db,user)
    grant=await valid_grant(db,client)
    return {"active":bool(grant),"revision":grant.revision if grant else None,
            "expires_at":grant.expires_at if grant else None,"specs":grant.specs if grant else []}
