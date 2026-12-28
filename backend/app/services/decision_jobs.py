"""Schedule preparation only under a prior, still active company work request."""
from datetime import datetime, timezone
from fastapi import HTTPException
from sqlalchemy import select, text
from app.models.accounting_work import AccountingJob, AccountingReview
from app.models.client import Client
from app.models.document import Document
from app.models.user import User
from app.models.voucher import Voucher
from app.services.decision_engine import digest, source_version, source_hold


def refresh_due(client, now):
    setup = client.tally_setup or {}
    if not client.tally_company or not setup.get("company_guid") or setup.get("company") != client.tally_company:
        return False
    from app.services.master_catalog import health
    return not health(client,now)["complete"]


def waiting(code):
    return {"state":"retry", "wait_reason":code, "message":{
        "validation":"Waiting for current evidence.",
        "connection":"Waiting for Tally and the selected company to reconnect."
    }[code]}


async def reconnected(factory, tenant_id, connector_id):
    """Persist the request with the validation marker, without Tally I/O on the socket."""
    from app.core.tally_tunnel import tunnel_manager
    from sqlalchemy import update
    async with factory() as db, db.begin():
        await db.execute(text("SET LOCAL lock_timeout='2s'"))
        clients = (await db.scalars(select(Client).filter_by(tenant_id=tenant_id,
            connector_id=connector_id,is_active=True).order_by(Client.id).with_for_update())).all()
        for client in clients:
            setup = client.tally_setup or {}
            if (not client.tally_company or not setup.get("company_guid")
                    or setup.get("company")!=client.tally_company
                    or tunnel_manager.company_open(connector_id,client.tally_company) is False):
                continue
            await db.execute(update(AccountingJob).where(AccountingJob.tenant_id==tenant_id,
                AccountingJob.client_id==client.id,AccountingJob.state=="retry",
                AccountingJob.action.in_(["decision_prepare","catalog_read","master_discovery","prepare","statement_draft","autonomous_setup"]),
                AccountingJob.result["wait_reason"].as_string()=="connection"
                ).values(available_at=datetime.utcnow()))
            if not setup.get("refresh_requested"):
                client.tally_setup = {**setup, "refresh_requested":datetime.now(timezone.utc).isoformat()}
                from app.services.audit_service import log
                await log(db,"client",client.id,"catalog_reconnect_requested",
                          tenant_id=tenant_id,client_id=client.id)


