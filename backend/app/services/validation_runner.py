"""Database-backed validation worker. Never retry an interrupted paid call automatically."""
import asyncio
import hashlib
import logging
import tempfile
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import select, update

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models.validation import ValidationRun as Run
from app.models.user import User
from app.models.voucher import Voucher
from app.services.subscriptions import require_active, subscription
from app.services.validation import STAGES, approval, check, event, key_for, manifest, originals
from scripts.benchmark_capture import capture, freeze, journal, observe, unavailable
from scripts.benchmark_metrics import evaluate

log=logging.getLogger(__name__)


async def claim():
    async with AsyncSessionLocal() as db:
        now=datetime.utcnow()
        stale=await db.scalars(select(Run).where(Run.state=="running",
            Run.updated<now-timedelta(minutes=10)).limit(10).with_for_update(skip_locked=True))
        for r in stale:
            r.state,r.lease="failed",None
            event(r,"system","interrupted","Check usage before starting another run. No automatic retry.")
        r=await db.scalar(select(Run).where(Run.state=="queued").order_by(Run.updated)
                          .limit(1).with_for_update(skip_locked=True))
        if r:
            r.lease=str(uuid.uuid4())
            r.state="running"
            event(r,"system","running")
        await db.commit()
        return r


async def progress(run,n):
    async with AsyncSessionLocal() as db:
        result=await db.execute(update(Run).where(Run.id==run.id,Run.tenant_id==run.tenant_id,
            Run.state=="running",Run.lease==run.lease).values(updated=datetime.utcnow(),progress=n))
        check(result.rowcount==1,"Run stopped.")
        await db.commit()


def source_bytes(doc):
    from app.api.v1.documents import _s3_client
    stream=_s3_client().get_object(Bucket=settings.S3_BUCKET_NAME,Key=doc.s3_key)["Body"]
    try:
        data=stream.read(25*1024*1024+1)
    finally:
        stream.close()
    check(len(data)<=25*1024*1024 and hashlib.sha256(data).hexdigest()==doc.content_hash,
          "File identity changed.")
    return data


def extract(data,ext,tokens):
    from app.services.ai_extraction_service import extract_document,measure_extraction
    with tempfile.TemporaryDirectory() as folder:
        path=Path(folder)/("source."+ext)
        path.write_bytes(data)
        return measure_extraction(extract_document,str(path),tokens)


async def fresh(run,doc):
    from app.services.subscriptions import meter
    check(doc.file_type in ("pdf","jpg","jpeg","png","webp"),"Unsupported format.")
    data=await asyncio.to_thread(source_bytes,doc)
    usage=str(uuid.uuid4())
    tokens=[0,0]
    async with AsyncSessionLocal() as db:
        check(await db.scalar(select(Run.id).where(Run.id==run.id,Run.lease==run.lease,
            Run.state=="running").with_for_update()),"Run stopped.")
        await meter(db,run.tenant_id,usage,data=data,ext=doc.file_type)
        await meter(db,run.tenant_id,usage,event="attempt")
        await db.commit()
    state="failed"
    try:
        answer=await asyncio.to_thread(extract,data,doc.file_type,tokens)
        if not answer.get("document_type") or answer.get("error"):
            return unavailable(doc.content_hash,"incomplete_response")
        observation=observe(doc.content_hash,answer)
        state="used"
        return observation
    except Exception:
        return unavailable(doc.content_hash,"provider_failed")
    finally:
        async with AsyncSessionLocal() as db:
            await meter(db,run.tenant_id,usage,event=state,tokens=tokens)
            await db.commit()


async def live(client,docs,tick):
    """Only inspect postings associated with selected documents, never send an import."""
    from app.api.v1.vouchers import _verify_tally_voucher
    from app.services.linked_tally import TallyGateway,txt
    async with AsyncSessionLocal() as db:
        vs=(await db.scalars(select(Voucher).where(Voucher.tenant_id==client.tenant_id,
            Voucher.client_id==client.id,Voucher.document_id.in_(list(docs)),
            Voucher.status.in_(["posted_to_tally","synced_to_tally"])))).all()
    today=datetime.utcnow().date()
    gateway=TallyGateway(client,client.tally_company,today,today)
    guid=(client.tally_setup or {}).get("company_guid")
    async def confirm():
        node=await gateway.object("Company",client.tally_company,["Name","GUID"])
        check(guid and txt(node,"GUID")==guid,"Connected Tally company changed.")
    await confirm()
    result=[]
    for doc in docs.values():
        await tick()
        row=observe(doc.content_hash,{})
        for v in vs:
            if v.document_id!=doc.id:
                continue
            if not v.approved_entries or (v.tally_company and v.tally_company!=client.tally_company):
                row.exclusions.append("posting_identity_unavailable")
                continue
            purchase=v.voucher_type.lower()=="purchase"
            verified=await _verify_tally_voucher(client,client.tally_company,v.id,v.voucher_date,
                entries=v.approved_entries,narration=v.narration or "",bill_ref=v.bill_ref,
                voucher_number=v.voucher_number,reference_invoice=v.reference_invoice,stock_items=v.stock_items,
                invoice_subtype=v.invoice_subtype,voucher_type=v.voucher_type,tally_master_id=v.tally_voucher_id,
                delivery_notes=None if purchase else v.delivery_notes,
                receipt_notes=v.receipt_notes or (v.delivery_notes if purchase else []),validation_only=True,
                dispatch_details=getattr(v,"dispatch_details",None))
            if verified.get("verified") is True:
                row.vouchers.append(journal(v,v.approved_entries))
            else:
                row.exclusions.append("live_readback_failed")
                row.exclusions.extend("mismatch_"+k for k,val in verified.get("checks",{}).items() if not val)
        result.append(row)
    await confirm()
    return result


