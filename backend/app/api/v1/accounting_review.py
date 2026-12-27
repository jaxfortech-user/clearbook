"""Company review queue and version-bound batch approval."""
import uuid
import logging
import hashlib
import json
from datetime import datetime
from fastapi import APIRouter,Depends,HTTPException,Query
from pydantic import BaseModel,Field
from sqlalchemy import select,func,case,and_,or_,update
from app.core.database import get_db,AsyncSessionLocal
from app.core.deps import get_current_user,tenant_filter
from app.models.client import Client
from app.models.document import Document
from app.models.voucher import Voucher
from app.models.accounting_work import AccountingReview,AccountingJob,DocumentRelationship
from app.services.accounting_jobs import enqueue,enqueue_company_preparation
from app.services.accounting_pipeline import proposal_fingerprint,source_fingerprint,validate_proposal,POSTED,REVIEWABLE
from app.services.audit_service import log as audit_log

router=APIRouter()
logger=logging.getLogger(__name__)

QUEUE_STATES={'all',*REVIEWABLE,'needs_attention','waiting_for_documents','preparing','posting','posted','supporting_document','unprepared'}

def queue_selection(client):
    latest_voucher=(select(Voucher.id).where(Voucher.document_id==Document.id,
        Voucher.tenant_id==client.tenant_id,Voucher.client_id==client.id)
        .order_by(case((Voucher.status.in_(['rejected','cancelled_in_tally']),1),else_=0),
            Voucher.created_at.desc(),Voucher.id.desc()).limit(1).correlate(Document).scalar_subquery())
    latest_post=(select(AccountingJob.state).where(AccountingJob.tenant_id==client.tenant_id,
        AccountingJob.client_id==client.id,AccountingJob.target_id==Voucher.id,AccountingJob.action=='post')
        .order_by(AccountingJob.created_at.desc(),AccountingJob.id.desc()).limit(1).correlate(Voucher).scalar_subquery())
    preparing=select(AccountingJob.id).where(AccountingJob.tenant_id==client.tenant_id,
        AccountingJob.client_id==client.id,AccountingJob.target_id==Document.id,
        AccountingJob.action.in_(['extract','prepare']),AccountingJob.state.in_(['queued','retry','running'])).correlate(Document).exists()
    latest_extraction=(select(AccountingJob.state).where(AccountingJob.tenant_id==client.tenant_id,
        AccountingJob.target_id==Document.id,AccountingJob.action=='extract').order_by(
            AccountingJob.created_at.desc(),AccountingJob.id.desc()).limit(1).correlate(Document).scalar_subquery())
    stale=and_(AccountingReview.state.in_(REVIEWABLE),or_(
        Voucher.updated_at>AccountingReview.updated_at,Document.updated_at>AccountingReview.updated_at,
        client.updated_at>AccountingReview.updated_at))
    state=case(
        (and_(Voucher.status.in_(POSTED),Voucher.tally_verified_at.is_not(None)),'posted'),
        (latest_post=='needs_attention','needs_attention'),
        (Voucher.status.in_(['approved','queued_for_tally','posting_to_tally']),'posting'),
        (or_(Voucher.status=='verification_failed',Voucher.status.in_(POSTED)),'needs_attention'),
        (and_(Document.status.in_(['uploaded','processing']),latest_extraction=='needs_attention'),'needs_attention'),
        (or_(Document.status.in_(['uploaded','processing']),preparing),'preparing'),
        (Document.status=='failed','needs_attention'),(stale,'needs_attention'),
        else_=func.coalesce(AccountingReview.state,'unprepared'))
    query=(select(Document).outerjoin(AccountingReview,and_(AccountingReview.document_id==Document.id,
        AccountingReview.tenant_id==client.tenant_id,AccountingReview.client_id==client.id)).outerjoin(Voucher,Voucher.id==latest_voucher)
        .where(Document.tenant_id==client.tenant_id,Document.client_id==client.id,Document.status!='archived'))
    return query,state

async def company_for(db,user,client_id):
    tid=tenant_filter(user)
    if not tid: raise HTTPException(403,'Use a tenant-scoped accounting account for this workflow')
    client=(await db.execute(select(Client).where(Client.id==client_id,Client.tenant_id==tid))).scalar_one_or_none()
    if not client: raise HTTPException(404,'Company not found')
    return client

def public_state(doc,voucher,review,jobs):
    if voucher and voucher.status in POSTED and voucher.tally_verified_at: return 'posted'
    post=next((j for j in jobs if j.action=='post'),None)
    if post and post.state=='needs_attention': return 'needs_attention'
    if voucher and voucher.status in ('approved','queued_for_tally','posting_to_tally'): return 'posting'
    if voucher and voucher.status=='verification_failed': return 'needs_attention'
    if doc.status in ('uploaded','processing') or any(j.state in ('queued','running','retry') and j.action in ('prepare','extract') for j in jobs):
        return 'preparing'
    if doc.status=='failed': return 'needs_attention'
    if voucher and voucher.status in POSTED: return 'needs_attention'
    if jobs and jobs[0].state=='needs_attention': return 'needs_attention'
    return review.state if review else 'unprepared'

def issue_category(message):
    """Route a queue issue by the kind of decision it asks the reviewer to make."""
    text=str(message or '').casefold()
    if any(term in text for term in ('trn','document date','field review','reference mismatch','total mismatch','document type')):
        return 'extraction_evidence'
    if 'bank reconciliation' in text:
        return 'bank_reconciliation'
    if any(term in text for term in ('missing stock','stock item','unit mapping','stock group','item descriptions')):
        return 'inventory_decision'
    if 'company master setup' in text:
        return 'tally_setup'
    if any(term in text for term in ('supporting document','original invoice','supporting evidence','physical return needs')):
        return 'supporting_evidence'
    if any(term in text for term in ('extraction','source field','trn','source text','source company','counterparty')):
        return 'extraction_evidence'
    if any(term in text for term in ('ledger','stock item','stock group','unit mapping','account','vat','bank reconciliation','tally setup')):
        return 'accounting_decision'
    return 'workflow_review'

