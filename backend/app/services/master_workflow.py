"""Company discovery and approved, recoverable setup on the accounting worker."""
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select

from app.models.accounting_work import AccountingJob
from app.models.client import Client
from app.models.document import Document
from app.models.tally_setup_job import TallySetupJob
from app.services import ledger_import, master_import
from app.services.accounting_jobs import enqueue, enqueue_company_preparation
from app.services.master_proposals import generate

ACTIVE = ("queued", "running", "retry")


async def after_connection(db, client, user):
    """The connecting accountant authorizes discovery only, including for an empty workspace."""
    if (getattr(user,"role",None) in {"ca_admin","ca_staff"} and getattr(user,"is_active",False)
            and client.tenant_id and user.tenant_id==client.tenant_id):
        await db.flush()
        await schedule_discovery(db,client.id,client.tenant_id,user.id)


async def schedule_discovery(db, client_id, tenant_id, actor_id):
    # Serialize bursts of uploads without storing invoice data on queue records.
    client = (await db.execute(select(Client).where(Client.id == client_id,
        Client.tenant_id == tenant_id).with_for_update())).scalar_one_or_none()
    if not client or not client.is_active:
        return
    active = (await db.execute(work_query(client, "master_discovery").where(
        AccountingJob.state.in_(ACTIVE)).with_for_update())).scalar_one_or_none()
    if active:
        if active.state == "running":
            active.rerun_requested = True
        elif active.state == "retry":
            active.available_at = datetime.utcnow()
        active.actor_id = actor_id
        return
    await enqueue(db, tenant_id=tenant_id, client_id=client_id, actor_id=actor_id,
                  action="master_discovery", target_id=client_id, request_key=f"discover:{uuid4()}")


def work_query(client, action):
    return select(AccountingJob).where(AccountingJob.client_id == client.id,
        AccountingJob.tenant_id == client.tenant_id, AccountingJob.action == action
        ).order_by(AccountingJob.created_at.desc(), AccountingJob.id.desc()).limit(1)


async def status(db, client):
    result = {}
    for action in ("master_discovery", "master_setup", "autonomous_setup"):
        job = (await db.execute(work_query(client, action))).scalar_one_or_none()
        if job:
            result[action] = dict(id=job.id, state=job.state, message=(job.result or {}).get("message"),
                                  updated=job.updated_at.isoformat(), target=job.target_id)
    return result


async def queue_batch(db, client, user, proposal, master_plan, saved, sources, chart_plan, csv, snapshot, approval, authority=None):
    if user.tenant_id != client.tenant_id:
        raise HTTPException(403, "Use a company administrator from this tenant for background setup.")
    active = (await db.execute(work_query(client, "master_setup").where(
        AccountingJob.state.in_(ACTIVE)))).scalar_one_or_none()
    if active:
        raise HTTPException(409, "An approved setup is already running for this company.")
    children = []
    if master_plan:
        child = await master_import.reserve_import(db, client, master_plan, saved, user.email,
                                                   sources=sources, commit=False)
        children.append(child["id"])
    if chart_plan:
        child = await ledger_import.review(db, client, user, csv, chart_plan["review_key"],
                                           snapshot=snapshot, commit=False)
        children.append(child["id"])
    from app.services.review_controls import affected_documents
    payload = dict(kind="automatic_setup", company=client.tally_company, children=children,
                   affected=affected_documents(proposal, master_plan, chart_plan),
                   source_versions=proposal["source_versions"],
                   generation_key=proposal["generation_key"], approval=approval, actor=user.id)
    if authority:
        payload["automation_authority"]=authority
    batch = TallySetupJob(id=str(uuid4()), tenant_id=client.tenant_id, client_id=client.id,
        company_guid=proposal["company_guid"], request_key=ledger_import.fingerprint(payload),
        payload=payload, state="pending", progress={})
    existing = (await db.execute(select(TallySetupJob).where(TallySetupJob.client_id == client.id,
        TallySetupJob.tenant_id == client.tenant_id, TallySetupJob.company_guid == batch.company_guid,
        TallySetupJob.request_key == batch.request_key))).scalar_one_or_none()
    if existing:
        raise HTTPException(409, "This selection was already approved. Check setup history.")
    db.add(batch)
    await db.flush()
    job = await enqueue(db, tenant_id=client.tenant_id, client_id=client.id, actor_id=user.id,
                        action="master_setup", target_id=batch.id, request_key="masters:" + batch.id)
    job.approved_fingerprint = batch.request_key
    await ledger_import.audit(db, client, user, "automatic_setup_approved", {"batch": batch.id, **payload})
    await db.commit()
    return {"id": job.id, "state": job.state, "target": batch.id}


