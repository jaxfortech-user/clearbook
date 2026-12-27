from datetime import datetime
import asyncio
import hashlib
import uuid
from sqlalchemy import select
from app.models.document import Document
from app.models.accounting_work import DocumentRelationship
from app.services.review_controls import _relationship_fingerprint
from app.services.resolution import company_view
from app.services.continuous_checks import analyzable


def _version(row):
    return hashlib.sha256(f"{row.id}:{row.updated_at}:{row.source_fingerprint}:{row.related_fingerprint}".encode()).hexdigest()


def _analyze(documents,rows,company=None):
    from app.services.batch_review import analyze_batch
    versions={d.id:_relationship_fingerprint(d) for d in documents}
    states={k:r.state if versions.get(k[1])==r.source_fingerprint and versions.get(k[2])==r.related_fingerprint
            else 'stale' for k,r in rows.items()}
    views = [company_view(d,company) for d in documents if isinstance(d.extracted_data,dict)
             and analyzable(d.extracted_data) and d.status not in ("uploaded","processing","failed")]
    return analyze_batch(views,states)



async def synchronize(db,client,documents=None):
    """Caller serializes on the client and owns the commit."""
    if documents is None:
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
    prior = {}
    for row in existing:
        if (row.source_document_id not in fingerprints or row.related_document_id not in fingerprints
                or row.state not in {"suggested","stale"} or row.reviewed_by or row.reviewed_at
                or row.id in reviewed):
            continue
        current = fingerprints[row.source_document_id], fingerprints[row.related_document_id]
        if row.state=="stale" or current!=(row.source_fingerprint,row.related_fingerprint):
            if row.state=="stale":
                prior[row.id]=(row.updated_at,row.source_fingerprint,row.related_fingerprint)
            row.state="suggested"
            row.source_fingerprint,row.related_fingerprint=current
            row.updated_at=datetime.utcnow()
    analysis=await asyncio.to_thread(_analyze,documents,rows,client.trn)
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
            if changed or row.state=="confirmed" and link["status"]=="conflict":
                row.state='stale'
                row.updated_at=datetime.utcnow()
            if changed or row.reasons!=link['reasons'] or row.confidence!=link['confidence'] or row.evidence!=link['evidence']:
                row.confidence=link['confidence']; row.reasons=link['reasons']; row.evidence=link['evidence']
                row.source_fingerprint=left_fp; row.related_fingerprint=right_fp; row.updated_at=datetime.utcnow()
        link.update(review_id=row.id,review_version=_version(row),reviewed_by=row.reviewed_by,
                    reviewed_at=row.reviewed_at.isoformat() if row.reviewed_at else None)
    for identity,row in rows.items():
        if identity not in present and row.id in prior:
            row.state="stale"
            row.updated_at,row.source_fingerprint,row.related_fingerprint=prior[row.id]
            continue
        if identity not in present and row.state!='stale':
            row.state='stale'
            reason='Candidate no longer matches the current batch evidence.'
            if reason not in (row.reasons or []):
                row.reasons=[*(row.reasons or []),reason]
                row.updated_at=datetime.utcnow()
    return analysis