@router.get('/{client_id}')
async def review_queue(client_id:str,offset:int=Query(0,ge=0),limit:int=Query(50,ge=1,le=100),
                       db=Depends(get_db),user=Depends(get_current_user),state:str='all'):
    client=await company_for(db,user,client_id)
    if state not in QUEUE_STATES: raise HTTPException(422,'Choose a valid review queue category')
    scope=(Document.tenant_id==client.tenant_id,Document.client_id==client.id,Document.status!='archived')
    selection,state_expression=queue_selection(client)
    counts_query=selection.with_only_columns(state_expression.label('queue_state'),func.count(),maintain_column_froms=True).group_by(state_expression)
    counts={name:count for name,count in (await db.execute(counts_query)).all()}
    all_total=sum(counts.values()); total=all_total if state=='all' else counts.get(state,0)
    unprepared=(await db.execute(select(Document.id).where(*scope,
        Document.status.in_(['extracted','needs_review','reviewed','voucher_created']),
        ~select(Voucher.id).where(Voucher.document_id==Document.id,Voucher.tenant_id==client.tenant_id,
            Voucher.status.in_(POSTED),Voucher.tally_verified_at.is_not(None)).exists(),
        ~select(AccountingReview.document_id).where(AccountingReview.document_id==Document.id,
            AccountingReview.tenant_id==client.tenant_id, AccountingReview.client_id==client.id).exists()).limit(1))).first()
    if state!='all': selection=selection.where(state_expression==state)
    page=(await db.execute(selection.add_columns(state_expression.label('queue_state'))
        .order_by(Document.created_at.desc(),Document.id).offset(offset).limit(limit))).all()
    docs=[row[0] for row in page]; states={row[0].id:row[1] for row in page}
    ids=[d.id for d in docs]
    reviews=(await db.execute(select(AccountingReview).where(AccountingReview.tenant_id==client.tenant_id,
        AccountingReview.client_id==client.id, AccountingReview.document_id.in_(ids)))).scalars().all() if ids else []
    vouchers=(await db.execute(select(Voucher).where(Voucher.tenant_id==client.tenant_id,
        Voucher.client_id==client.id,Voucher.document_id.in_(ids)))).scalars().all() if ids else []
    by_doc={}
    for v in sorted(vouchers,key=lambda v:(v.status not in ('rejected','cancelled_in_tally'),v.created_at,v.id)):
        by_doc[v.document_id]=v
    by_review={r.document_id:r for r in reviews}
    targets=ids+[v.id for v in vouchers]
    latest_work=select(AccountingJob.id,func.row_number().over(partition_by=[AccountingJob.target_id,AccountingJob.action],
        order_by=[AccountingJob.created_at.desc(),AccountingJob.id.desc()]).label('position')).where(
        AccountingJob.tenant_id==client.tenant_id,AccountingJob.client_id==client.id,AccountingJob.target_id.in_(targets)).subquery()
    jobs=(await db.execute(select(AccountingJob).join(latest_work,latest_work.c.id==AccountingJob.id)
        .where(latest_work.c.position==1).order_by(AccountingJob.created_at.desc(),AccountingJob.id.desc()))).scalars().all() if targets else []
    items=[]
    for doc in docs:
        v=by_doc.get(doc.id); review=by_review.get(doc.id)
        if review and review.state=='supporting_document': v=None
        work=[j for j in jobs if j.target_id in (doc.id,v.id if v else None)]
        state=states[doc.id]
        fingerprint=proposal_fingerprint(doc,v,client) if v else None
        if state in REVIEWABLE and (not review or review.fingerprint!=fingerprint): state='needs_attention'
        issues=[{**issue,'category':issue.get('category') or issue_category(issue.get('message'))}
                for issue in (review.issues or []) if isinstance(issue,dict)] if review else []
        if review and review.state in REVIEWABLE and state=='needs_attention':
            issues=[{'message':'The proposal changed. Refresh checks and review the latest version.',
                     'category':'workflow_review'}]
        if state=='posting' and v and v.purchase_jobs:
            post=next((j for j in work if j.action=='post'),None)
            if post and post.result.get('waiting_for_receipts'):
                issues=[{'message':post.result['message']}]
        if v and v.status=='verification_failed': issues=[{'message':'The existing Tally posting needs verification. Recovery checks it before any write.'}]
        if state=='needs_attention' and work and work[0].result.get('message'):
            message=work[0].result['message']
            if message not in {issue.get("message") for issue in issues}:
                issues.append({"message":message})
        failed_post=next((j for j in work if j.action=='post'),None)
        if state=='needs_attention' and failed_post and failed_post.state=='needs_attention' and failed_post.result.get('message'):
            issues=[{'message':failed_post.result['message']}]
        from app.services.review_controls import structured_issues
        issues = structured_issues(issues, issue_category)
        items.append({'document_id':doc.id,'file_name':doc.file_name,'document_type':doc.document_type,
            'filing_month':str(v.voucher_date)[:7] if v else str((doc.extracted_data or {}).get('invoice_date') or (doc.extracted_data or {}).get('document_date') or '')[:7] or 'undated',
            'source_fingerprint':source_fingerprint(doc),'confidence':doc.confidence_score,
            'source_version':doc.updated_at.isoformat() if doc.updated_at else None,
            'source_checks':((doc.extracted_data or {}).get('intelligence') or {}).get('issues',[])[:20],
            'source_fields':[((row if isinstance(row,dict) else {})) for row in
                (((doc.extracted_data or {}).get('intelligence') or {}).get('fields') or []) if isinstance(row,dict) and (row.get("reason") or (row.get("strength") or 0)<85)],
            'state':state,'issues':issues,'fingerprint':review.fingerprint if review and state in REVIEWABLE else None,
            'reviewed':bool(review and state in REVIEWABLE and review.reviewed_fingerprint==fingerprint),
            'prepared_at':review.updated_at.isoformat() if review else None,
            'voucher':({'id':v.id,'type':v.voucher_type,'status':v.status,'party':v.party_name,
                'date':str(v.voucher_date),'amount':str(v.amount),'vat':str(v.tax_amount or 0),'currency':v.currency,
                'accounting_context':getattr(v,'accounting_context',None),
                'reference':v.bill_ref,'original_invoice':v.reference_invoice,'narration':v.narration,
                'entries':v.ledger_entries or [],'stock_items':v.stock_items or [],
                'delivery_notes':v.delivery_notes or [],'receipt_notes':v.receipt_notes or [],
                'verification':v.tally_verification} if v else None),
            'latest_job':({'id':work[0].id,'action':work[0].action,'state':work[0].state,'attempts':work[0].attempts,
                           'message':work[0].result.get('message')} if work else None)})
    return {'items':items,'total':total,'offset':offset,'limit':limit,'company':client.name,
        'counts':{**counts,'all':all_total},'has_unprepared':bool(unprepared)}