async def schedule(db, client, docs, reviews, vouchers, result):
    from app.services.accounting_jobs import enqueue
    now = datetime.now(timezone.utc)
    scope = dict(t=client.tenant_id,c=client.id)
    old = await db.scalar(text("""SELECT result->'decision_graph' FROM company_validation
        WHERE tenant_id=:t AND client_id=:c"""),scope) or {}
    nodes = result["decision_graph"]
    blocked = {v.document_id for v in vouchers if v.status != "draft"}
    blocked.update(r.document_id for r in reviews if r.reviewed_by or r.source_reviewed_by
                   or r.confirmed_source_hash or r.state not in {"waiting_for_documents","needs_attention","preparing","awaiting_purchase"})
    candidates = {d.id for d in docs if d.id in nodes and d.id not in blocked and
                  d.status in {"extracted","needs_review","voucher_created"} and not d.corrections
                  and not d.accounting_review and not nodes[d.id]["holds"] and
                  nodes[d.id]["version"] != old.get(d.id,{}).get("version")}
    needs_refresh = refresh_due(client,now)
    plan = result.get("setup_plan") or {}
    discover = bool(result.get("master_health",{}).get("complete") and plan.get("discovery_key")
                    and not needs_refresh)
    if discover:
        last = await db.scalar(text("""SELECT result->'setup_plan'->>'scheduled'
            FROM company_validation WHERE tenant_id=:t AND client_id=:c"""),scope)
        if last == plan["discovery_key"]:
            plan["scheduled"] = last
            discover = False
    statements = {key:r for key,r in plan.get("statements",{}).items() if r.get("automatic")}
    candidates -= set(plan.get("statements",{}))
    if not candidates and not needs_refresh and not discover and not statements:
        return
    # Never invent a service identity. Only reuse authorized extraction/preparation work.
    actor_rows = (await db.execute(select(AccountingJob.target_id,AccountingJob.actor_id)
        .join(User,User.id==AccountingJob.actor_id).where(
        User.tenant_id==client.tenant_id,User.is_active.is_(True),User.role.in_(["ca_admin","ca_staff"]),
        AccountingJob.tenant_id==client.tenant_id,AccountingJob.client_id==client.id,
        AccountingJob.action.in_(["prepare","extract"]), AccountingJob.state.in_(["done","needs_attention","running"]))
        .distinct(AccountingJob.target_id).order_by(AccountingJob.target_id,AccountingJob.created_at.desc(),
                                                   AccountingJob.id.desc()))).all()
    actors = dict(actor_rows)
    for key,row in statements.items():
        if key in actors and not needs_refresh:
            job = await enqueue(db,tenant_id=client.tenant_id,client_id=client.id,
                actor_id=actors[key],action="statement_draft",target_id=key,
                request_key="statement:"+row["token"])
            row["queued"] = job.state in ("queued","running","retry")
    if needs_refresh or discover:
        # An authorized company discovery can outlive the original upload jobs.
        actor = next(iter(actors.values()),None)
        if not actor:
            actor = await db.scalar(select(AccountingJob.actor_id).join(User,User.id==AccountingJob.actor_id)
                .where(User.tenant_id==client.tenant_id,User.is_active.is_(True),
                       User.role.in_(["ca_admin","ca_staff"]),AccountingJob.tenant_id==client.tenant_id,
                       AccountingJob.client_id==client.id,AccountingJob.action.in_(["master_discovery","master_setup"]),
                       AccountingJob.state.in_(["done","needs_attention"])).order_by(AccountingJob.created_at.desc()).limit(1))
        pending = await db.scalar(select(AccountingJob.id).filter_by(tenant_id=client.tenant_id,
            client_id=client.id,action="catalog_read").where(AccountingJob.state.in_(["queued","running","retry"])).limit(1))
    if discover and actor:
        from app.services.master_workflow import schedule_discovery
        await schedule_discovery(db,client.id,client.tenant_id,actor)
        plan["scheduled"] = plan["discovery_key"]
    if needs_refresh and actor and not pending:
        await enqueue(db,tenant_id=client.tenant_id, client_id=client.id,actor_id=actor,
                      action="catalog_read",target_id=client.id,
                      request_key="catalog:"+digest([client.id,client.tally_company,
                          client.tally_setup["company_guid"],client.connector_id,
                          client.tally_setup.get("refresh_requested"),int(now.timestamp())//1800]))
    if needs_refresh:
        result["master_health"]["eligible"] = bool(actor)
    if not candidates:
        return
    excluded = set((await db.scalars(select(Voucher.document_id).where(
        Voucher.tenant_id==client.tenant_id,Voucher.client_id==client.id,
        Voucher.status!="draft"))).all())
    # Retire queued versions that cannot be executed. Running jobs recheck
    # their decision under document locks and retain their original lease.
    targets = (candidates & actors.keys()) - excluded
    if not targets:
        return
    queued = (await db.scalars(select(AccountingJob).filter_by(tenant_id=client.tenant_id,
        client_id=client.id,action="decision_prepare").where(AccountingJob.target_id.in_(targets),
        AccountingJob.state.in_(["queued","retry"])).with_for_update())).all()
    for prior in queued:
        prior.state = "done"
        prior.result = {"message":"Replaced by updated evidence.","superseded":True}
        prior.updated_at = datetime.utcnow()
    for key in sorted(targets):
        await enqueue(db,tenant_id=client.tenant_id,client_id=client.id,actor_id=actors[key],
                      action="decision_prepare",target_id=key,
                      request_key="decision:"+nodes[key]["version"]+":"+result["generation"])


async def current(db, job):
    scope=dict(t=job.tenant_id,c=job.client_id,d=job.target_id)
    row=(await db.execute(text("""SELECT result->'decision_graph'->CAST(:d AS text) AS node FROM company_validation
            WHERE tenant_id=:t AND client_id=:c AND failures=0 AND NOT EXISTS (
              SELECT 1 FROM validation_changes WHERE tenant_id=:t AND client_id=:c)
            """),scope)).first()
    if not row or not row.node:
        return None
    return row.node


def connected(client):
    from app.core.tally_tunnel import tunnel_manager
    pc = client.connector_id
    return (not pc or getattr(client,"tally_direct_mode",False) or
            (tunnel_manager.is_connected(pc) and tunnel_manager.tally_alive(pc)
             and tunnel_manager.company_open(pc,client.tally_company) is not False))


async def execute(db,job,user):
    if user.role not in ("ca_admin","ca_staff") or user.tenant_id!=job.tenant_id or not user.is_active:
        raise HTTPException(403,"Company preparation permission required.")
    client=await db.scalar(select(Client).filter_by(id=job.client_id,tenant_id=job.tenant_id,is_active=True))
    if not client:
        return {"state":"done","message":"Workspace no longer active."}
    if job.action=="statement_draft":
        if not await current(db,job):
            if await db.scalar(text("SELECT 1 FROM validation_changes WHERE tenant_id=:t AND client_id=:c LIMIT 1"),
                               dict(t=job.tenant_id,c=job.client_id)):
                return waiting("validation")
            return {"state":"done","message":"Statement no longer active."}
        token = job.request_key.removeprefix("statement:")
        current_token = await db.scalar(text("""
            SELECT result->'setup_plan'->'statements'->CAST(:d AS text)->>'token'
            FROM company_validation WHERE tenant_id=:t AND client_id=:c AND failures=0
        """),dict(t=job.tenant_id,c=job.client_id,d=job.target_id))
        if token!=current_token:
            return {"state":"done","message":"Statement already handled or superseded."}
        if not connected(client):
            return waiting("connection")
        from app.services.statement_drafts import save_statement
        client = await db.scalar(select(Client).filter_by(id=job.client_id,tenant_id=job.tenant_id,
            is_active=True).with_for_update().execution_options(populate_existing=True))
        if not client:
            return {"state":"done","message":"Company no longer active."}
        result = await save_statement(db,client,user,job.target_id,token,automatic=True)
        return {"state":"done",**result}
    if job.action=="catalog_read":
        from app.services.company_setup import refresh_company
        from app.services.linked_tally import LinkedPostingError
        if not refresh_due(client,datetime.now(timezone.utc)):
            return {"state":"done"}
        if not connected(client):
            return waiting("connection")
        try:
            catalog=await refresh_company(db,client,automatic=True)
        except LinkedPostingError as exc:
            raise HTTPException(503,"Tally read did not complete. Check the company connection.") from exc
        except HTTPException as exc:
            if exc.status_code in (408,429,500,502,504):
                raise HTTPException(503,"Tally catalog unavailable. Retrying.") from exc
            raise
        if catalog.get("ledger_names_unavailable"):
            raise HTTPException(503,"Ledger list temporarily unavailable.")
        return {"state":"done","checked_at":catalog["synced_at"],
                "ledgers":len(catalog["ledger_names"]), "stock_items":len(catalog["stock_items"])}
    tenant_id, client_id, target_id = job.tenant_id, job.client_id, job.target_id
    node=await current(db,job)
    if not node:
        if await db.scalar(text("SELECT 1 FROM validation_changes WHERE tenant_id=:t AND client_id=:c LIMIT 1"),
                           dict(t=tenant_id,c=client_id)):
            return waiting("validation")
        return {"state":"done","message":"Decision no longer active."}
    if node["holds"] or not job.request_key.startswith("decision:"+node["version"]+":"):
        return {"state":"done","message":"Decision superseded or blocked."}
    dependencies={target_id,*(e[1] for e in node["edges"] if e[0]!="bank_transaction")}
    locked=(await db.scalars(select(Document).where(Document.tenant_id==tenant_id,
        Document.client_id==client_id,Document.id.in_(dependencies)).order_by(Document.id)
        .with_for_update())).all()
    doc=next((d for d in locked if d.id==target_id),None)
    if len(locked)!=len(dependencies) or await current(db,job)!=node:
        return waiting("validation")
    if (not doc or doc.corrections or doc.accounting_review or source_version(doc)!=node["source"]
            or doc.status not in ("needs_review","extracted","voucher_created")):
        return {"state":"done","message":"Source superseded."}
    reason=source_hold(doc,client)
    if reason:
        return {"state":"needs_attention","message":reason}
    review=await db.scalar(select(AccountingReview).filter_by(document_id=doc.id).with_for_update())
    if review and (review.tenant_id!=job.tenant_id or review.client_id!=job.client_id or review.reviewed_by
                   or review.source_reviewed_by or review.confirmed_source_hash
                   or review.state not in {"waiting_for_documents","needs_attention","preparing","awaiting_purchase"}):
        return {"state":"done","message":"Reviewer work preserved."}
    existing=(await db.scalars(select(Voucher).filter_by(tenant_id=job.tenant_id,document_id=doc.id)
                               .with_for_update())).all()
    if existing and (len(existing)!=1 or existing[0].client_id!=job.client_id or existing[0].status!="draft"
                     or existing[0].approved_entries is not None or existing[0].tally_linked_posting):
        return {"state":"done","message":"Existing voucher preserved."}
    from app.services.accounting_pipeline import prepare_document, _prepare_review, issue_state, set_review
    from app.services.accounting_jobs import recover_pending_source
    try:
        if existing:
            if not connected(client):
                return waiting("connection")
            await _prepare_review(db,doc,existing[0],client,user)
        else:
            await recover_pending_source(db,doc,user)
            if source_version(doc)!=node["source"]:
                return {"state":"done","message":"Recovered fields queued for validation."}
            await prepare_document(db,doc,user,decision=node)
    except HTTPException as exc:
        await db.rollback()
        if exc.status_code not in (400,409,422):
            raise
        doc=await db.scalar(select(Document).filter_by(id=target_id,tenant_id=tenant_id,
                                                     client_id=client_id).with_for_update())
        if not doc or (not existing and doc.status=="voucher_created") or source_version(doc)!=node["source"]:
            return {"state":"done","message":"Source changed. Recheck pending."}
        review=await db.scalar(select(AccountingReview).filter_by(document_id=doc.id).with_for_update())
        if review and (review.reviewed_by or review.source_reviewed_by or review.confirmed_source_hash
                       or review.client_id!=client_id or review.tenant_id!=tenant_id
                       or review.state not in {"waiting_for_documents","needs_attention","preparing","awaiting_purchase"}):
            return {"state":"done","message":"Review preserved."}
        message=str(exc.detail)
        state=issue_state(message)
        issues=getattr(exc,"review_issues",None) or [{"message":message}]
        if not review or (review.state,review.issues)!=(state,issues):
            await set_review(db,doc,state,issues)
        return {"state":"needs_attention","message":message}
    return {"state":"done","decision":node["version"]}
