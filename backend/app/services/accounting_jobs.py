"""Database-backed leased work. An HTTP disconnect never loses approved work."""
import asyncio
import hashlib
import logging
import uuid
from datetime import datetime,timedelta
from fastapi import HTTPException
from sqlalchemy import case,select,update,or_,and_,text,func
from sqlalchemy.orm import aliased
from sqlalchemy.exc import IntegrityError
from app.core.database import AsyncSessionLocal,engine
from app.models.accounting_work import AccountingJob
from app.models.document import Document
from app.models.voucher import Voucher
from app.models.client import Client
from app.models.user import User

logger=logging.getLogger(__name__)
LEASE=timedelta(minutes=10)

async def enqueue(db,*,tenant_id,client_id,actor_id,action,target_id,request_key):
    job=(await db.execute(select(AccountingJob).where(AccountingJob.tenant_id==tenant_id,
        AccountingJob.request_key==request_key))).scalar_one_or_none()
    if job: return job
    active_query=select(AccountingJob).where(AccountingJob.tenant_id==tenant_id,AccountingJob.action==action,
        AccountingJob.target_id==target_id,AccountingJob.state.in_(['queued','running','retry'])).with_for_update().execution_options(populate_existing=True)
    if action in ('extract','prepare'):
        active=(await db.execute(active_query)).scalar_one_or_none()
        if active:
            if action=='prepare':
                active.client_id=client_id; active.actor_id=actor_id
            if action=='prepare' and active.state=='running': active.rerun_requested=True
            return active
    job=AccountingJob(id=str(uuid.uuid4()),tenant_id=tenant_id,client_id=client_id,actor_id=actor_id,
        action=action,target_id=target_id,request_key=request_key,state='queued',attempts=0,result={},
        available_at=datetime.utcnow(),created_at=datetime.utcnow(),updated_at=datetime.utcnow())
    try:
        async with db.begin_nested():
            db.add(job); await db.flush()
    except IntegrityError:
        job=(await db.execute(select(AccountingJob).where(AccountingJob.tenant_id==tenant_id,
            AccountingJob.request_key==request_key))).scalar_one_or_none()
        if job is None and action in ('extract','prepare'):
            job=(await db.execute(active_query)).scalar_one_or_none()
            if job and action=='prepare': job.client_id=client_id; job.actor_id=actor_id
            if job and action=='prepare' and job.state=='running': job.rerun_requested=True
        if job is None: raise
    return job

async def enqueue_company_preparation(db,client_id,tenant_id,actor_id,event_key,*,selected=None,snapshot=None):
    docs=(await db.execute(select(Document).where(Document.client_id==client_id,Document.tenant_id==tenant_id,
        Document.status.in_(['extracted','needs_review','reviewed','voucher_created']),
        ~select(Voucher.id).where(Voucher.document_id==Document.id,Voucher.tenant_id==tenant_id,
            Voucher.status.in_(['posted_to_tally','synced_to_tally']),Voucher.tally_verified_at.is_not(None)).exists()))).scalars().all()
    if selected is not None:
        from app.services.review_controls import expand_dependencies
        docs = expand_dependencies(docs, selected, snapshot or {})
    for doc in docs:
        await enqueue(db,tenant_id=tenant_id,client_id=client_id,actor_id=actor_id,action='prepare',
            target_id=doc.id,request_key=f'prepare:{doc.id}:{event_key}')