async def decision_snapshot(db, client):
    from app.services.autopilot import project, annotate
    snapshot = await project(db, client, *queue_selection(client), issue_category)
    await annotate(db, client, snapshot["tasks"])
    return snapshot


@router.get('/{client_id}/autopilot')
async def autopilot(client_id: str, db=Depends(get_db), user=Depends(get_current_user)):
    client = await company_for(db, user, client_id)
    snapshot = await decision_snapshot(db, client)
    from app.services.master_workflow import status
    setup = await status(db, client)
    snapshot["setup"] = {key: value["state"] for key, value in setup.items()}
    # Only human link decisions should wake other review screens. Using updated_at
    # would cause suggestion refreshes in two browsers to trigger each other.
    reviewed = (await db.execute(select(func.max(DocumentRelationship.reviewed_at)).where(
        DocumentRelationship.tenant_id == client.tenant_id,
        DocumentRelationship.client_id == client.id))).scalar_one()
    snapshot["relationship_version"] = reviewed.isoformat() if reviewed else None
    return snapshot


@router.get('/{client_id}/autopilot/history')
async def review_history(client_id: str, offset: int = Query(0, ge=0), db=Depends(get_db), user=Depends(get_current_user)):
    from app.models.audit_log import AuditLog
    from app.services.autopilot import audit_scope
    client = await company_for(db, user, client_id)
    rows = (await db.execute(audit_scope(client).where(AuditLog.entity_type.in_(
        ("review_question", "document", "document_relationship", "client", "voucher", "tally_setup_job")
    )).order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).offset(offset).limit(26))).scalars().all()
    return dict(more=len(rows)>25, events=[
        dict(id=row.id, action=row.action, actor=row.actor, at=row.created_at.isoformat(),
             entity=row.entity_type, entity_id=row.entity_id,
             note=(row.details or {}).get("answer") or (row.details or {}).get("question")
             if row.entity_type=="review_question" else None)
        for row in rows[:25]])


class ReviewMessage(BaseModel):
    task: str = Field(pattern="^[0-9a-f]{64}$")
    version: str = Field(pattern="^[0-9a-f]{64}$")
    text: str = Field(min_length=1, max_length=800)
    reply_to: str | None = Field(default=None, min_length=1, max_length=36)


@router.post('/{client_id}/autopilot/messages')
async def review_message(client_id: str, body: ReviewMessage, db=Depends(get_db), user=Depends(get_current_user)):
    client = await company_for(db, user, client_id)
    if body.reply_to and user.role not in ("ca_admin", "super_admin"):
        raise HTTPException(403, "Only an accounting administrator can answer review requests.")
    if not body.text.strip():
        raise HTTPException(422, "Enter a question or answer.")
    # Serialize inbox changes per workspace, including retries from another browser.
    await db.execute(select(Client.id).where(Client.id==client.id, Client.tenant_id==client.tenant_id).with_for_update())
    await db.refresh(client)
    snapshot = await decision_snapshot(db, client)
    task = next((t for t in snapshot["tasks"] if t["id"]==body.task and t["version"]==body.version), None)
    if not task:
        raise HTTPException(409, "This decision changed. Refresh and review the current evidence.")
    thread = task.get("thread")
    if body.reply_to:
        if not thread or thread["id"] != body.reply_to or thread["answer"]:
            raise HTTPException(409, "This request is no longer open.")
        details = dict(question=thread["question"], requested_by=thread["requested_by"],
                       answer=body.text.strip(), reply_to=body.reply_to)
    else:
        if thread:
            raise HTTPException(409, "A review request already exists for this decision version.")
        details = dict(question=body.text.strip(), requested_by=user.email)
    await audit_log(db, "review_question", task["documents"][0]["id"],
                    "review_answered" if body.reply_to else "review_requested",
                    tenant_id=client.tenant_id, client_id=client.id, actor=user.email,
                    details={**details, "task":body.task, "version":body.version, "code":task["code"]})
    await db.commit()
    return {"saved":True}