async def locked_setup(db, client, target, guid):
    row = (await db.execute(select(TallySetupJob).where(TallySetupJob.tenant_id == client.tenant_id,
        TallySetupJob.client_id == client.id, TallySetupJob.company_guid == guid,
        TallySetupJob.id == target).with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    if not row:
        raise HTTPException(409, "The approved setup no longer matches this company.")
    return row


async def process(db, work, user):
    query = select(Client).where(Client.id == work.client_id, Client.tenant_id == work.tenant_id)
    # Read-only discovery can wait for a connector without locking out upload
    # completion. Approved master writes retain the company row lock.
    if work.action != "master_discovery":
        query = query.with_for_update()
    client = (await db.execute(query)).scalar_one_or_none()
    if not client or not client.is_active:
        raise HTTPException(409, "Company is unavailable.")
    if work.action == "master_discovery":
        connector = getattr(client,"connector_id",None)
        try:
            plan, catalog, ledgers, _ = await generate(db, client, user, discovery=True)
        except HTTPException:
            raise
        except (ConnectionError, TimeoutError):
            raise
        except Exception as exc:
            raise HTTPException(503, "Cannot read Tally. Check the connector and refresh discovery.") from exc
        # Reuse this job's verified read. A reconnect or a newer catalog wins.
        await db.refresh(client,with_for_update=True)
        setup=client.tally_setup or {}
        if (not client.is_active or client.tenant_id!=work.tenant_id or connector!=getattr(client,"connector_id",None) or
                setup.get("company_guid")!=catalog["company_guid"] or
                client.tally_company!=catalog["company"]):
            raise HTTPException(409,"Company changed during master discovery. Refresh again.")
        if catalog.get("synced_at") and catalog["synced_at"] > (setup.get("checked_at") or ""):
            from app.services.master_catalog import build_setup, attach_chart
            attach_chart(catalog, ledgers)
            client.tally_setup = build_setup(client, catalog)
            client.tally_last_sync = datetime.utcnow()
            await db.commit()
        from app.services.autonomous_setup import valid_grant
        grant=await valid_grant(db,client)
        if grant:
            await enqueue(db,tenant_id=client.tenant_id,client_id=client.id,actor_id=grant.actor_id,
                action="autonomous_setup",target_id=client.id,request_key="autonomous:"+str(uuid4()))
            await db.commit()
        counts = (len(plan["parties"]), len(plan["items"]), len(plan["warnings"]))
        return {"state": "done", "generation_key": plan["generation_key"],
                "message": "%s parties · %s stock items · %s exceptions" % counts}

    guid = (client.tally_setup or {}).get("company_guid")
    ledger_import.guard(client, user, guid)
    batch = await locked_setup(db, client, work.target_id, guid)
    payload = batch.payload
    if (payload.get("kind") != "automatic_setup" or payload["company"] != client.tally_company
            or payload["actor"] != user.id or ledger_import.fingerprint(payload) != batch.request_key
            or batch.request_key != work.approved_fingerprint):
        raise HTTPException(409, "Approval no longer matches this operation.")
    if batch.state == "verified":
        return {"state": "done", "message": "Masters verified. Voucher preparation queued."}
    if payload.get("automation_authority"):
        from app.services.autonomous_setup import assert_authority
        await assert_authority(db,client,user,payload["automation_authority"])
    versions = payload["source_versions"]
    if versions:
        current = (await db.execute(select(Document.id, Document.updated_at).where(
            Document.client_id == client.id, Document.tenant_id == client.tenant_id,
            Document.id.in_(versions.keys()), Document.status.notin_(["archived", "failed", "processing", "uploaded"])
        ))).all()
        if {pk: updated.isoformat() for pk, updated in current} != versions:
            raise HTTPException(409, "Source documents changed after approval. Generate and review the remaining masters again.")
    for index, child_id in enumerate(payload["children"]):
        child = await locked_setup(db, client, child_id, guid)
        if child.state == "verified":
            continue
        if ledger_import.fingerprint(child.payload) != child.request_key:
            raise HTTPException(409, "Approved masters changed. Review again.")
        if child.payload["kind"] == "master_import":
            result = await master_import.advance_import(db, client, child, user)
        elif child.payload["kind"] == "ledger_import":
            result = await ledger_import.advance(db, client, user, child)
        else:
            raise HTTPException(409, "Unexpected setup step.")
        if result["state"] not in ("pending", "verified"):
            return {"state": "needs_attention", "message": result["progress"].get("error") or "Check setup history."}
        # Each checkpoint commits independently. Reacquire identity and locks on the next claim.
        if child.payload["kind"] == "master_import":
            count = result["progress"].get("party_import", {}).get("count", 0)
            checked = sum(result["progress"].get(name["name"].casefold(), {}).get("state") == "verified"
                          for name in child.payload["items"])
            detail = f"{count}/{len(child.payload['parties'])} parties · {checked}/{len(child.payload['items'])} items"
        else:
            detail = f"{result['progress'].get('count', 0)}/{len(child.payload['rows'])} ledgers"
        return {"state": "queued", "message": f"Step {index + 1}/{len(payload['children'])} · {detail}"}
    await enqueue_company_preparation(db, client.id, client.tenant_id, user.id, batch.id,
                                      selected=payload.get("affected"), snapshot=versions)
    # The approved steps verified their own writes. Re-read the full catalog
    # instead of using the pre-approval snapshot for subsequent decisions.
    client.tally_setup = {**client.tally_setup, "refresh_requested":datetime.now(timezone.utc).isoformat()}
    batch.state = "verified"
    batch.progress = {"prepared": True}
    await ledger_import.audit(db, client, user, "automatic_setup_verified",
                              {"batch": batch.id, "voucher_preparation": "queued"})
    await db.commit()
    return {"state": "done", "message": "Masters verified. Voucher preparation queued for Accounting Review."}


async def retry(db, client, user, job_id):
    ledger_import.guard(client, user, (client.tally_setup or {}).get("company_guid"))
    job = (await db.execute(work_query(client, "master_setup").with_for_update())).scalar_one_or_none()
    if not job or job.id != job_id or job.actor_id != user.id or job.state != "needs_attention":
        raise HTTPException(409, "Only the original approver can resume the latest paused setup.")
    job.state, job.attempts, job.result, job.available_at = "queued", 0, {}, datetime.utcnow()
    await ledger_import.audit(db, client, user, "automatic_setup_resumed", {"batch": job.target_id})
    await db.commit()
    return {"id": job.id, "state": job.state}