def claim_statement(now):
    other=aliased(AccountingJob)
    busy=select(other.id).where(other.id!=AccountingJob.id,other.tenant_id==AccountingJob.tenant_id,
        func.coalesce(other.client_id,other.target_id)==func.coalesce(AccountingJob.client_id,AccountingJob.target_id),
        ~or_(and_(AccountingJob.action=='extract',other.action=='master_discovery'),
             and_(AccountingJob.action=='master_discovery',other.action=='extract')),
        other.state=='running',other.lease_until>now).correlate(AccountingJob).exists()
    return select(AccountingJob).where(~busy,or_(
        and_(AccountingJob.state.in_(['queued','retry']),AccountingJob.available_at<=now),
        and_(AccountingJob.state=='running',AccountingJob.lease_until<now)
    )).order_by(case((AccountingJob.action.in_(("post", "month_run")), 0), (AccountingJob.action == "extract", 1), else_=2),
        AccountingJob.available_at,AccountingJob.created_at).with_for_update(skip_locked=True).limit(1)

async def claim_job():
    async with AsyncSessionLocal() as db:
        job=(await db.execute(claim_statement(datetime.utcnow()))).scalar_one_or_none()
        if not job: return None
        job.state='running'; job.lease_token=str(uuid.uuid4()); job.lease_until=datetime.utcnow()+LEASE
        job.attempts+=1; job.updated_at=datetime.utcnow()
        await db.commit()
        return job

async def renew(job):
    while True:
        await asyncio.sleep(30)
        async with AsyncSessionLocal() as db:
            result=await db.execute(update(AccountingJob).where(AccountingJob.id==job.id,
                AccountingJob.state=='running',AccountingJob.lease_token==job.lease_token).values(lease_until=datetime.utcnow()+LEASE))
            await db.commit()
            if result.rowcount!=1: return

async def finish(job,state,result,delay=0):
    async with AsyncSessionLocal() as db:
        owned=(await db.execute(select(AccountingJob).where(AccountingJob.id==job.id,
            AccountingJob.state=='running',AccountingJob.lease_token==job.lease_token).with_for_update())).scalar_one_or_none()
        if not owned: return
        if owned.action == "extract" and state == "needs_attention":
            from app.services.subscriptions import meter
            await meter(db, owned.tenant_id, owned.target_id, event="failed")
            from app.models.document import Document
            source = (await db.execute(select(Document).where(Document.id == owned.target_id,
                Document.tenant_id == owned.tenant_id))).scalar_one_or_none()
            if source and source.status in ("uploaded", "processing"):
                source.status = "failed"
        if result.get('contention') or result.get('wait_reason'): owned.attempts=max(0,owned.attempts-1)
        if owned.action in ('prepare','master_discovery') and owned.rerun_requested:
            state='queued'; delay=0
            owned.attempts=0
        if owned.action=="catalog_read" and state in ("done","needs_attention"):
            from app.services.audit_service import log
            await log(db,"client",owned.client_id,"catalog_refresh_"+state,tenant_id=owned.tenant_id,
                      client_id=owned.client_id,actor=owned.actor_id,
                      details={"job":owned.id,"attempts":owned.attempts,
                               "verified_at":result.get("checked_at"),"ledgers":result.get("ledgers"),
                               "stock_items":result.get("stock_items")})
        owned.state=state; owned.result=result; owned.lease_token=None; owned.lease_until=None
        owned.rerun_requested=False; owned.available_at=datetime.utcnow()+timedelta(seconds=delay)
        owned.updated_at=datetime.utcnow()
        # Store the refresh with the final preparation result so closing the browser
        # or restarting the worker cannot lose the batch comparison.
        if owned.action == "prepare" and owned.client_id and state in ("done", "needs_attention"):
            pending = (await db.execute(select(AccountingJob.id).where(
                AccountingJob.tenant_id == owned.tenant_id, AccountingJob.client_id == owned.client_id,
                AccountingJob.id != owned.id, AccountingJob.action.in_(("prepare", "batch_analysis")),
                AccountingJob.state == "queued").limit(1))).first()
            if not pending:
                await enqueue(db, tenant_id=owned.tenant_id, client_id=owned.client_id,
                    actor_id=owned.actor_id, action="batch_analysis", target_id=owned.client_id,
                    request_key=f"analysis:{owned.id}:{owned.attempts}")
        await db.commit()