@router.get('/{client_id}/batch-analysis')
async def batch_analysis(client_id:str,db=Depends(get_db),user=Depends(get_current_user)):
    """Read-only evidence-backed links, review decisions and arithmetic checks."""
    client=await company_for(db,user,client_id)
    documents=(await db.execute(select(Document).where(
        Document.tenant_id==client.tenant_id,Document.client_id==client.id,
        Document.status!='archived').order_by(Document.created_at,Document.id))).scalars().all()
    decisions=(await db.execute(select(DocumentRelationship).where(
        DocumentRelationship.tenant_id==client.tenant_id,DocumentRelationship.client_id==client.id))).scalars().all()
    by_key={(row.kind,row.source_document_id,row.related_document_id,row.source_locator):row for row in decisions}
    analysis=_analyze(documents,by_key)
    for link in analysis['relationships']:
        source,related=link['documents']
        row=by_key.get((link['kind'],source['id'],related['id'],link.get('source_locator') or ''))
        if row:
            link.update(review_id=row.id,review_version=_version(row),reviewed_by=row.reviewed_by,
                        reviewed_at=row.reviewed_at.isoformat() if row.reviewed_at else None)
    return analysis

def _version(row):
    return hashlib.sha256(f"{row.id}:{row.updated_at}:{row.source_fingerprint}:{row.related_fingerprint}".encode()).hexdigest()


def _analyze(documents,rows):
    from app.services.batch_review import analyze_batch
    versions={d.id:_relationship_fingerprint(d) for d in documents}
    states={k:r.state if versions.get(k[1])==r.source_fingerprint and versions.get(k[2])==r.related_fingerprint
            else 'stale' for k,r in rows.items()}
    return analyze_batch(documents,states)


def _relationship_fingerprint(doc):
    value={'file':doc.file_name,'type':doc.document_type,'source':doc.extracted_data,
           'corrections':doc.corrections,'declared_side':doc.declared_side}
    return hashlib.sha256(json.dumps(value,sort_keys=True,default=str,separators=(',',':')).encode()).hexdigest()

@router.post('/{client_id}/batch-analysis/refresh')
async def refresh_batch_analysis(client_id:str,db=Depends(get_db),user=Depends(get_current_user)):
    """Refresh candidate links while preserving explicit reviewer decisions."""
    client=await company_for(db,user,client_id)
    await db.execute(select(Client.id).where(Client.id==client.id).with_for_update())
    documents=(await db.execute(select(Document).where(Document.tenant_id==client.tenant_id,
        Document.client_id==client.id,Document.status!='archived').order_by(Document.created_at,Document.id))).scalars().all()
    by_id={doc.id:doc for doc in documents}
    existing=(await db.execute(select(DocumentRelationship).where(DocumentRelationship.tenant_id==client.tenant_id,
        DocumentRelationship.client_id==client.id).with_for_update())).scalars().all()
    rows={(row.kind,row.source_document_id,row.related_document_id,row.source_locator):row for row in existing}
    # Older refreshes marked even untouched suggestions stale and cleared reviewer
    # metadata. Recover only unreviewed candidates. Human decisions stay version-bound.
    from app.models.audit_log import AuditLog
    reviewed = set()
    if any(row.state == "stale" for row in existing):
        reviewed = set((await db.execute(select(AuditLog.entity_id).where(
            AuditLog.tenant_id==client.tenant_id, AuditLog.client_id==client.id,
            AuditLog.entity_type=="document_relationship",
            AuditLog.action.in_(["relationship_confirm","relationship_reject"])).distinct())).scalars())
    fingerprints={d.id:_relationship_fingerprint(d) for d in documents}
    for row in existing:
        if (row.source_document_id not in fingerprints or row.related_document_id not in fingerprints
                or row.state not in {"suggested","stale"} or row.reviewed_by or row.reviewed_at
                or row.id in reviewed):
            continue
        current = fingerprints[row.source_document_id], fingerprints[row.related_document_id]
        if row.state=="stale" or current!=(row.source_fingerprint,row.related_fingerprint):
            row.state="suggested"
            row.source_fingerprint,row.related_fingerprint=current
            row.updated_at=datetime.utcnow()
    analysis=_analyze(documents,rows)
    present=set()
    for link in analysis['relationships']:
        left,right=link['documents']; source_doc=by_id.get(left['id']); related_doc=by_id.get(right['id'])
        if not source_doc or not related_doc: continue
        locator=link.get('source_locator') or ''
        identity=(link['kind'],source_doc.id,related_doc.id,locator); present.add(identity)
        left_fp,right_fp=fingerprints[source_doc.id],fingerprints[related_doc.id]
        row=rows.get(identity)
        if row is None:
            row=DocumentRelationship(id=str(uuid.uuid4()),tenant_id=client.tenant_id,client_id=client.id,
                kind=link['kind'],source_document_id=source_doc.id,related_document_id=related_doc.id,
                source_locator=locator,state='suggested',confidence=link['confidence'],reasons=link['reasons'],
                evidence=link['evidence'],source_fingerprint=left_fp,related_fingerprint=right_fp,
                created_at=datetime.utcnow(),updated_at=datetime.utcnow())
            db.add(row); rows[identity]=row
        else:
            changed=row.source_fingerprint!=left_fp or row.related_fingerprint!=right_fp
            if changed:
                row.state='stale'
                row.reviewed_by=None
                row.reviewed_at=None
            if changed or row.reasons!=link['reasons'] or row.confidence!=link['confidence'] or row.evidence!=link['evidence']:
                row.confidence=link['confidence']; row.reasons=link['reasons']; row.evidence=link['evidence']
                row.source_fingerprint=left_fp; row.related_fingerprint=right_fp; row.updated_at=datetime.utcnow()
        link.update(review_id=row.id,review_version=_version(row),reviewed_by=row.reviewed_by,
                    reviewed_at=row.reviewed_at.isoformat() if row.reviewed_at else None)
    for identity,row in rows.items():
        if identity not in present and row.state!='stale':
            row.state='stale'; row.reasons=[*(row.reasons or []),'Candidate no longer matches the current batch evidence.']
            row.updated_at=datetime.utcnow()
    await db.commit()
    return analysis

