"""Per-PC company workspaces backed by shared source files."""
import copy
from datetime import datetime
from fastapi import HTTPException
from sqlalchemy import select
from app.models.client import Client
from app.models.document import Document
from app.models.voucher import Voucher
from app.models.accounting_work import AccountingReview
from app.services.accounting_pipeline import source_fingerprint


async def check_shared_source(db, doc):
    if not doc.source_document_id:
        return
    client = (await db.execute(select(Client).where(Client.id == doc.client_id,
        Client.tenant_id == doc.tenant_id))).scalar_one_or_none()
    source = (await db.execute(select(Document).where(Document.id == doc.source_document_id,
        Document.tenant_id == doc.tenant_id, Document.client_id == client.parent_client_id
    ))).scalar_one_or_none() if client and client.parent_client_id else None
    if not source or source.status == 'archived' or source_fingerprint(source) != doc.shared_source_hash:
        raise HTTPException(409, 'The shared source changed. Reopen this Tally workspace to refresh its evidence before posting.')


async def sync_sources(db, root, workspace):
    """Copy extraction evidence only. Each workspace owns its accounting records."""
    sources = (await db.execute(select(Document).where(Document.tenant_id == root.tenant_id,
        Document.client_id == root.id, Document.status.notin_(['archived','uploaded','processing','failed'])
    ).order_by(Document.id))).scalars().all()
    copies = (await db.execute(select(Document).where(Document.tenant_id == root.tenant_id,
        Document.client_id == workspace.id))).scalars().all()
    by_source = {d.source_document_id: d for d in copies if d.source_document_id}
    result = {'added': 0, 'updated': 0, 'blocked': []}
    for source in sources:
        digest = source_fingerprint(source)
        dest = by_source.get(source.id)
        if dest and dest.shared_source_hash == digest:
            continue
        if dest:
            vouchers = (await db.execute(select(Voucher).where(Voucher.tenant_id == root.tenant_id,
                Voucher.client_id == workspace.id, Voucher.document_id == dest.id).with_for_update())).scalars().all()
            if any(v.status not in ('draft','pending_approval','rejected') or v.tally_post_started_at
                   or v.tally_sync_at or v.tally_linked_posting for v in vouchers):
                result['blocked'].append(source.file_name)
                continue
            for voucher in vouchers:
                voucher.status = 'rejected'
                voucher.rejection_reason = 'Superseded by corrected source'
            review = (await db.execute(select(AccountingReview).where(
                AccountingReview.document_id == dest.id))).scalar_one_or_none()
            if review:
                review.state = 'preparing'
                review.fingerprint = review.reviewed_fingerprint = None
                review.voucher_id = None
                review.updated_at = datetime.utcnow()
            result['updated'] += 1
        else:
            dest = Document(tenant_id=root.tenant_id, client_id=workspace.id, source_document_id=source.id)
            db.add(dest)
            result['added'] += 1
        for field in ('file_name','file_type','s3_key','content_hash','document_type','confidence_score',
                      'is_handwritten','extracted_data','declared_side','corrections','notes',
                      'retention_until','legal_hold','legal_hold_reason','uploaded_by'):
            setattr(dest, field, copy.deepcopy(getattr(source, field)))
        dest.shared_source_hash = digest
        dest.status = 'reviewed' if by_source.get(source.id) else (
            'reviewed' if source.status == 'reviewed' else 'extracted')
        dest.updated_at = datetime.utcnow()
    # Archived evidence must never be used for a new posting.
    return result