def score_group(run,group,stage,snap):
    key=key_for(run,group,stage)
    output=evaluate(manifest(run,group),key,snap,focus=stage if stage in ("accounting","tally") else "all")
    output["assessment"]=stage
    output["company"]=group["id"]
    # Return only assessment columns. Never expose internal notes, raw OCR or connector data.
    output["observations"]={o.sha256:dict(status=o.status,exclusions=o.exclusions,
        fields={k:o.fields.get(k) for k in key.fields} if stage not in ("accounting","tally") else {},
        rows={t:[{k:r.get(k) for k in cols} for r in o.rows.get(t,[])]
              for t,cols in key.rows.items()} if stage not in ("accounting","tally") else {},
        confidence={k:v for k,v in o.confidence.items() if k in key.fields} if stage not in ("accounting","tally") else {},
        issues=o.issues,links=[e.model_dump() for e in o.suggested],
        vouchers=[v.model_dump() for v in o.vouchers]) for o in snap.documents}
    return output


async def execute(run):
    check(run.pin==approval(run) and run.release==settings.RELEASE_SHA,"Run version changed.")
    stages=STAGES[run.mode]
    completed=0
    reports=[]
    requester=next(e["actor"] for e in run.events if e["action"]=="start")
    if "provider" in stages:
        check(any(e["action"]=="paid extraction authorized" and e["actor"]==requester
                  for e in run.events), "Provider authorization unavailable.", 403)
    async def tick():
        nonlocal completed
        await progress(run,min(99,int(completed*100/(run.total*len(stages)))))
        completed+=1
    for stage in stages:
        for group in run.sources:
            await progress(run,int(completed*100/(run.total*len(stages))))
            async with AsyncSessionLocal() as db:
                require_active(await subscription(db,run.tenant_id))
                check(await db.scalar(select(User.id).where(User.tenant_id==run.tenant_id,User.id==requester,
                    User.is_active.is_(True),User.role=="ca_admin")),"Administrator authorization changed.")
                client,docs=await originals(db,run.tenant_id,group)
            scope=manifest(run,group)
            if stage=="provider":
                rows=[]
                for doc in docs.values():
                    await tick()
                    rows.append(await fresh(run,doc))
                snap=freeze(scope,"provider",run.release,"gpt-4o",rows)
            elif stage=="tally":
                before=completed
                try:
                    rows=await live(client,docs,tick)
                except Exception as exc:
                    log.warning("Tally evidence unavailable (%s)",type(exc).__name__)
                    rows=[unavailable(d.content_hash,"tally_unavailable_or_identity_changed") for d in docs.values()]
                    completed=before+len(docs)
                snap=freeze(scope,"current",run.release,"live-tally-readback",rows)
            else:
                snap=await capture(scope,"first_pass" if stage=="first_pass" else "current",
                                   run.release,"stored-unknown")
                completed+=len(docs)
            reports.append(await asyncio.to_thread(score_group,run,group,stage,snap))
    return dict(passed=all(x["passed"] for x in reports),results=reports)


async def process(run):
    report=None
    try:
        report=await execute(run)
        message="All checks passed." if report["passed"] else "Review discrepancies or insufficient evidence."
    except Exception as exc:
        log.warning("Validation %s stopped (%s)",run.id,type(exc).__name__)
        message="Check access, originals and connections. Review usage before creating a new run."
        if isinstance(exc,HTTPException) and exc.status_code in (402,429):
            message="Processing limit reached. Review subscription and usage."
    async with AsyncSessionLocal() as db:
        r=await db.scalar(select(Run).where(Run.id==run.id,Run.tenant_id==run.tenant_id,
            Run.state=="running",Run.lease==run.lease).with_for_update())
        if r:
            r.state="complete" if report else "failed"
            r.lease=None
            r.report=report
            if report:
                r.progress=100
            event(r,"system",r.state,message)
            await db.commit()


async def validation_worker():
    while True:
        try:
            run=await claim()
            if run:
                await process(run)
                continue
        except Exception as exc:
            log.error("Validation queue unavailable (%s)",type(exc).__name__)
        await asyncio.sleep(4)