class RelationshipDecision(BaseModel):
    version:str=Field(min_length=64,max_length=64)
    action:str=Field(pattern='^(confirm|reject)$')

@router.post('/{client_id}/batch-analysis/relationships/{relationship_id}')
async def decide_batch_relationship(client_id:str,relationship_id:str,body:RelationshipDecision,
        db=Depends(get_db),user=Depends(get_current_user)):
    """Confirm or reject a link only while both reviewed sources are unchanged."""
    client=await company_for(db,user,client_id)
    await db.execute(select(Client.id).where(Client.id==client.id).with_for_update())
    row=(await db.execute(select(DocumentRelationship).where(DocumentRelationship.id==relationship_id,
        DocumentRelationship.tenant_id==client.tenant_id,DocumentRelationship.client_id==client.id).with_for_update())).scalar_one_or_none()
    if not row: raise HTTPException(404,'Document relationship not found')
    if body.version!=_version(row):
        raise HTTPException(409,'This link changed. Refresh the review before deciding.')
    if body.action=='confirm' and row.confidence==0:
        raise HTTPException(409,'Correct the conflicting sources before confirming this link.')
    if body.action=='confirm' and row.kind in ('settlement_invoice','refund_credit','credit_invoice','debit_note_invoice','bank_transaction'):
        duplicate=await db.scalar(select(DocumentRelationship.id).where(
            DocumentRelationship.tenant_id==client.tenant_id,DocumentRelationship.client_id==client.id,
            DocumentRelationship.kind==row.kind,DocumentRelationship.state=='confirmed',DocumentRelationship.id!=row.id,
            or_(and_(DocumentRelationship.source_document_id==row.source_document_id,
                     DocumentRelationship.source_locator==row.source_locator),
                and_(DocumentRelationship.related_document_id==row.related_document_id,row.kind=='bank_transaction'))))
        if duplicate:
            raise HTTPException(409,'Reject the existing confirmed allocation before replacing it.')
    docs=(await db.execute(select(Document).where(Document.id.in_([row.source_document_id,row.related_document_id]),
        Document.tenant_id==client.tenant_id,Document.client_id==client.id,Document.status!='archived').with_for_update())).scalars().all()
    by_id={doc.id:doc for doc in docs}
    source,related=by_id.get(row.source_document_id),by_id.get(row.related_document_id)
    if not source or not related: raise HTTPException(409,'A linked source is no longer available in this company batch.')
    if (_relationship_fingerprint(source)!=row.source_fingerprint or
            _relationship_fingerprint(related)!=row.related_fingerprint):
        row.state='stale'; row.updated_at=datetime.utcnow(); await db.commit()
        raise HTTPException(409,'A source changed after this suggestion. Refresh batch analysis before deciding.')
    row.state='confirmed' if body.action=='confirm' else 'rejected'
    row.reviewed_by=user.email; row.reviewed_at=datetime.utcnow(); row.updated_at=row.reviewed_at
    from app.services.audit_service import log as audit_log
    await audit_log(db,'document_relationship',row.id,'relationship_'+body.action,client_id=client.id,
        tenant_id=client.tenant_id,actor=user.email,details={'kind':row.kind,'source':source.file_name,
        'related':related.file_name,'confidence':row.confidence,'evidence':row.evidence})
    await db.commit()
    return {'id':row.id,'state':row.state,'message':'Link decision saved. No voucher or Tally entry was changed.'}

@router.post('/{client_id}/prepare',status_code=202)
async def prepare_company(client_id:str,db=Depends(get_db),user=Depends(get_current_user)):
    client=await company_for(db,user,client_id)
    event=str(uuid.uuid4())
    await enqueue_company_preparation(db,client.id,client.tenant_id,user.id,event)
    # Recover uploads from before durable extraction was introduced.
    pending=(await db.execute(select(Document).where(Document.tenant_id==client.tenant_id,
        Document.client_id==client.id,Document.document_type.is_distinct_from("bank_statement"),
        Document.status.in_(['uploaded','processing','failed'])))).scalars().all()
    for doc in pending:
        active=(await db.execute(select(AccountingJob.id).where(AccountingJob.tenant_id==client.tenant_id,
            AccountingJob.target_id==doc.id,AccountingJob.action=='extract',
            AccountingJob.state.in_(['queued','running','retry'])))).first()
        if active: continue
        await enqueue(db,tenant_id=client.tenant_id,client_id=client.id,actor_id=user.id,
            action='extract',target_id=doc.id,request_key=f'extract:{doc.id}:{event}')
    await audit_log(db,'client',client.id,'accounting_preparation_requested',client_id=client.id,
                    tenant_id=client.tenant_id,actor=user.email,details={'request':event})
    await db.commit()
    return {'message':'Preparation queued. Documents can arrive in any order.'}

class ReviewedItem(BaseModel):
    document_id:str
    fingerprint:str=Field(min_length=64,max_length=64)

class SourceReview(BaseModel):
    fingerprint:str=Field(min_length=64,max_length=64)
    reviewed:bool