async def recover_pending_source(db, doc, user):
    """Persist verified source repairs independently of downstream setup failures."""
    from app.models.accounting_work import AccountingReview
    from app.services.audit_service import log
    from app.services.source_recovery import recover_source
    from app.services.party_resolution import recheck_tax_evidence

    if (doc.tenant_id != user.tenant_id or doc.status not in ("needs_review", "extracted") or doc.corrections
            or (doc.extracted_data or {}).get("source_text_method") != "pdf_text"):
        return
    client_id = doc.client_id
    company = (await db.execute(select(Client).where(
        Client.id == client_id, Client.tenant_id == doc.tenant_id))).scalar_one_or_none()
    if not company:
        return
    original = doc.extracted_data
    result = recover_source(original, company.trn)
    # Kept even when the document next stops at a company question, so a settled tax warning does not return.
    repaired = recheck_tax_evidence(original, company.trn, result)
    if repaired == original or (doc.declared_side and result.get("petty_cash_verified")
                              and doc.declared_side not in ("our_payment_voucher", "cash_payment_voucher")):
        return
    prior_side = doc.declared_side
    await db.refresh(doc, with_for_update=True)
    if (doc.client_id != client_id or doc.tenant_id != user.tenant_id or doc.extracted_data != original
            or doc.declared_side != prior_side or doc.corrections or doc.status not in ("needs_review", "extracted")):
        raise HTTPException(409, "Source changed during recovery. Refresh checks.")
    if (await db.execute(select(Voucher.id).where(Voucher.document_id == doc.id))).first():
        return
    if (await db.execute(select(AccountingReview.document_id).where(
            AccountingReview.document_id == doc.id, or_(AccountingReview.reviewed_by.is_not(None),
            AccountingReview.source_reviewed_by.is_not(None), AccountingReview.confirmed_source_hash.is_not(None))))).first():
        return
    doc.extracted_data = repaired
    doc.document_type = result.get("document_type") or doc.document_type
    if result.get("statement_review") or result.get("settlement_reference_review"):
        doc.status = "needs_review"
    doc.updated_at = datetime.utcnow()
    await log(db, "document", doc.id, "source_recovered", client_id=client_id, tenant_id=doc.tenant_id,
              actor=user.email, details={"fields": sorted(k for k in repaired if original.get(k) != repaired[k])})
    await db.commit()


