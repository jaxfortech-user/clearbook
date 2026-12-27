"""Schedule preparation only under a prior, still active company work request."""
from datetime import datetime, timezone, timedelta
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
    try:
        checked = datetime.fromisoformat(setup["checked_at"])
        if not checked.tzinfo:
            checked = checked.replace(tzinfo=timezone.utc)
        return checked <= now - timedelta(hours=6) or checked > now + timedelta(minutes=5)
    except (TypeError, KeyError, ValueError):
        return True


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
    needs_refresh = refresh_due(client,now) and bool(docs)
    if not candidates and not needs_refresh:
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
    if needs_refresh and actors:
        await enqueue(db,tenant_id=client.tenant_id, client_id=client.id,actor_id=next(iter(actors.values())),
                      action="catalog_read",target_id=client.id,
                      request_key="catalog:"+digest([client.id,client.tally_company,
                          client.tally_setup["company_guid"],int(now.timestamp())//21600]))
    if not candidates:
        return
    excluded = set((await db.scalars(select(Voucher.document_id).where(
        Voucher.tenant_id==client.tenant_id,Voucher.client_id==client.id,
        Voucher.status!="draft"))).all())
    for key in sorted((candidates & actors.keys()) - excluded):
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


async def execute(db,job,user):
    if user.role not in ("ca_admin","ca_staff") or user.tenant_id!=job.tenant_id or not user.is_active:
        raise HTTPException(403,"Company preparation permission required.")
    client=await db.scalar(select(Client).filter_by(id=job.client_id,tenant_id=job.tenant_id,is_active=True))
    if not client:
        return {"state":"done","message":"Workspace no longer active."}
    if job.action=="catalog_read":
        from app.services.company_setup import refresh_company
        from app.services.linked_tally import LinkedPostingError
        if not refresh_due(client,datetime.now(timezone.utc)):
            return {"state":"done"}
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
        return {"state":"done","checked_at":catalog["synced_at"]}
    tenant_id, client_id, target_id = job.tenant_id, job.client_id, job.target_id
    node=await current(db,job)
    if not node:
        raise HTTPException(503,"Waiting for a fresh decision.")
    if node["holds"] or not job.request_key.startswith("decision:"+node["version"]+":"):
        return {"state":"done","message":"Decision superseded or blocked."}
    dependencies={target_id,*(e[1] for e in node["edges"] if e[0]!="bank_transaction")}
    locked=(await db.scalars(select(Document).where(Document.tenant_id==tenant_id,
        Document.client_id==client_id,Document.id.in_(dependencies)).order_by(Document.id)
        .with_for_update())).all()
    doc=next((d for d in locked if d.id==target_id),None)
    if len(locked)!=len(dependencies) or await current(db,job)!=node:
        raise HTTPException(503,"Dependencies changed during preparation. Waiting for fresh evidence.")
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