@router.post('/{client_id}/mark-reviewed/{document_id}',status_code=200)
async def mark_proposal_reviewed(client_id:str,document_id:str,body:ReviewedItem,
                                 db=Depends(get_db),user=Depends(get_current_user)):
    """Save that a user checked this exact prepared proposal without approving it."""
    client=await company_for(db,user,client_id)
    doc=(await db.execute(select(Document).where(Document.id==document_id,
        Document.client_id==client.id,Document.tenant_id==client.tenant_id).with_for_update())).scalar_one_or_none()
    if not doc or doc.status=='archived': raise HTTPException(404,'Document not found')
    review=(await db.execute(select(AccountingReview).where(AccountingReview.document_id==doc.id,
        AccountingReview.tenant_id==client.tenant_id,AccountingReview.client_id==client.id).with_for_update())).scalar_one_or_none()
    if not review or not review.voucher_id or review.state not in REVIEWABLE:
        raise HTTPException(409,'Refresh checks and resolve attention items before marking this proposal reviewed')
    voucher=(await db.execute(select(Voucher).where(Voucher.id==review.voucher_id,
        Voucher.tenant_id==client.tenant_id,Voucher.client_id==client.id).with_for_update())).scalar_one_or_none()
    if (not voucher or voucher.status!='draft' or review.fingerprint!=body.fingerprint
        or proposal_fingerprint(doc,voucher,client)!=body.fingerprint):
        raise HTTPException(409,'The proposal changed. Refresh checks and review the latest version.')
    review.reviewed_fingerprint=body.fingerprint
    review.reviewed_by=user.email
    review.reviewed_at=datetime.utcnow()
    await audit_log(db,'document',doc.id,'accounting_proposal_reviewed',client_id=client.id,
        tenant_id=client.tenant_id,actor=user.email,details={'fingerprint':body.fingerprint})
    await db.commit()
    return {'message':'Review saved. The draft remains unapproved and unposted.'}

@router.post('/{client_id}/source-review/{document_id}',status_code=202)
async def confirm_source_review(client_id:str,document_id:str,body:SourceReview,
                                db=Depends(get_db),user=Depends(get_current_user)):
    client=await company_for(db,user,client_id)
    doc=(await db.execute(select(Document).where(Document.id==document_id,
        Document.client_id==client.id,Document.tenant_id==client.tenant_id).with_for_update())).scalar_one_or_none()
    if not doc or doc.status in ('archived','uploaded','processing','failed'):
        raise HTTPException(409,'An extracted source is required for field review')
    if not body.reviewed or body.fingerprint!=source_fingerprint(doc):
        raise HTTPException(409,'The source changed. Review its current fields before confirming.')
    review=(await db.execute(select(AccountingReview).where(AccountingReview.document_id==doc.id).with_for_update())).scalar_one_or_none()
    if not review:
        review=AccountingReview(document_id=doc.id,tenant_id=client.tenant_id,client_id=client.id)
        db.add(review)
    review.confirmed_source_hash=body.fingerprint; review.source_reviewed_by=user.email
    review.source_reviewed_at=datetime.utcnow(); review.state='preparing'; review.fingerprint=None
    await audit_log(db,'document',doc.id,'source_fields_reviewed',client_id=client.id,
                    tenant_id=client.tenant_id,actor=user.email,details={'source_fingerprint':body.fingerprint})
    await enqueue_company_preparation(db,client.id,client.tenant_id,user.id,str(uuid.uuid4()))
    await db.commit()
    return {'message':'Field review recorded. Preparation checks are queued.'}

class BatchApproval(BaseModel):
    reviewed:bool
    items:list[ReviewedItem]=Field(min_length=1,max_length=50)

@router.post('/{client_id}/rebuild/{document_id}',status_code=202)
async def rebuild_draft(client_id:str,document_id:str,db=Depends(get_db),user=Depends(get_current_user)):
    client=await company_for(db,user,client_id)
    doc=(await db.execute(select(Document).where(Document.id==document_id,Document.client_id==client.id,
        Document.tenant_id==client.tenant_id).with_for_update())).scalar_one_or_none()
    if not doc or doc.status!='voucher_created': raise HTTPException(409,'An existing unposted draft is required')
    existing=(await db.execute(select(Voucher).where(Voucher.document_id==doc.id,
        Voucher.tenant_id==client.tenant_id).with_for_update())).scalars().all()
    if not existing or any(v.tally_linked_posting or v.tally_sync_at or v.tally_voucher_id
        or v.status not in ('draft','pending_approval','rejected') for v in existing):
        raise HTTPException(409,'Withdraw an unposted approval first. Posted or uncertain records cannot be rebuilt.')
    for v in existing:
        if v.status in ('draft','pending_approval'):
            v.status='rejected'; v.rejection_reason='Superseded by corrected source'; v.updated_at=datetime.utcnow()
            await audit_log(db,'voucher',v.id,'draft_rebuild_requested',client_id=client.id,
                tenant_id=client.tenant_id,actor=user.email,details={'source_document_id':doc.id,'retained':True})
    doc.status='reviewed'; doc.declared_side=None
    await enqueue_company_preparation(db,client.id,client.tenant_id,user.id,str(uuid.uuid4()))
    await db.commit()
    return {'message':'The previous draft is retained. A fresh proposal is being prepared from the source.'}