async def execute_job(job):
    from app.services.accounting_pipeline import prepare_document,set_review,issue_state
    async with AsyncSessionLocal() as db:
        user=(await db.execute(select(User).where(User.id==job.actor_id))).scalar_one_or_none()
        if not user or not user.is_active or user.tenant_id!=job.tenant_id:
            raise HTTPException(403,'The requesting account is no longer authorised for this company')
        from app.services.subscriptions import subscription, require_active
        require_active(await subscription(db, job.tenant_id))
        if job.action in ("decision_prepare","catalog_read","statement_draft"):
            from app.services.decision_jobs import execute
            return await execute(db,job,user)
        if job.action == "batch_analysis":
            from app.api.v1.accounting_review import refresh_batch_analysis
            analysis = await refresh_batch_analysis(job.client_id, db, user)
            return {"state": "done", "documents": analysis["documents"],
                    "relationships": len(analysis["relationships"])}
        if job.action=='inventory_transform':
            from app.services.inventory_transformations import process
            return await process(db,job,user)
        if job.action == "autonomous_setup":
            from app.services.autonomous_setup import run_automatic
            return await run_automatic(db,job,user)
        if job.action in ('master_discovery', 'master_setup'):
            from app.services.master_workflow import process
            return await process(db, job, user)
        if job.action=='bank_match':
            from app.models.bank_reconciliation import BankReconciliation
            rec=(await db.execute(select(BankReconciliation).where(
                BankReconciliation.id==job.target_id,
                BankReconciliation.tenant_id==job.tenant_id,
                BankReconciliation.client_id==job.client_id))).scalar_one_or_none()
            if not rec or rec.status in ('completed','archived'):
                return {'state':'done','message':'Statement is closed or no longer available'}
            from app.api.v1.bank_reconciliation import refresh_reconciliation_matches
            refreshed=await refresh_reconciliation_matches(db,rec.id,job.tenant_id,user)
            return {'state':'done','matched':refreshed.get('summary',{}).get('matched',0),
                    'unmatched':refreshed.get('summary',{}).get('unmatched',0)}
        if job.action in ('extract','prepare'):
            doc=(await db.execute(select(Document).where(Document.id==job.target_id,
                Document.tenant_id==job.tenant_id))).scalar_one_or_none()
            if not doc or doc.status=='archived': return {'state':'done','message':'Source archived or unavailable'}
            if job.action=='prepare' and doc.client_id!=job.client_id:
                return {'state':'done','message':'Source moved to a different company; old preparation discarded'}
            if job.action=='extract':
                if doc.status=='voucher_created': return {'state':'done','message':'Source already has a voucher'}
                from app.api.v1.documents import _run_extraction
                await _run_extraction(doc.id)
                await db.refresh(doc)
                if doc.status=='failed':
                    transient=(doc.extracted_data or {}).get('error_type') in (
                        'RateLimitError','InternalServerError','APIConnectionError','APITimeoutError',
                        'TimeoutError','ReadTimeout','ConnectTimeout','ConnectionError')
                    if transient and job.attempts<5: raise HTTPException(503,'Extraction is temporarily unavailable. A retry is scheduled.')
                    raise HTTPException(422,'Extraction failed. Review or retry the source document.')
                if doc.client_id:
                    from app.services.master_workflow import schedule_discovery
                    await schedule_discovery(db, doc.client_id, doc.tenant_id, user.id)
                    await enqueue_company_preparation(db,doc.client_id,doc.tenant_id,user.id,job.id)
                    await db.commit()
            else:
                try:
                    await recover_pending_source(db, doc, user)
                    await prepare_document(db,doc,user)
                except Exception as exc:
                    await db.rollback()
                    if (isinstance(exc, (ConnectionError, TimeoutError)) or
                            isinstance(exc, HTTPException) and exc.status_code in (503,504)):
                        raise
                    doc=(await db.execute(select(Document).where(Document.id==job.target_id,
                        Document.tenant_id==job.tenant_id))).scalar_one()
                    message=str(exc.detail) if isinstance(exc,HTTPException) else 'Preparation could not complete. Retry or open this document for review.'
                    state=issue_state(message)
                    issues=getattr(exc,'review_issues',None)
                    if not issues and state=='waiting_for_documents':
                        issues=[{'code':'missing_support','category':'supporting_evidence','message':message}]
                    await set_review(db,doc,state,issues or [{'message':message}])
                    if not isinstance(exc,HTTPException): logger.exception('Accounting preparation failed job=%s',job.id)
                    return {'state':'needs_attention','message':message}
            return {'state':'done'}
        if job.action=='month_run':
            from app.services.month_close import advance
            return await advance(job.target_id,job.tenant_id,user)
        if job.action=='post':
            if user.role not in ('ca_admin','super_admin'): raise HTTPException(403,'An authorised administrator must request posting')
            v=(await db.execute(select(Voucher).where(Voucher.id==job.target_id,Voucher.tenant_id==job.tenant_id,
                Voucher.client_id==job.client_id))).scalar_one_or_none()
            if not v: raise HTTPException(404,'Voucher not found')
            if v.status in ('posted_to_tally','synced_to_tally') and v.tally_verified_at:
                return {'state':'done','verified':True}
            if v.status not in ('approved','queued_for_tally','posting_to_tally','verification_failed','posted_to_tally','synced_to_tally'):
                raise HTTPException(409,'Posting requires an approved, unchanged voucher')
            if v.status in ('approved','queued_for_tally') and v.purchase_jobs and not v.tally_linked_posting:
                from app.services.stock_sequence import purchase_wait_message
                waiting = await purchase_wait_message(db, v)
                if waiting:
                    return {'state':'retry','message':waiting,'waiting_for_receipts':True}
            if v.status=='posting_to_tally' and v.tally_post_started_at and v.tally_post_started_at>datetime.utcnow()-timedelta(minutes=5):
                return {'state':'retry','message':'Waiting for the previous attempt to finish before verifying its result'}
            client=(await db.execute(select(Client).where(Client.id==v.client_id,Client.tenant_id==job.tenant_id))).scalar_one()
            source=None
            if job.approved_fingerprint:
                from app.services.accounting_pipeline import proposal_fingerprint
                source=(await db.execute(select(Document).where(Document.id==v.document_id,
                    Document.tenant_id==job.tenant_id,Document.client_id==client.id))).scalar_one_or_none()
                if not source or proposal_fingerprint(source,v,client,for_posting=True)!=job.approved_fingerprint:
                    raise HTTPException(409,'The approved accounting or company connection changed. A new review is required before posting.')
                if v.status in ('approved','queued_for_tally'):
                    from app.services.accounting_pipeline import validate_proposal
                    await validate_proposal(db,source,v,client,live=False)
            if client.connector_id:
                from app.core.tally_tunnel import tunnel_manager
                if not tunnel_manager.is_connected(client.connector_id) or not tunnel_manager.tally_alive(client.connector_id):
                    return {'state':'retry','message':'Waiting for the Tally connection'}
            from app.services.accounting_pipeline import verify_company_identity
            company=await verify_company_identity(client,v.voucher_date)
            retry_as_new=False
            if v.status in ('verification_failed','posting_to_tally','synced_to_tally','posted_to_tally') and not v.tally_voucher_id and not v.tally_linked_posting:
                # A response can be lost after Tally assigns its native ID.
                # Recover a unique business reference only after a full read-back;
                # an uncertain lookup is never permission for another import.
                from app.services.native_duplicates import find_native_duplicates
                from app.api.v1.vouchers import _verify_tally_voucher
                from app.services.trading_details import normalize_receipt_notes
                matches=await find_native_duplicates(client,v,company,for_recovery=True)
                matches=[match for match in matches if (match.get('date') or '').replace('-','')==v.voucher_date.strftime('%Y%m%d')]
                if not matches and v.status=='verification_failed' and v.bill_ref and job.request_key.startswith('resend:'):
                    # An administrator asked to resume. The posting path repeats these absence
                    # checks and refuses while an earlier request could still arrive in Tally.
                    from app.api.v1.vouchers import POSTING_STALE_AFTER
                    if v.tally_post_attempt_id and datetime.utcnow()-v.updated_at<POSTING_STALE_AFTER:
                        return {'state':'retry','message':'Waiting a few minutes to be sure Tally did not receive the earlier attempt'}
                    retry_as_new=True
                elif not matches or len(matches)>10: raise HTTPException(409,'The existing posting has no unique verifiable Tally identity. Reconcile it in Tally before retrying; no new entry was sent.')
                proved=[]
                for match in matches if not retry_as_new else ():
                    proof=await _verify_tally_voucher(client,client.tally_company,str(v.id),v.voucher_date,
                        entries=v.approved_entries or v.ledger_entries or [],narration=v.narration or '',
                        bill_ref=v.bill_ref,reference_invoice=v.reference_invoice,stock_items=v.stock_items,
                        dispatch_details=getattr(v,'dispatch_details',None),
                        invoice_subtype=v.invoice_subtype,voucher_type=v.voucher_type,tally_master_id=match['master_id'],
                        delivery_notes=None if v.voucher_type=='Purchase' else v.delivery_notes,
                        receipt_notes=normalize_receipt_notes(v.receipt_notes or (v.delivery_notes if v.voucher_type=='Purchase' else [])))
                    if proof.get('verified'): proved.append((match['master_id'],proof))
                if len(proved)!=1 and not retry_as_new: raise HTTPException(409,'The matching Tally entries cannot be uniquely verified against the approved accounting. Reconcile them before retrying; nothing was changed.')
                if proved:
                    native_id,proof=proved[0]
                    assigned=(await db.execute(select(Voucher.id).where(Voucher.tenant_id==job.tenant_id,
                        Voucher.client_id==client.id,Voucher.id!=v.id,Voucher.tally_voucher_id==native_id,
                        Voucher.tally_verified_at.is_not(None)))).first()
                    if assigned: raise HTTPException(409,'This Tally entry is already linked to another verified voucher. Review the duplicate source.')
                    v.status='verification_failed'; v.tally_voucher_id=native_id; v.tally_company=client.tally_company
                    from app.services.audit_service import log as audit_log
                    await audit_log(db,'voucher',v.id,'native_identity_recovered',client_id=client.id,
                        tenant_id=client.tenant_id,actor=user.email,details={'native_master_id':native_id,'verification':proof,'write_sent':False})
                    await db.commit()
            if v.status in ('approved','queued_for_tally') and v.logistics_mode=='linked_notes' and v.document_id:
                if source is None:
                    source=(await db.execute(select(Document).where(Document.id==v.document_id,
                        Document.tenant_id==job.tenant_id,Document.client_id==client.id))).scalar_one()
                from app.services.accounting_pipeline import verify_supporting_snapshot
                await verify_supporting_snapshot(db,source,v,client)
            if v.status in ('approved','queued_for_tally') and not v.tally_linked_posting:
                from app.services.native_duplicates import find_native_duplicates
                matches=await find_native_duplicates(client,v,company)
                if matches:
                    if len(matches)!=1 or not matches[0]['ours']:
                        raise HTTPException(409,'Tally already contains a matching entry. Review it before requesting another posting.')
                    v.status='verification_failed'; v.tally_voucher_id=matches[0]['master_id']; v.tally_company=client.tally_company
                    from app.services.audit_service import log as audit_log
                    await audit_log(db,'voucher',v.id,'native_duplicate_recovery_selected',client_id=client.id,
                        tenant_id=client.tenant_id,actor=user.email,details={'native_master_id':v.tally_voucher_id,'write_sent':False})
                    await db.commit()
            from app.api.v1.vouchers import post_voucher_to_tally
            result=await post_voucher_to_tally(v.id,client.tally_company,client.tally_host or 'localhost',
                client.tally_port or 9000,not retry_as_new and v.status in ('posting_to_tally','verification_failed','posted_to_tally','synced_to_tally'),db,user,
                retry_as_new=retry_as_new)
            if result.get('queued') or result.get('offline'):
                return {'state':'retry','message':'Waiting for the Tally connection'}
            if result.get('verified') or result.get('verification',{}).get('verified'):
                from app.services.month_close import running, wake
                # An approved month rechecks what waits for this entry by itself, and everything else once at the end.
                if not await running(db, client):
                    await enqueue_company_preparation(db,client.id,job.tenant_id,user.id,job.id)
                await wake(db,client,user.id)
                await db.commit()
                return {'state':'done','verified':True}
            if result.get('busy') and job.attempts<10:
                return {'state':'retry','message':str(result.get('error')),'delay':5}
            if result.get('status')=='verification_failed' and job.attempts<3:
                return {'state':'retry','message':'Checking the existing Tally posting before any further write'}
            error=str(result.get('error') or '')
            message=('Tally did not accept this entry. Open the full voucher to review its posting exception.'
                if '<' in error and '>' in error else error or 'Posting needs accountant review')
            return {'state':'needs_attention','message':message,'diagnostic':error[:2000]}
        raise HTTPException(422,'Unknown accounting work action')