@router.post('/{client_id}/withdraw/{voucher_id}')
async def withdraw_approval(client_id:str,voucher_id:str,db=Depends(get_db),user=Depends(get_current_user)):
    if user.role not in ('ca_admin','super_admin'): raise HTTPException(403,'Only an authorised administrator can withdraw approval')
    client=await company_for(db,user,client_id)
    v=(await db.execute(select(Voucher).where(Voucher.id==voucher_id,Voucher.tenant_id==client.tenant_id,
        Voucher.client_id==client.id).with_for_update())).scalar_one_or_none()
    if (not v or v.status not in ('approved','queued_for_tally') or v.tally_linked_posting
        or v.tally_sync_at or v.tally_voucher_id or v.tally_post_started_at):
        raise HTTPException(409,'Posting may have started. Verify the existing Tally operation before any correction.')
    previous=v.status; v.status='draft'; v.approved_entries=None; v.approved_by=None; v.approved_at=None
    v.purchase_jobs=None
    v.updated_at=datetime.utcnow()
    await db.execute(update(AccountingJob).where(AccountingJob.target_id==v.id,
        AccountingJob.tenant_id==client.tenant_id,AccountingJob.action=='post',
        AccountingJob.state.in_(['queued','retry','running','needs_attention'])).values(state='cancelled',lease_token=None,lease_until=None,
            result={'message':'Approval withdrawn before financial posting'},updated_at=datetime.utcnow()))
    review=(await db.execute(select(AccountingReview).where(AccountingReview.document_id==v.document_id,
        AccountingReview.tenant_id==client.tenant_id).with_for_update())).scalar_one_or_none()
    if review:
        review.state='needs_attention'; review.fingerprint=None; review.issues=[{'message':'Approval withdrawn. Correct the draft, then refresh checks and review again.'}]
    await audit_log(db,'voucher',v.id,'approval_withdrawn',client_id=client.id,tenant_id=client.tenant_id,
                    actor=user.email,details={'previous_status':previous,'financial_posting_started':False})
    await db.commit()
    return {'message':'Approval withdrawn. The draft can be corrected and reviewed again.'}

async def approve_reviewed_item(db,user,client_id,item,*,sequenced=False,purchase_jobs=None):
    if user.role not in ('ca_admin','super_admin'):
        raise HTTPException(403,'Only an authorised administrator can approve and post')
    client=await company_for(db,user,client_id)
    review=(await db.execute(select(AccountingReview).where(AccountingReview.document_id==item.document_id,
        AccountingReview.tenant_id==client.tenant_id,AccountingReview.client_id==client.id).with_for_update())).scalar_one_or_none()
    doc=(await db.execute(select(Document).where(Document.id==item.document_id,
        Document.tenant_id==client.tenant_id,Document.client_id==client.id).with_for_update())).scalar_one_or_none()
    if not review or not doc or not review.voucher_id: raise HTTPException(409,'Prepare the document before approval')
    v=(await db.execute(select(Voucher).where(Voucher.id==review.voucher_id,Voucher.tenant_id==client.tenant_id,
        Voucher.client_id==client.id).with_for_update())).scalar_one_or_none()
    if not v: raise HTTPException(409,'The prepared voucher is unavailable')
    # Idempotent repeat of the same reviewed request after a network disconnect.
    key=f'post:{v.id}:{item.fingerprint}'
    job=(await db.execute(select(AccountingJob).where(AccountingJob.tenant_id==client.tenant_id,
        AccountingJob.request_key==key))).scalar_one_or_none()
    if job: return {'document_id':doc.id,'status':job.state,'job_id':job.id}
    expected='awaiting_purchase' if sequenced and purchase_jobs and review.state=='awaiting_purchase' else 'ready_for_review'
    if review.state!=expected or v.status not in ('draft','pending_approval') or doc.status=='archived':
        raise HTTPException(409,'This proposal is no longer ready for approval')
    if review.fingerprint!=item.fingerprint or proposal_fingerprint(doc,v,client)!=item.fingerprint:
        raise HTTPException(409,'The proposal changed after review. Prepare and review the latest version.')
    # Readiness does not expire just because time passed. Approval repeats local
    # controls against the reviewed snapshot; the posting worker independently
    # checks live Tally identity, masters and stock before it writes.
    await validate_proposal(db,doc,v,client,live=False)
    # Reacquire in a fixed order and reload before recording the durable intent.
    for model,identity in ((Client,client.id),(Document,doc.id),(Voucher,v.id),(AccountingReview,doc.id)):
        pk=model.document_id if model is AccountingReview else model.id
        await db.execute(select(model).where(pk==identity).with_for_update().execution_options(populate_existing=True))
    if (review.state!=expected or v.status not in ('draft','pending_approval')
        or doc.status=='archived' or review.fingerprint!=item.fingerprint
        or proposal_fingerprint(doc,v,client)!=item.fingerprint):
        raise HTTPException(409,'The proposal changed during validation. Review the latest version.')
    from app.api.v1.vouchers import approve_voucher,VoucherApproveRequest
    if v.status=='draft':
        v.status='pending_approval'
        await audit_log(db,'voucher',v.id,'submitted_from_review',client_id=client.id,tenant_id=client.tenant_id,
                        actor=user.email,details={'reviewed_fingerprint':item.fingerprint})
    job=await enqueue(db,tenant_id=client.tenant_id,client_id=client.id,actor_id=user.id,action='post',
                      target_id=v.id,request_key=key)
    job.approved_fingerprint=proposal_fingerprint(doc,v,client,for_posting=True)
    review.state='posting'; review.updated_at=datetime.utcnow(); review.issues=[]
    if purchase_jobs:
        v.purchase_jobs=purchase_jobs
        job.result={'waiting_for_receipts':True,'message':'Awaiting verified purchase receipts before posting this sale.'}
    await audit_log(db,'voucher',v.id,'reviewed_background_post_requested',client_id=client.id,tenant_id=client.tenant_id,
                    actor=user.email,details={'fingerprint':item.fingerprint,'job_id':job.id,'purchase_jobs':purchase_jobs or []})
    # Approval commits the voucher, audit and durable post intent together.
    if sequenced:
        from app.api.v1.vouchers import record_voucher_approval
        await record_voucher_approval(v.id,VoucherApproveRequest(),db,user)
        await db.flush()
    else:
        await approve_voucher(v.id,VoucherApproveRequest(),db,user)
    return {'document_id':doc.id,'status':'queued','job_id':job.id}