async def post_reusing_answers(job):
    """Entries of one approved month share what Tally already answered. Anything but success starts afresh."""
    from types import SimpleNamespace
    from app.core.tally_reuse import forget, posting
    from app.models.posting_run import PostingRun
    async with AsyncSessionLocal() as db:
        run=(await db.execute(select(PostingRun.id).where(PostingRun.tenant_id==job.tenant_id,PostingRun.client_id==job.client_id,
            PostingRun.state=='running').limit(1))).scalars().first()
    done=False
    try:
        with posting(run or job.id): result=await execute_job(job)
        done=result.get('state')=='done'
        return result
    finally:
        if not done: forget(SimpleNamespace(id=job.client_id,tally_company=None),masters=True)

async def run_owned_job(job):
    lock_key=int.from_bytes(hashlib.sha256((f'discover:{job.tenant_id}:{job.client_id or job.target_id}' if job.action=='master_discovery' else f'{job.tenant_id}:{job.client_id or job.target_id}').encode()).digest()[:8],'big',signed=True)
    async with engine.connect() as connection:
        locked=await connection.scalar(text('SELECT pg_try_advisory_lock(:key)'),{'key':lock_key})
        if not locked: return {'state':'retry','contention':True,'message':'Company work is already running'}
        try:
            if job.action == 'post':
                return await post_reusing_answers(job)
            return await execute_job(job)
        finally:
            try: await asyncio.shield(connection.execute(text('SELECT pg_advisory_unlock(:key)'),{'key':lock_key}))
            except BaseException:
                # A pooled connection must never keep a session-level lock.
                await connection.invalidate()
                raise