async def approve_stock_group(db, user, client, items):
    """Lock the selected proposals and commit stock intents together, in receipt order."""
    from app.services.stock_sequence import purchase_dependencies
    scope = dict(tenant_id=client.tenant_id, client_id=client.id)
    await db.execute(select(Client).filter_by(id=client.id,tenant_id=client.tenant_id).with_for_update())
    rows = (await db.execute(select(Voucher, AccountingReview)
        .join(AccountingReview, AccountingReview.voucher_id==Voucher.id)
        .join(Document, Document.id==Voucher.document_id)
        .where(Voucher.tenant_id==client.tenant_id, Voucher.client_id==client.id,
               AccountingReview.client_id==client.id, AccountingReview.tenant_id==client.tenant_id,
               AccountingReview.document_id==Document.id, Document.client_id==client.id,
               Document.tenant_id==client.tenant_id, Document.id.in_(items),
               Voucher.logistics_mode=='linked_notes', Voucher.voucher_type.in_(['Purchase','Sales']))
        .order_by(Voucher.voucher_type,Voucher.voucher_date,Voucher.id).with_for_update())).all()
    if not any(v.voucher_type=='Sales' for v,_ in rows):
        return []
    keys = {f'post:{v.id}:{items[v.document_id].fingerprint}':v.document_id for v,_ in rows}
    prior = (await db.execute(select(AccountingJob).filter_by(**scope,action='post')
        .where(AccountingJob.request_key.in_(keys)))).scalars().all()
    if prior:
        if any(job.state == 'cancelled' for job in prior):
            raise HTTPException(409,'An approval was withdrawn. Refresh and review the latest proposals.')
        if len(prior)!=len(rows):
            raise HTTPException(409,'Part of this stock selection was already submitted. Refresh and review outstanding entries.')
        return [dict(document_id=keys[j.request_key],status=j.state,job_id=j.id) for j in prior]
    purchases=[v for v,_ in rows if v.voucher_type=='Purchase']
    sales={v.id:r.stock_snapshot for v,r in rows if v.voucher_type=='Sales'}
    dependencies=purchase_dependencies(purchases,sales)
    jobs={}
    results=[]
    for v,review in rows:
        prerequisites=[jobs[pk] for pk in sorted(dependencies.get(v.id,()))]
        result=await approve_reviewed_item(db,user,client.id,items[v.document_id],
            sequenced=True,purchase_jobs=prerequisites)
        jobs[v.id]=result['job_id']
        results.append(result)
    await db.commit()
    return results

@router.post('/{client_id}/approve',status_code=202)
async def approve_batch(client_id:str,body:BatchApproval,db=Depends(get_db),user=Depends(get_current_user)):
    if user.role not in ('ca_admin','super_admin'): raise HTTPException(403,'Only an authorised administrator can approve and post')
    client=await company_for(db,user,client_id)
    if not body.reviewed: raise HTTPException(422,'Confirm that you reviewed the selected proposals')
    if len({i.document_id for i in body.items})!=len(body.items): raise HTTPException(422,'Select each document only once')
    results=await approve_stock_group(db,user,client,{i.document_id:i for i in body.items})
    handled={r['document_id'] for r in results}
    # Release any read locks before using separate sessions for independent entries.
    if not results:
        await db.commit()
    # Each item is atomic; one blocked document cannot roll back the successful
    # approval of a different document or leave an invisible partial batch.
    for item in body.items:
        if item.document_id in handled: continue
        async with AsyncSessionLocal() as item_db:
            try: results.append(await approve_reviewed_item(item_db,user,client_id,item))
            except Exception as exc:
                await item_db.rollback()
                if not isinstance(exc,(HTTPException,ValueError)):
                    logger.exception('Batch approval failed document=%s',item.document_id)
                results.append({'document_id':item.document_id,'status':'needs_attention',
                    'message':str(exc.detail) if isinstance(exc,HTTPException) else 'Approval could not complete. Refresh and retry this document.'})
    return {'results':results}

@router.post('/{client_id}/recover/{voucher_id}',status_code=202)
async def recover_posting(client_id:str,voucher_id:str,db=Depends(get_db),user=Depends(get_current_user)):
    if user.role not in ('ca_admin','super_admin'): raise HTTPException(403,'Only an authorised administrator can request recovery')
    client=await company_for(db,user,client_id)
    v=(await db.execute(select(Voucher).where(Voucher.id==voucher_id,Voucher.client_id==client.id,
        Voucher.tenant_id==client.tenant_id).with_for_update())).scalar_one_or_none()
    if (not v or v.status not in ('approved','queued_for_tally','verification_failed','posting_to_tally','synced_to_tally','posted_to_tally')
        or v.status in POSTED and v.tally_verified_at):
        raise HTTPException(409,'This voucher does not need approved-post recovery')
    active=(await db.execute(select(AccountingJob).where(AccountingJob.tenant_id==client.tenant_id,
        AccountingJob.target_id==v.id,AccountingJob.action=='post',AccountingJob.state.in_(['queued','retry','running'])))).scalars().first()
    if active: return {'job_id':active.id,'status':active.state}
    job=await enqueue(db,tenant_id=client.tenant_id,client_id=client.id,actor_id=user.id,action='post',
                      target_id=v.id,request_key=f'recover:{v.id}:{uuid.uuid4()}')
    original=(await db.execute(select(AccountingJob).where(AccountingJob.target_id==v.id,
        AccountingJob.tenant_id==client.tenant_id,AccountingJob.approved_fingerprint.is_not(None))
        .order_by(AccountingJob.created_at.desc()).limit(1))).scalar_one_or_none()
    if original: job.approved_fingerprint=original.approved_fingerprint
    await audit_log(db,'voucher',v.id,'background_recovery_requested',client_id=client.id,
                    tenant_id=client.tenant_id,actor=user.email,details={'job_id':job.id})
    await db.commit()
    return {'job_id':job.id,'status':'queued'}