async def work_once():
    job=await claim_job()
    if not job: return False
    heartbeat=asyncio.create_task(renew(job))
    operation=asyncio.create_task(asyncio.wait_for(run_owned_job(job),timeout=480))
    try:
        finished,_=await asyncio.wait({heartbeat,operation},return_when=asyncio.FIRST_COMPLETED)
        if heartbeat in finished:
            await heartbeat
            raise RuntimeError('Accounting job lease ownership was lost')
        result=await operation
        delay = result.get("delay") or {"validation":10, "connection":120, "month":5}.get(result.get("wait_reason"),60)
        await finish(job,result.get('state','done'),result,delay if result.get('state')=='retry' else 0)
    except asyncio.CancelledError:
        # Leave the lease in place. Restart recovery claims it after expiry.
        raise
    except Exception as exc:
        operation.cancel()
        await asyncio.gather(operation,return_exceptions=True)
        if (job.action in ("prepare","catalog_read","decision_prepare","master_discovery","statement_draft","autonomous_setup")
                and (isinstance(exc,ConnectionError) or isinstance(exc,TimeoutError)
                     and exc.__cause__ is None and str(exc))):
            from app.services.decision_jobs import waiting
            await finish(job,"retry",waiting("connection"),120)
            return True
        logger.exception('Accounting job failed id=%s action=%s',job.id,job.action)
        transient=isinstance(exc,(ConnectionError,TimeoutError)) or isinstance(exc,HTTPException) and exc.status_code in (503,504)
        state='retry' if transient and (job.action=='post' or job.attempts<5) else 'needs_attention'
        message=str(exc.detail) if isinstance(exc,HTTPException) else 'The operation could not complete. Retry from the review queue.'
        await finish(job,state,{'message':message},min(300,30*job.attempts))
    finally:
        heartbeat.cancel()
        operation.cancel()
        await asyncio.gather(heartbeat,operation,return_exceptions=True)
    return True

async def run_accounting_worker():
    while True:
        try:
            if not await work_once(): await asyncio.sleep(3)
        except asyncio.CancelledError: raise
        except Exception:
            logger.exception('Accounting worker poll failed')
            await asyncio.sleep(5)
