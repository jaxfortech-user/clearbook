"""
Document upload, extraction queue, and voucher creation endpoints.
Files are stored on S3; extraction downloads to a temp file, runs Vision API, then cleans up.
"""
import os
import re
import logging
logger = logging.getLogger(__name__)
import uuid
import tempfile
import asyncio
import hashlib
from pathlib import Path
import boto3
from fastapi import APIRouter, UploadFile, File, HTTPException, BackgroundTasks, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from datetime import datetime, date

from app.core.database import get_db, AsyncSessionLocal
from app.core.config import settings
from app.core.deps import get_current_user, tenant_filter
from app.models.user import User
from app.models.document import Document
from app.services.document_intelligence import assess, inspect_source
from app.services.document_memory import history, derive, text_route, enabled
from app.services.intelligence_metrics import price
from app.models.voucher import Voucher
from app.models.client import Client
from app.services.subscriptions import meter
from app.services.ai_extraction_service import extract_document, suggest_voucher_entries
from app.services.party_resolution import reviewed_identity, extract_text, resolve_side, classify_invoice_direction
from app.services.logistics_extraction import normalize_logistics_locations
from app.services.credit_note_reference import normalize_credit_reference
from app.services.document_classification import classify_named_supporting_document
from app.models.vendor_default import VendorDefault, vendor_key
from app.services.audit_service import log as audit_log
from pydantic import BaseModel


class DocumentRetentionUpdate(BaseModel):
    retention_until: date | None = None
    legal_hold: bool
    legal_hold_reason: str | None = None

async def _require_document_tenant(
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Authorize a document/client path target before any document route runs."""
    tid = tenant_filter(user)
    doc_id = request.path_params.get("doc_id")
    if doc_id:
        q = select(Document).where(Document.id == doc_id)
        if tid:
            q = q.where(Document.tenant_id == tid)
        if not (await db.execute(q)).scalar_one_or_none():
            raise HTTPException(404, "Document not found")

    client_id = request.path_params.get("client_id") or request.query_params.get("client_id")
    if client_id:
        q = select(Client).where(Client.id == client_id)
        if tid:
            q = q.where(Client.tenant_id == tid)
        if not (await db.execute(q)).scalar_one_or_none():
            raise HTTPException(404, "Client not found")


router = APIRouter(dependencies=[Depends(_require_document_tenant)])

REVIEW_THRESHOLD = 0.85
HANDWRITTEN_THRESHOLD = 0.75
ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".pdf", ".webp", ".xlsx", ".xls", ".csv", ".docx", ".doc"}


# â”€â”€ S3 helpers â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def _s3_client():
    return boto3.client(
        "s3",
        aws_access_key_id=settings.AWS_ACCESS_KEY_ID or None,
        aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY or None,
        region_name=getattr(settings, "AWS_REGION", "us-east-1"),
    )

def _upload_to_s3(file_bytes: bytes, s3_key: str, content_type: str) -> str:
    s3 = _s3_client()
    encryption = {"ServerSideEncryption": settings.S3_SERVER_SIDE_ENCRYPTION}
    if settings.S3_SERVER_SIDE_ENCRYPTION == "aws:kms" and settings.S3_KMS_KEY_ID:
        encryption["SSEKMSKeyId"] = settings.S3_KMS_KEY_ID
    s3.put_object(
        Bucket=settings.S3_BUCKET_NAME,
        Key=s3_key,
        Body=file_bytes,
        ContentType=content_type,
        **encryption,
    )
    return s3_key

def _download_from_s3_to_temp(s3_key: str, suffix: str) -> str:
    """Download S3 object to a named temp file. Caller must delete."""
    s3 = _s3_client()
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    s3.download_fileobj(settings.S3_BUCKET_NAME, s3_key, tmp)
    tmp.close()
    return tmp.name

def _s3_presigned_url(s3_key: str, expiry: int = 3600) -> str:
    s3 = _s3_client()
    return s3.generate_presigned_url(
        "get_object",
        Params={"Bucket": settings.S3_BUCKET_NAME, "Key": s3_key},
        ExpiresIn=expiry,
    )


# â”€â”€ Background extraction â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

async def _run_extraction(doc_id: str):
    """Background task: download from S3, extract with Vision API, update DB."""
    tmp_path = None
    tokens = [0, 0]
    usage = dict(route="vision", ocr_pages=0, ocr_type="analysis", calls=0)
    async with AsyncSessionLocal() as db:
        try:
            result = await db.execute(select(Document).filter(Document.id == doc_id))
            doc = result.scalar_one_or_none()
            if not doc or doc.status in ('archived','voucher_created'):
                return
            from app.services.inventory_transformations import source_is_protected
            if await source_is_protected(db,doc):return

            await meter(db, doc.tenant_id, doc.id, event="attempt")
            doc.status = "processing"
            doc.updated_at = datetime.utcnow()
            await db.commit()

            if doc.file_type not in ('pdf','jpg','jpeg','png','webp'):
                # Preserve office/CSV uploads for openings and other evidence;
                # they must never be submitted to the vision API as JPEG bytes.
                await meter(db, doc.tenant_id, doc.id, event="used")
                doc.document_type='supporting_file'; doc.status='needs_review'
                doc.confidence_score=None
                doc.extracted_data={'document_type':'supporting_file',
                    'notes':'Retained as supporting evidence. Upload a PDF or image copy for automated accounting extraction.'}
                await audit_log(db,'document',doc.id,'supporting_file_retained',client_id=doc.client_id,
                    tenant_id=doc.tenant_id,actor=doc.uploaded_by)
                await db.commit()
                return
            suffix = f".{doc.file_type}" if doc.file_type else ".jpg"
            tmp_path = await asyncio.to_thread(_download_from_s3_to_temp, doc.s3_key, suffix)

            from app.services.ai_extraction_service import measure_extraction, extract_structured_data, finish_extraction
            profile, rows = await asyncio.to_thread(inspect_source, tmp_path)
            source = await asyncio.to_thread(extract_text, tmp_path)
            original_client = doc.client_id
            records = await history(db, doc)
            await db.commit()
            memory = derive(records, source, profile)
            usage["calls"] = 1
            if text_route(profile, memory, source):
                usage["route"] = "verified_layout_text"
                result_data = await asyncio.to_thread(measure_extraction, lambda _: finish_extraction(
                    extract_structured_data(source, {})), tmp_path, tokens)
                result_data["extraction_coverage"] = dict(total_pages=1, processed_pages=1, complete=True)
            else:
                result_data = await asyncio.to_thread(measure_extraction, extract_document, tmp_path, tokens)
            if doc.file_type != "pdf":
                profile.update(result_data.pop("_scan_quality", {}))
            profile["route"] = usage["route"]
            if usage["route"] == "vision":
                profile["vision_tokens"] = sum(tokens)
            result_data["source_text"] = source
            result_data['source_text_method']='pdf_text'
            if not source.strip() or profile['format'] in ('mixed', 'scan'):
                try:
                    from app.services.textract_service import extract_text_from_s3
                    usage.update(ocr_pages=profile["pages"], ocr_type="detect" if doc.file_type=="webp" else "analysis")
                    ocr=await asyncio.to_thread(extract_text_from_s3,doc.s3_key,*([tmp_path] if doc.file_type=='webp' else []))
                    if not ocr.get('raw_text','').strip(): raise ValueError('No readable source text')
                    coverage=ocr.get('coverage') or {}
                    expected_pages=(result_data.get('extraction_coverage') or {}).get('total_pages') if doc.file_type=='pdf' else 1
                    if not coverage.get('complete') or expected_pages and coverage.get('total_pages')!=expected_pages:
                        raise ValueError('Source OCR did not verify the complete document page count')
                    rows = ocr.get("locations") or []
                    result_data['source_text']=ocr['raw_text']
                    result_data['source_text_method']='textract'
                    result_data['source_text_coverage']=ocr.get('coverage')
                    result_data['overall_confidence']=min(float(result_data.get('overall_confidence') or 0),float(ocr.get('avg_confidence') or 0)/100)
                except Exception:
                    logger.exception('Source OCR evidence unavailable document=%s',doc.id)
                    result_data['source_evidence_review']='Readable source text could not be verified. Upload a searchable PDF or a clearer supported scan.'
            # The accountant may archive/reassign/correct a source while AI is
            # running. Reload under lock before publishing its extraction.
            doc=(await db.execute(select(Document).where(Document.id==doc_id).with_for_update()
                .execution_options(populate_existing=True))).scalar_one_or_none()
            if not doc or doc.status in ('archived','voucher_created'): return
            result_data = normalize_logistics_locations(result_data)
            _client = (await db.execute(select(Client).where(Client.id == doc.client_id,
                                                             Client.tenant_id == doc.tenant_id))).scalar_one_or_none()
            result_data = classify_invoice_direction(result_data, _client.trn if _client else None,
                (_client.tally_company or _client.name) if _client else '')
            result_data = normalize_credit_reference(result_data)
            from app.services.bookkeeping_policy import settlement_reference
            result_data = settlement_reference(result_data)
            result_data = classify_named_supporting_document(doc.file_name, result_data)
            from app.services.document_classification import classify_source_heading
            result_data = classify_source_heading(result_data)
            if not doc.corrections:
                from app.services.source_recovery import recover_source
                result_data = recover_source(result_data, _client.trn if _client else None)
            from app.services.bookkeeping_policy import source_amounts
            result_data = source_amounts(result_data)
            from app.services.party_resolution import reconcile_note
            result_data = reconcile_note(result_data, _client.trn if _client else None)

            confidence = float(result_data.get("overall_confidence") or 0)
            is_handwritten = bool(result_data.get("is_handwritten", False))
            threshold = HANDWRITTEN_THRESHOLD if is_handwritten else REVIEW_THRESHOLD

            result_data = _with_corrections(result_data, doc.corrections)
            result_data.pop("policy_vat_cells", None)
            if result_data.get("source_text_method") == "pdf_text":
                from app.services.policy_evidence import vat_cells
                cells = vat_cells(rows)
                if cells:
                    result_data["policy_vat_cells"] = cells
            doc.extracted_data = result_data
            if doc.declared_side:
                _write_back_resolution(doc, _client)
                result_data = doc.extracted_data
            memory = derive(records, result_data["source_text"], profile, result_data) if original_client == doc.client_id else {}
            report = await asyncio.to_thread(assess, result_data, profile, rows, memory)
            if usage["route"] == "verified_layout_text":
                report["issues"].append("Compare the text extraction with the original layout.")
                if memory.get("baseline_tokens") and sum(tokens):
                    usage["token_delta"] = memory["baseline_tokens"] - sum(tokens)
            # Keep provider metrics out of customer-facing document responses.
            doc.extracted_data = {**result_data, "intelligence": report}
            usage.update(input_tokens=tokens[0], output_tokens=tokens[1], flagged=bool(report["issues"]),
                         field_count=len(report["fields"]), unmatched=sum(not f["evidence"] for f in report["fields"]))
            usage.update(price(usage))
            doc.confidence_score = confidence
            doc.is_handwritten = is_handwritten
            doc.document_type = result_data.get("document_type")
            trn_flags = result_data.get("trn_review") or []
            held = any(result_data.get(k) for k in ("invoice_direction_review", "source_evidence_review",
                                                     "statement_review", "settlement_reference_review"))
            doc.status = "extracted" if confidence >= threshold and not report["issues"] and not trn_flags and not held else "needs_review"
            doc.updated_at = datetime.utcnow()

            await meter(db, doc.tenant_id, doc.id, event="used", tokens=tokens)
            from app.services.benchmark_provenance import extraction_digest
            await audit_log(db, "document", doc.id, "extraction_complete",
                            client_id=doc.client_id,tenant_id=doc.tenant_id,actor=doc.uploaded_by,
                            details={"usage": usage, "document_type": doc.document_type,
                                     "extraction_digest_v1": extraction_digest(doc) if doc.content_hash and
                                     not (doc.corrections or result_data.get("corrected_fields") or doc.declared_side) else None,
                                     "extraction_release": settings.RELEASE_SHA,
                                     "confidence": confidence,
                                     "status": doc.status,
                                     "is_handwritten": is_handwritten})
            await db.commit()

        except Exception as e:
            logger.exception('Document extraction failed document=%s',doc_id)
            await db.rollback()
            try:
                result = await db.execute(select(Document).filter(Document.id == doc_id).execution_options(populate_existing=True))
                doc = result.scalar_one_or_none()
                if doc and doc.status not in ('archived','voucher_created'):
                    await meter(db, doc.tenant_id, doc.id, event="failed", tokens=tokens)
                    usage.update(input_tokens=tokens[0], output_tokens=tokens[1], failed=True)
                    usage.update(price(usage))
                    await audit_log(db,"document",doc.id,"extraction_failed",tenant_id=doc.tenant_id,
                                    client_id=doc.client_id,actor=doc.uploaded_by,details={"usage":usage})
                    doc.status = "failed"
                    doc.extracted_data = {'error':'Extraction could not complete. Retry from the review queue.',
                        'error_type':type(e).__name__}
                    doc.updated_at = datetime.utcnow()
                    await db.commit()
            except Exception:
                pass
        finally:
            if tmp_path and os.path.exists(tmp_path):
                os.unlink(tmp_path)


# â”€â”€ Endpoints â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@router.post("/upload")
async def upload_document(
    background_tasks: BackgroundTasks,
    client_id: str = Query(None),
    file: UploadFile = File(...),
    uploaded_by: str = Query(None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    tid = tenant_filter(user)
    if not tid:
        raise HTTPException(403, "A tenant-scoped account is required to upload documents.")
    if client_id:
        client = (await db.execute(select(Client).where(Client.id == client_id, Client.tenant_id == tid))).scalar_one_or_none()
        if not client:
            raise HTTPException(404, "Client not found")
        if client.parent_client_id:
            raise HTTPException(409, "Upload documents to the shared company, then open this Tally workspace to refresh them.")
        if not client.is_active:
            raise HTTPException(409, "This company is archived. Restore it before uploading.")
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(400, f"File type not allowed. Allowed: {', '.join(ALLOWED_EXTENSIONS)}")

    file_bytes = await file.read(25 * 1024 * 1024 + 1)
    if not file_bytes or len(file_bytes)>25*1024*1024:
        raise HTTPException(413,'Choose a non-empty file up to 25 MB')
    content_hash=hashlib.sha256(file_bytes).hexdigest()
    # Serialise identical content uploads before checking; the database
    # unique index is the final guard across all API instances.
    from sqlalchemy import text
    if db.bind.dialect.name=='postgresql':
        lock_key=int.from_bytes(hashlib.sha256(f'{tid}:{client_id}:{content_hash}'.encode()).digest()[:8],'big',signed=True)
        await db.execute(text('SELECT pg_advisory_xact_lock(:key)'),{'key':lock_key})
    duplicate=(await db.execute(select(Document).where(Document.tenant_id==tid,
        Document.client_id==client_id,Document.content_hash==content_hash,Document.status!='archived').limit(1))).scalar_one_or_none()
    if duplicate:
        return {'id':duplicate.id,'file_name':duplicate.file_name,'status':duplicate.status,
                'duplicate':True,'message':'This file is already uploaded for this company.'}
    file_type = ext.lstrip(".")

    doc_id = str(uuid.uuid4())
    from app.services.company_lifecycle import file_key
    s3_key = file_key(tid, client if client_id else None, f"{doc_id}{ext}")

    content_type_map = {
        "pdf": "application/pdf", "jpg": "image/jpeg", "jpeg": "image/jpeg",
        "png": "image/png", "webp": "image/webp",
    }
    content_type = content_type_map.get(file_type, "application/octet-stream")
    await meter(db, tid, doc_id, data=file_bytes, ext=ext)
    await asyncio.to_thread(_upload_to_s3, file_bytes, s3_key, content_type)

    doc = Document(
        id=doc_id,
        tenant_id=tid,
        client_id=client_id,
        file_name=file.filename,
        file_type=file_type,
        s3_key=s3_key,
        content_hash=content_hash,
        status="uploaded",
        uploaded_by=user.email,
    )
    db.add(doc)
    await audit_log(db, "document", doc.id, "document_uploaded", client_id=client_id,
                    actor=user.email, tenant_id=tid,
                    details={"file_name": doc.file_name, "file_type": doc.file_type})
    from app.services.accounting_jobs import enqueue
    await enqueue(db,tenant_id=tid,client_id=client_id,actor_id=user.id,action='extract',
                  target_id=doc.id,request_key=f'extract:{doc.id}:initial')
    await db.commit()
    await db.refresh(doc)


    return {
        "id": doc.id,
        "file_name": doc.file_name,
        "status": doc.status,
        "message": "File uploaded. Extraction started in background.",
    }


@router.get("/client/{client_id}")
async def list_documents_by_client(
    client_id: str,
    status: str = Query(None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Frontend calls GET /documents/client/{clientId} â€” this route handles it."""
    q = select(Document).filter(Document.client_id == client_id)
    tid = tenant_filter(user)
    if tid:
        q = q.filter(Document.tenant_id == tid)
    if status:
        q = q.filter(Document.status == status)
    q = q.order_by(Document.created_at.desc()).limit(100)
    result = await db.execute(q)
    docs = result.scalars().all()
    return [_doc_to_dict(d, compact=True) for d in docs]


@router.get("/")
async def list_documents(
    client_id: str = Query(None),
    status: str = Query(None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    q = select(Document)
    tid = tenant_filter(user)
    if tid:
        q = q.filter(Document.tenant_id == tid)
    if client_id:
        q = q.filter(Document.client_id == client_id)
    else:
        from app.services.company_lifecycle import live
        q = q.filter(Document.source_document_id.is_(None), live(Document.client_id, tid))
    if status:
        q = q.filter(Document.status == status)
    q = q.order_by(Document.created_at.desc()).limit(100)
    result = await db.execute(q)
    docs = result.scalars().all()
    return [_doc_to_dict(d, compact=True) for d in docs]


@router.get("/review-queue")
async def review_queue(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    from app.services.company_lifecycle import live
    q = (
        select(Document)
        .filter(Document.status.in_(["needs_review", "failed"]), live(Document.client_id))
        .order_by(Document.created_at.desc())
    )
    tid = tenant_filter(user)
    if tid:
        q = q.filter(Document.tenant_id == tid)
    result = await db.execute(q)
    docs = result.scalars().all()
    return [_doc_to_dict(d, compact=True) for d in docs]


@router.get("/{doc_id}/file-url")
async def get_document_file_url(doc_id: str, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    """Returns a short-lived S3 presigned URL for browser preview."""
    query = select(Document).filter(Document.id == doc_id)
    if tenant_filter(user) is not None:
        query = query.where(Document.tenant_id == user.tenant_id)
    result = await db.execute(query)
    doc = result.scalar_one_or_none()
    if not doc:
        raise HTTPException(404, "Document not found")
    url = _s3_presigned_url(doc.s3_key)
    return {"url": url, "expires_in": 3600}


class LearningPreference(BaseModel):
    allowed: bool


@router.put("/{doc_id}/learning")
async def set_learning(doc_id: str, body: LearningPreference, db: AsyncSession = Depends(get_db),
                       user: User = Depends(get_current_user)):
    if user.role != "ca_admin" or not user.tenant_id:
        raise HTTPException(403, "Firm administrator required")
    doc = (await db.execute(select(Document).where(Document.id==doc_id,
        Document.tenant_id==user.tenant_id).with_for_update())).scalar_one_or_none()
    if not doc or not doc.client_id:
        raise HTTPException(404,"Company document not found")
    # Fast successive choices can share a timestamp on Windows. Preserve the
    # user's latest decision independently of the random audit ID ordering.
    from app.models.audit_log import AuditLog
    from datetime import timedelta
    latest = (await db.execute(select(AuditLog.created_at).where(
        AuditLog.entity_type=='document', AuditLog.entity_id==doc.id,
        AuditLog.tenant_id==doc.tenant_id, AuditLog.client_id==doc.client_id,
        AuditLog.action.in_(['learning_enabled','learning_disabled'])
    ).order_by(AuditLog.created_at.desc()).limit(1))).scalar_one_or_none()
    timestamp = max(datetime.utcnow(),latest+timedelta(microseconds=1)) if latest else datetime.utcnow()
    await audit_log(db, "document", doc.id, "learning_enabled" if body.allowed else "learning_disabled",
                    client_id=doc.client_id, tenant_id=doc.tenant_id, actor=user.email,created_at=timestamp)
    await db.commit()
    return {"allowed":body.allowed}


@router.get("/{doc_id}")
async def get_document(doc_id: str, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    result = await db.execute(select(Document).filter(Document.id == doc_id))
    doc = result.scalar_one_or_none()
    if not doc or (user.role != 'super_admin' and doc.tenant_id != user.tenant_id):
        raise HTTPException(404, "Document not found")
    response = _doc_to_dict(doc)
    from app.services.inventory_transformations import source_is_protected
    response['inventory_protected']=await source_is_protected(db,doc)
    if getattr(user,"role",None)=="ca_admin" and doc.client_id:
        response["learning_allowed"] = (await db.execute(select(enabled(doc)))).scalar_one()
    data = response.get("extracted_data") or {}
    if data.get("source_text") and not data.get("intelligence"):
        # Display-only checks on historical records must never invalidate approvals.
        report = await asyncio.to_thread(assess, data, {"format":"saved text"}, [])
        response["extracted_data"] = {**data, "intelligence": report}
    if doc.status=='voucher_created':
        linked=(await db.execute(select(Voucher).where(Voucher.document_id==doc.id,
            Voucher.tenant_id==doc.tenant_id))).scalars().all()
        active=[v for v in linked if v.status not in ('rejected','cancelled_in_tally')]
        response['can_correct']=bool(active) and all(v.status in ('draft','pending_approval') for v in active) and not any(
            v.tally_linked_posting or v.tally_sync_at or v.tally_voucher_id for v in linked)
    # Existing unposted credit notes and purchase orders get source-backed
    # party corrections on refresh. This is display-only and does not rewrite
    # a declaration, source, or posted voucher.
    if doc.status in ('extracted', 'needs_review') and (doc.extracted_data or {}).get('document_type') in ('credit_note', 'purchase_order'):
        client = (await db.execute(select(Client).where(
            Client.id == doc.client_id, Client.tenant_id == doc.tenant_id,
        ))).scalar_one_or_none() if doc.client_id else None
        response['extracted_data'] = normalize_credit_reference(_with_corrections(classify_invoice_direction(
            doc.extracted_data, client.trn if client else None,
            (client.tally_company or client.name) if client else ''), doc.corrections))
    return response


@router.delete("/{doc_id}")
async def delete_document(
    doc_id: str,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    result = await db.execute(select(Document).filter(Document.id == doc_id))
    doc = result.scalar_one_or_none()
    if not doc:
        raise HTTPException(404, "Document not found")
    if doc.source_document_id:
        raise HTTPException(409, "Archive the shared source from the primary company.")
    if doc.status == "archived":
        return {"message": "Document is already archived", "id": doc_id, "retained": True}
    if doc.status == "processing":
        raise HTTPException(409, "Wait for processing to finish before archiving.")
    from app.services.inventory_transformations import require_editable_source
    await require_editable_source(db,doc)
    previous_status = doc.status
    await meter(db, doc.tenant_id, doc.id, event="failed")
    doc.status = "archived"
    doc.updated_at = datetime.utcnow()
    await audit_log(db, "document", doc.id, "document_archived", client_id=doc.client_id,
                    actor=user.email, tenant_id=doc.tenant_id,
                    details={"previous_status": previous_status, "s3_key_retained": bool(doc.s3_key)})
    await db.commit()
    return {"message": "Document archived; source file and linked accounting records retained", "id": doc_id, "retained": True}


@router.patch("/{doc_id}/retention")
async def update_document_retention(
    doc_id: str,
    body: DocumentRetentionUpdate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Set a minimum retention date and/or legal hold; never physically delete evidence here."""
    if user.role not in ("ca_admin", "super_admin"):
        raise HTTPException(403, "Only a CA admin can change evidence retention or legal holds")
    doc = (await db.execute(select(Document).where(Document.id == doc_id))).scalar_one_or_none()
    if not doc:
        raise HTTPException(404, "Document not found")
    if body.legal_hold and not (body.legal_hold_reason or "").strip():
        raise HTTPException(422, "Enter a reason when placing a document on legal hold")
    if body.retention_until and doc.retention_until and body.retention_until < doc.retention_until:
        raise HTTPException(422, "Retention dates can only be extended, not shortened")

    old_values = {
        "retention_until": doc.retention_until.isoformat() if doc.retention_until else None,
        "legal_hold": bool(doc.legal_hold),
        "legal_hold_reason": doc.legal_hold_reason,
    }
    if body.retention_until:
        doc.retention_until = body.retention_until
    doc.legal_hold = body.legal_hold
    doc.legal_hold_reason = (body.legal_hold_reason or "").strip() if body.legal_hold else None
    doc.updated_at = datetime.utcnow()
    await audit_log(db, "document", doc.id, "document_retention_updated", client_id=doc.client_id,
                    actor=user.email, tenant_id=doc.tenant_id,
                    details={"before": old_values, "after": {
                        "retention_until": doc.retention_until.isoformat() if doc.retention_until else None,
                        "legal_hold": doc.legal_hold,
                        "legal_hold_reason": doc.legal_hold_reason,
                    }})
    await db.commit()
    return {
        "id": doc.id,
        "retention_until": doc.retention_until.isoformat() if doc.retention_until else None,
        "legal_hold": doc.legal_hold,
        "legal_hold_reason": doc.legal_hold_reason,
        "purge_allowed": False,
    }


@router.post("/{doc_id}/extract")
async def trigger_extraction(
    doc_id: str,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    result = await db.execute(select(Document).filter(Document.id == doc_id))
    doc = result.scalar_one_or_none()
    if not doc:
        raise HTTPException(404, "Document not found")
    if doc.source_document_id:
        raise HTTPException(409, "Re-extract the shared source from the primary company.")
    if tenant_filter(user) and doc.tenant_id != user.tenant_id:
        raise HTTPException(404, "Document not found")
    from app.services.inventory_transformations import require_editable_source
    await require_editable_source(db,doc)
    if doc.document_type == "bank_statement":
        raise HTTPException(409, "Use bank reconciliation to review this statement.")
    if doc.status in ('uploaded', 'processing'):
        raise HTTPException(409, "Extraction already queued")
    await meter(db, doc.tenant_id, doc.id)
    if doc.status in ('voucher_created','archived'):
        raise HTTPException(409,'This source is linked or archived; review the existing record instead')
    doc.status = "uploaded"
    doc.updated_at = datetime.utcnow()
    from app.services.accounting_jobs import enqueue
    await enqueue(db,tenant_id=doc.tenant_id,client_id=doc.client_id,actor_id=user.id,action='extract',
                  target_id=doc.id,request_key=f'extract:{doc.id}:{uuid.uuid4()}')
    await db.commit()
    return {"message": "Extraction restarted"}


@router.put("/{doc_id}/extracted-data")
async def update_extracted_data(
    doc_id: str,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    result = await db.execute(select(Document).filter(Document.id == doc_id))
    doc = result.scalar_one_or_none()
    if not doc:
        raise HTTPException(404, "Document not found")
    if doc.source_document_id:
        raise HTTPException(409, "Correct the shared source from the primary company, then refresh this workspace.")
    if doc.status in ('voucher_created','archived','processing','uploaded'):
        raise HTTPException(409,'This source cannot be edited in its current state')
    if user.role != "super_admin" and (not user.tenant_id or doc.tenant_id != user.tenant_id):
        raise HTTPException(404, "Document not found")
    previous = doc.extracted_data or {}
    updated = dict(payload.get("extracted_data") or previous)
    for k in ("source_text","source_text_method","source_text_coverage","source_evidence_review",
              "extraction_coverage","intelligence","multiple_invoices","corrected_fields","uncertain_fields",
              "source_recovery","model_values","statement_review","petty_cash_verified"):
        updated.pop(k, None)
        if k in previous:
            updated[k] = previous[k]
    doc.extracted_data = recheck(updated)
    doc.status = "reviewed"
    if doc.client_id and getattr(user, 'id', None):
        from app.services.master_workflow import schedule_discovery
        await schedule_discovery(db, doc.client_id, doc.tenant_id, user.id)
    doc.updated_at = datetime.utcnow()
    await audit_log(db,'document',doc.id,'source_extraction_corrected',client_id=doc.client_id,
                    tenant_id=doc.tenant_id,actor=user.email)
    if doc.client_id:
        from app.services.accounting_jobs import enqueue_company_preparation
        await enqueue_company_preparation(db,doc.client_id,doc.tenant_id,user.id,str(uuid.uuid4()))
    await db.commit()
    return {"message": "Corrections saved", "status": doc.status}


def _delivery_note_flags(extracted, invoice_date):
    """Non-blocking review flags for delivery notes outside the expected window."""
    flags = []
    if not invoice_date:
        return flags
    for dn in extracted.get("delivery_notes") or []:
        dn = dn or {}
        ds = dn.get("date")
        if not ds:
            continue
        try:
            dn_date = datetime.strptime(ds, "%Y-%m-%d").date()
        except ValueError:
            continue
        label = dn.get("number") or "Delivery note"
        if dn_date > invoice_date:
            flags.append({
                "code": "dn_after_invoice",
                "message": label + " is dated " + dn_date.strftime("%d-%m-%Y") + ", after the invoice date. Goods may not have been delivered when this was billed.",
            })
        elif (invoice_date - dn_date).days > 14:
            flags.append({
                "code": "dn_over_14_days",
                "message": label + " is dated " + dn_date.strftime("%d-%m-%Y") + ", more than 14 days before the invoice date. Check the invoice against the VAT tax point.",
            })
    return flags


DECLARED_SIDES = {
    # side chosen by the user -> (Tally document type, which role our company plays)
    "our_sales_invoice": ("sales_invoice", "issuer"),
    "supplier_invoice": ("purchase_invoice", "buyer"),
    "our_credit_note": ("credit_note", "issuer"),
    "supplier_credit_note": ("credit_note", "buyer"),
    # Receipts and payments we issue (our letterhead); the counterparty is in the Party block.
    "our_receipt_voucher": ("receipt", "issuer"),
    "our_payment_voucher": ("payment_voucher", "issuer"),
    # Cash payment to a supplier/individual (no bank; debit supplier, credit Cash ledger)
    "cash_payment_voucher": ("payment_voucher", "issuer"),
    "purchase_order": ("purchase_order", "buyer"),
    "delivery_note": ("delivery_note", "buyer"),
    "grn": ("grn", "buyer"),
    # Bank charges directly debited from the account (with optional input VAT)
    "bank_charges_voucher": ("bank_charges_voucher", "buyer"),
    # Bank interest credited to the account (no VAT)
    "bank_interest_received_voucher": ("bank_interest_received_voucher", "issuer"),
    "contra_voucher": ("contra_voucher", "issuer"),
    # Manual journal: opening balances, VAT payable settlement, depreciation, stock adjustments
    "journal_voucher": ("journal_voucher", "issuer"),
}


def _digits(value) -> str:
    return re.sub(r"\D", "", str(value or ""))


SETTLEMENT_SIDES = ("our_receipt_voucher", "our_payment_voucher", "cash_payment_voucher")


def settlement_party(doc, client_row):
    """The external party of our receipt or payment, with the address printed beside it."""
    from app.services.bookkeeping_policy import capital_receipt
    if doc.declared_side == "our_receipt_voucher" and (capital := capital_receipt(doc.extracted_data)):
        return capital, None  # The owner has no party ledger. Tally needs an account that exists.
    field = "buyer_name" if doc.declared_side == "our_receipt_voucher" else "vendor_name"
    name = _apply_declared_side(doc, client_row)[field]
    raw = doc.extracted_data or {}
    for side in ("vendor", "buyer"):
        if str(raw.get(side + "_name") or "").strip() == name:
            return name, raw.get(side + "_address")
    return name, None


def _apply_declared_side(doc, client_row) -> dict:
    """Return the extracted data with the side the user declared.
    For invoices/credit notes, the side and counterparty are verified from the PDF text layer
    (party_resolution) against our TRN.
    For receipts/payments, TRNs are not required — the AI-extracted party name is used directly."""
    side = doc.declared_side
    if side not in DECLARED_SIDES:
        raise HTTPException(400, "Choose what this document is (our sales invoice, supplier invoice or credit note) before creating a voucher.")
    doc_type, role = DECLARED_SIDES[side]
    data = dict(doc.extracted_data or {})
    data["document_type"] = doc_type
    own_name = (client_row.tally_company or client_row.name) if client_row else None

    # Receipts, payments, cash payments, bank transactions and journal vouchers carry no TRNs
    if side in ("our_receipt_voucher", "our_payment_voucher", "cash_payment_voucher",
                "bank_charges_voucher", "bank_interest_received_voucher", "journal_voucher", "contra_voucher"):
        if side == "contra_voucher":
            data["vendor_name"] = own_name
            data["buyer_name"] = own_name
            return data
        if side in ("our_receipt_voucher", "bank_interest_received_voucher"):
            # We receive payment from a customer or interest from the bank: counterparty is the payer
            counterparty = (data.get("buyer_name") or data.get("vendor_name") or "").strip()
            if counterparty and own_name and counterparty.lower() == own_name.lower():
                # AI labelled us as buyer; try vendor slot
                counterparty = (data.get("vendor_name") or "").strip()
            if not counterparty:
                if side == "bank_interest_received_voucher":
                    counterparty = "Bank Account"
                else:
                    raise HTTPException(422, "Could not determine the customer name from this receipt. Set the buyer name in the extracted data and try again.")
            data["vendor_name"], data["buyer_name"] = own_name, counterparty
        elif side == "bank_charges_voucher":
            # Bank charges us directly: bank is vendor, we are buyer
            counterparty = (data.get("vendor_name") or data.get("buyer_name") or "").strip()
            if counterparty and own_name and counterparty.lower() == own_name.lower():
                counterparty = (data.get("buyer_name") or "").strip()
            if not counterparty:
                counterparty = "Sample National Bank (TEST)"
            data["vendor_name"], data["buyer_name"] = counterparty, own_name
        elif side == "journal_voucher":
            # Internal journal: no counterparty; explicit debit/credit rows are extracted separately.
            data["vendor_name"] = own_name
            data["buyer_name"] = own_name
        else:
            # We pay a supplier (bank or cash): counterparty is the vendor
            counterparty = (data.get("vendor_name") or data.get("buyer_name") or "").strip()
            if counterparty and own_name and counterparty.lower() == own_name.lower():
                counterparty = (data.get("buyer_name") or "").strip()
            if not counterparty:
                raise HTTPException(422, "Could not determine the supplier name from this payment. Set the vendor name in the extracted data and try again.")
            data["vendor_name"], data["buyer_name"] = counterparty, own_name
            # Cash payment: force payment_method so AI service picks Cash ledger
            if side == "cash_payment_voucher":
                data["payment_method"] = "cash"
        return data

    # Invoices and credit notes require TRN validation
    if not client_row or not client_row.trn:
        raise HTTPException(400, "Set the client's TRN before creating a voucher.")
    resolved = reviewed_identity(doc, resolve_side(data.get("source_text") or "", client_row.trn))
    if not resolved.get("role"):
        raise HTTPException(422, f"Could not read our side from this document's text ({resolved.get('reason')}). Correct the TRNs below and try again.")
    if resolved["role"] != role:
        actual = "our sales document (we issued it)" if resolved["role"] == "issuer" else "a supplier document (we are the buyer)"
        raise HTTPException(422, f"Declared as {side.replace('_', ' ')}, but this document shows {actual} for TRN {client_row.trn}.")
    counterparty = (resolved.get("counterparty_name") or "").strip()
    if not counterparty:
        raise HTTPException(422, "The counterparty name is missing on this document.")
    if role == "issuer":
        data["vendor_name"], data["buyer_name"] = own_name, counterparty
        data["vendor_trn"], data["buyer_trn"] = client_row.trn, resolved["counterparty_trn"]
    else:
        data["vendor_name"], data["buyer_name"] = counterparty, own_name
        data["vendor_trn"], data["buyer_trn"] = resolved["counterparty_trn"], client_row.trn
    data["party_resolution"] = resolved
    return data


def _write_back_resolution(doc, client_row) -> bool:
    """Replace the model's party fields with the values read from the PDF text layer.
    Only when the text layer agrees with the declared side. Fields a reviewer corrected are never
    overwritten. The model's original values are kept under model_values. Returns True when written."""
    if not doc.declared_side or doc.declared_side not in DECLARED_SIDES:
        return False
    # Receipts, payments, bank transactions and journal vouchers don't use TRN resolution
    if doc.declared_side in ("our_receipt_voucher", "our_payment_voucher", "cash_payment_voucher",
                             "bank_charges_voucher", "bank_interest_received_voucher", "journal_voucher"):
        return False
    if not client_row or not client_row.trn or not doc.extracted_data:
        return False
    _, role = DECLARED_SIDES[doc.declared_side]
    resolved = resolve_side(doc.extracted_data.get("source_text") or "", client_row.trn)
    purchase_order = doc.declared_side == "purchase_order"
    if (not purchase_order and resolved.get("role") != role) or not resolved.get("role") or not resolved.get("counterparty_name"):
        return False
    own_name = client_row.tally_company or client_row.name
    counter_name = resolved["counterparty_name"].strip()
    counter_trn = resolved["counterparty_trn"]
    # A workspace or Tally alias is not the issuer name printed on the original.
    from app.services.resolution import printed_pair
    from app.services.source_decisions import usable
    if usable(doc.extracted_data):
        pair = printed_pair(doc.extracted_data["source_text"])
        if pair and pair.get(counter_trn) == counter_name and client_row.trn in pair:
            own_name = pair[client_row.trn]
    if purchase_order:
        # The buyer issues a purchase order. The other source-verified party
        # is its supplier whether the company's TRN is in the issuer or buyer
        # block in the PDF text layer.
        verified = {"vendor_name": counter_name, "vendor_trn": counter_trn,
                    "buyer_name": own_name, "buyer_trn": client_row.trn}
        role = "buyer"
    elif role == "issuer":
        verified = {"vendor_name": own_name, "vendor_trn": client_row.trn,
                    "buyer_name": counter_name, "buyer_trn": counter_trn}
    else:
        verified = {"vendor_name": counter_name, "vendor_trn": counter_trn,
                    "buyer_name": own_name, "buyer_trn": client_row.trn}
    prefix = 'buyer' if role == 'issuer' else 'vendor'
    for field in ('address', 'city', 'country'):
        if resolved.get(f'counterparty_{field}') or not (
            _digits(doc.extracted_data.get(prefix+'_trn')) == counter_trn and
            str(doc.extracted_data.get(prefix+'_name') or '').casefold() == counter_name.casefold()
        ):
            verified[f'{prefix}_{field}'] = resolved.get(f'counterparty_{field}')
    corrected = set((doc.corrections or {}).keys())
    data = dict(doc.extracted_data)
    model_values = dict(data.get("model_values") or {})
    for field, value in verified.items():
        if field in corrected:
            continue
        model_values.setdefault(field, data.get(field))
        data[field] = value
    data["model_values"] = model_values
    data["party_resolution"] = resolved
    data["trn_review"] = _trn_problems(data)
    doc.extracted_data = data
    return True


CORRECTABLE_FIELDS = {"vendor_name", "vendor_trn", "buyer_name", "buyer_trn", "invoice_number",
                      "invoice_date", "due_date", "subtotal", "vat_amount", "total_amount","line_items",
                      "journal_entries",
                      'reference_invoice_number','related_invoice_number','settles_invoice_number','purchase_order_number','payment_reference',
                      'delivery_note_number','receipt_note_number','delivery_notes','receipt_notes','currency','vat_rate'}
AMOUNT_FIELDS = {"subtotal", "vat_amount", "total_amount"}
DATE_FIELDS = {"invoice_date", "due_date"}


def _trn_problems(data: dict) -> list:
    problems = []
    for field in ("vendor_trn", "buyer_trn"):
        value = data.get(field)
        if value and len(_digits(value)) != 15:
            problems.append({"field": field, "value": value, "digits": len(_digits(value))})
    return problems


def recheck(data):
    prior = data.get("intelligence") or {}
    if not prior:
        return data
    report = assess(data, prior["profile"], [])
    if prior.get("blocked"):
        report["blocked"] = True
    report["issues"].append("Confirm edited fields against the original source.")
    known = {f["field"]:f["evidence"] for f in prior["fields"] if f.get("evidence")}
    for field in report["fields"]:
        old = known.get(field["field"])
        if old and field["evidence"] and field["evidence"]["text"] == old["text"]:
            field["evidence"] = old
            field["strength"] = min(field["strength"], int(old.get("confidence",100)))
    return {**data, "intelligence": report}


def _with_corrections(extracted: dict, corrections: dict | None) -> dict:
    """Layer reviewer corrections over the model's output, so a re-extraction never undoes them."""
    if not corrections:
        return extracted
    merged = dict(extracted or {})
    merged.update(corrections)
    if 'invoice_number' in corrections:
        merged['document_number']=corrections['invoice_number']
        kind=merged.get('document_type')
        if kind=='delivery_note': merged['delivery_note_number']=corrections['invoice_number']
        if kind in ('receipt_note','grn'): merged['receipt_note_number']=corrections['invoice_number']
    if 'invoice_date' in corrections: merged['document_date']=corrections['invoice_date']
    merged["trn_review"] = _trn_problems(merged)
    merged["corrected_fields"] = sorted(corrections)
    return merged


class AccountingReviewRequest(BaseModel):
    expected_updated_at: datetime
    reviewed: bool
    terms: dict

class BundleReviewRequest(BaseModel):
    expected_updated_at:datetime
    reviewed:bool
    ranges:list[dict]

@router.post('/{doc_id}/split-bundle')
async def split_document_bundle(doc_id:str,body:BundleReviewRequest,db=Depends(get_db),user=Depends(get_current_user)):
    from app.services.document_bundles import PageRange,split_pdf
    import io
    if user.role!='ca_admin' or not user.tenant_id:raise HTTPException(403,'An administrator must review bundle boundaries')
    doc=(await db.execute(select(Document).where(Document.id==doc_id,Document.tenant_id==user.tenant_id)
        .with_for_update())).scalar_one_or_none()
    if not doc or not doc.client_id:raise HTTPException(404,'Company source not found')
    from app.services.inventory_transformations import require_editable_source
    await require_editable_source(db,doc)
    if not body.reviewed or body.expected_updated_at!=doc.updated_at or doc.file_type!='pdf' or doc.status=='archived':
        raise HTTPException(409,'Review the latest complete PDF and its page boundaries')
    if (await db.execute(select(Voucher.id).where(Voucher.document_id==doc.id,
        Voucher.status.notin_(['rejected','cancelled_in_tally'])))).first():
        raise HTTPException(409,'A source with an active financial entry cannot be split')
    if not 1<=len(body.ranges)<=80:raise HTTPException(422,'Review between one and 80 complete document ranges')
    path=await asyncio.to_thread(_download_from_s3_to_temp,doc.s3_key,'.pdf')
    try:
        ranges=[PageRange.model_validate(r) for r in body.ranges]
        chunks=await asyncio.to_thread(split_pdf,path,ranges)
    except ValueError as exc:raise HTTPException(422,str(exc)) from exc
    finally:
        try:os.unlink(path)
        except OSError:pass
    parent_id,client_id,filename=doc.id,doc.client_id,doc.file_name
    manifest=[r.model_dump() for r in ranges]
    existing_manifest=(doc.extracted_data or {}).get('reviewed_bundle_ranges')
    if existing_manifest and existing_manifest!=manifest:
        raise HTTPException(409,'This retained bundle already has reviewed boundaries. Use its existing child sources.')
    doc.status='reviewed';doc.document_type='supporting_file'
    doc.extracted_data={**(doc.extracted_data or {}),'document_type':'supporting_file','supporting_document_category':'reviewed_document_bundle','reviewed_bundle_ranges':manifest}
    await audit_log(db,'document',doc.id,'bundle_boundaries_reviewed',tenant_id=user.tenant_id,client_id=client_id,
        actor=user.email,details={'ranges':[r.model_dump() for r in ranges]})
    await db.commit()
    children=[]
    for label,content in chunks:
        previous=(await db.execute(select(Document).where(Document.bundle_parent_id==parent_id,
            Document.bundle_range==label,Document.tenant_id==user.tenant_id,Document.client_id==client_id,
            Document.status!='archived'))).scalar_one_or_none()
        if previous:children.append({'id':previous.id,'pages':label});continue
        uploaded=await upload_document(BackgroundTasks(),client_id,
            UploadFile(filename=f'{Path(filename).stem}__pages_{label}.pdf',file=io.BytesIO(content)),None,db,user)
        child=await db.get(Document,uploaded['id']);child.bundle_parent_id=parent_id;child.bundle_range=label
        await audit_log(db,'document',child.id,'bundle_child_created',tenant_id=user.tenant_id,client_id=client_id,
            actor=user.email,details={'parent_id':parent_id,'pages':label})
        await db.commit();children.append({'id':child.id,'pages':label})
    return {'parent_id':parent_id,'children':children,'message':'Complete source retained; each reviewed document is queued for extraction and separate review.'}


@router.put('/{doc_id}/accounting-terms')
async def review_accounting_terms(doc_id: str, body: AccountingReviewRequest,
                                 db=Depends(get_db),user=Depends(get_current_user)):
    from app.services.extended_accounting import AccountingTerms,source_hash,prepare_source
    from app.services.accounting_pipeline import verify_company_identity
    from app.services.accounting_jobs import enqueue
    if user.role!='ca_admin' or not user.tenant_id:
        raise HTTPException(403,'A company administrator must review accounting terms')
    doc=(await db.execute(select(Document).where(Document.id==doc_id,
        Document.tenant_id==user.tenant_id).with_for_update())).scalar_one_or_none()
    if not doc or not doc.client_id:raise HTTPException(404,'Company source not found')
    from app.services.inventory_transformations import require_editable_source
    await require_editable_source(db,doc)
    if not body.reviewed or doc.updated_at!=body.expected_updated_at:
        raise HTTPException(409,'Review the latest source revision before confirming accounting terms')
    if doc.status in ('uploaded','processing','failed','archived'):
        raise HTTPException(409,'An active extracted source is required')
    vouchers=(await db.execute(select(Voucher).where(Voucher.document_id==doc.id,
        Voucher.tenant_id==user.tenant_id).with_for_update())).scalars().all()
    if any(v.status not in ('draft','pending_approval','rejected') or v.tally_post_started_at or
           v.tally_linked_posting or v.tally_voucher_id for v in vouchers):
        raise HTTPException(409,'Posted, approved or uncertain entries require controlled correction')
    client=await db.get(Client,doc.client_id)
    if client.tenant_id!=user.tenant_id or not client.is_active:raise HTTPException(404,'Company unavailable')
    doc.extracted_data=classify_invoice_direction(doc.extracted_data or {},client.trn,client.tally_company or client.name)
    _write_back_resolution(doc,client)
    if not doc.declared_side:
        doc.declared_side=(doc.extracted_data or {}).get('verified_declared_side') or {
            'receipt':'our_receipt_voucher','payment_voucher':'our_payment_voucher',
            'journal_voucher':'journal_voucher','contra_voucher':'contra_voucher',
            'bank_charges_voucher':'bank_charges_voucher','bank_interest_received_voucher':'bank_interest_received_voucher'
        }.get((doc.extracted_data or {}).get('document_type'))
    doc.extracted_data=normalize_credit_reference(_with_corrections(_apply_declared_side(doc,client),doc.corrections))
    source=_with_corrections(doc.extracted_data,doc.corrections)
    try:
        terms=AccountingTerms.model_validate(body.terms)
        prepare_source(source,terms)
        day=date.fromisoformat(source.get('document_date') or source.get('invoice_date'))
    except (ValueError,TypeError) as exc:raise HTTPException(422,str(exc)) from exc
    if client.period_locked_until and day<=client.period_locked_until:raise HTTPException(409,'The source accounting period is locked')
    await verify_company_identity(client,day)
    from app.services.extended_accounting import verify_asset_account
    await verify_asset_account(client,terms)
    doc.accounting_review=dict(terms=terms.model_dump(mode='json'),source_hash=source_hash(doc),
        source_hash_version=3,
        client_id=client.id,tenant_id=client.tenant_id,company_guid=client.tally_setup['company_guid'],
        reviewed_by=user.email,reviewed_at=datetime.utcnow().isoformat())
    for v in vouchers:
        if v.status!='rejected':v.status='rejected';v.rejection_reason='Superseded by reviewed accounting terms'
    doc.status='reviewed';doc.updated_at=datetime.utcnow()
    from app.models.accounting_work import AccountingReview
    from app.services.accounting_pipeline import source_fingerprint
    field_review=(await db.execute(select(AccountingReview).where(AccountingReview.document_id==doc.id)
        .with_for_update())).scalar_one_or_none()
    if not field_review:
        field_review=AccountingReview(document_id=doc.id,tenant_id=user.tenant_id,client_id=client.id)
        db.add(field_review)
    field_review.confirmed_source_hash=source_fingerprint(doc)
    field_review.source_reviewed_by=user.email;field_review.source_reviewed_at=datetime.utcnow()
    field_review.state='preparing';field_review.fingerprint=None
    await audit_log(db,'document',doc.id,'accounting_terms_reviewed',client_id=client.id,
        tenant_id=user.tenant_id,actor=user.email,details=doc.accounting_review)
    await enqueue(db,tenant_id=user.tenant_id,client_id=client.id,actor_id=user.id,
        action='prepare',target_id=doc.id,request_key='terms:'+str(uuid.uuid4()))
    await db.commit()
    return {'message':'Accounting terms reviewed. A fresh proposal is queued; posting requires separate approval.'}


@router.put("/{doc_id}/corrections")
async def correct_document_fields(
    doc_id: str,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    from app.services.audit_service import log as audit_log
    fields = (payload or {}).get("fields") or {}
    line_edit = payload.get("line_edit")
    unknown = sorted(set(fields) - CORRECTABLE_FIELDS)
    if unknown:
        raise HTTPException(400, f"These fields cannot be corrected: {', '.join(unknown)}")
    result = await db.execute(select(Document).filter(Document.id == doc_id).with_for_update().execution_options(populate_existing=True))
    doc = result.scalar_one_or_none()
    tid = tenant_filter(user)
    if not doc or (tid and doc.tenant_id != tid):
        raise HTTPException(404, "Document not found")
    from app.services.inventory_transformations import require_editable_source
    await require_editable_source(db,doc)
    if doc.source_document_id:
        raise HTTPException(409, "Correct the shared source from the primary company, then refresh this workspace.")
    if payload.get("expected_client_id"):
        if payload["expected_client_id"] != doc.client_id or not payload.get("expected_updated_at"):
            raise HTTPException(409, "Refresh this company before editing invoice identity.")
        client = await db.get(Client, doc.client_id)
        source = resolve_side((doc.extracted_data or {}).get("source_text") or "", client.trn)
        prefix = "vendor" if source.get("role") == "buyer" else "buyer"
        from app.services.party_resolution import looks_like_address
        name = str(fields.get(prefix+"_name") or "").strip()
        if (not name or looks_like_address(name) or len(name)>255 or not source.get("role")
                or source.get("counterparty_trn") != fields.get(prefix+"_trn")):
            raise HTTPException(422, "Check legal name and TRN against the printed counterparty block.")
    if payload.get('expected_updated_at') and payload['expected_updated_at']!=doc.updated_at.isoformat():
        raise HTTPException(409,'The source changed in another session. Reload it before correcting fields.')
    if doc.status in ('archived','uploaded','processing','failed'):
        raise HTTPException(409,'Wait for an active extracted document before correcting its fields')
    linked=(await db.execute(select(Voucher).where(Voucher.document_id==doc.id,
        Voucher.tenant_id==doc.tenant_id).with_for_update())).scalars().all()
    if any(v.tally_linked_posting or v.tally_sync_at or v.tally_voucher_id or
        v.status not in ('draft','pending_approval','rejected') for v in linked):
        raise HTTPException(409,'Withdraw an unposted approval first. Posted or uncertain accounting requires controlled correction.')
    if not doc.extracted_data:
        raise HTTPException(400, "No extracted data to correct. Run extraction first.")

    if line_edit is not None:
        import copy
        lines = copy.deepcopy(doc.extracted_data.get("line_items") or [])
        if not isinstance(line_edit,dict) or fields or not payload.get("expected_updated_at"):
            raise HTTPException(422,"A single versioned line correction is required")
        index, column = line_edit.get("index"), line_edit.get("column")
        if type(index) is not int or not 0 <= index < len(lines) or column not in (
                "description","quantity","unit","unit_price","amount","discount_amount","vat_rate","sku","item_code","per"):
            raise HTTPException(422,"Unknown source line or column")
        lines[index][column] = line_edit.get("value")
        fields = {"line_items":lines}
    clean = {}
    for field, raw in fields.items():
        if field in ('delivery_notes','receipt_notes'):
            if not isinstance(raw,list) or len(raw)>100: raise HTTPException(422,'Review at most 100 supporting note references')
            from app.services.trading_details import DeliveryNote,ReceiptNote
            permitted=set((DeliveryNote if field=='delivery_notes' else ReceiptNote).model_fields)|{'number'}
            key='delivery_note_no' if field=='delivery_notes' else 'receipt_note_no'
            numbers=[]
            for note in raw:
                if not isinstance(note,dict) or set(note)-permitted: raise HTTPException(422,'A supporting note contains unsupported fields')
                number=str(note.get(key) or note.get('number') or '').strip()
                if not number or len(number)>120: raise HTTPException(422,'Every supporting note needs a valid reference')
                numbers.append(number.casefold())
            if len(numbers)!=len(set(numbers)): raise HTTPException(422,'Supporting note references must be unique')
            clean[field]=raw
            continue
        if field=='line_items':
            import math
            if not isinstance(raw,list) or len(raw)>500: raise HTTPException(422,'Review at most 500 source lines')
            allowed={'description','date','sku','item_code','quantity','unit','unit_price','per','amount','discount_amount','vat_rate',
                'godown','batch','cost_centre','reference','notes','ledger_name','debit','credit','balance'}
            rows=[]
            original_lines = doc.extracted_data.get('line_items') or []
            for index, row in enumerate(raw):
                if not isinstance(row, dict):
                    raise HTTPException(422,'A source line contains unsupported fields')
                original = original_lines[index] if index < len(original_lines) else {}
                # Preserve read-only extraction metadata on round trips. Never accept a
                # new or modified extension from a correction request.
                extra = set(row) - allowed
                if extra and (not isinstance(original, dict) or any(
                        k not in original or type(row[k]) is not type(original[k]) or original[k] != row[k]
                        for k in extra)):
                    raise HTTPException(422,'A source line contains unsupported fields')
                normalized = {k: original[k] for k in extra}
                for key,value in row.items():
                    if key in extra:
                        continue
                    if key in {'quantity','unit_price','amount','discount_amount','vat_rate','debit','credit','balance'}:
                        try: value=None if value in ('',None) else float(str(value).replace(',',''))
                        except (ValueError,TypeError): raise HTTPException(422,'Source quantities, rates and amounts must be numbers')
                        if value is not None and (not math.isfinite(value) or key=='discount_amount' and value<0 or key=='vat_rate' and not 0<=value<=100):
                            raise HTTPException(422,'Review an invalid source quantity, rate or amount')
                    elif value is not None:
                        value=str(value).strip()
                        if len(value)>2000: raise HTTPException(422,'A source line field is too long')
                    normalized[key]=value
                if not normalized.get('description'): raise HTTPException(422,'Every source line needs a description')
                rows.append(normalized)
            clean[field]=rows
            continue
        if field=='journal_entries':
            import math
            if not isinstance(raw,list) or len(raw)>500: raise HTTPException(422,'Review at most 500 journal entries')
            allowed={'ledger_name','debit','credit','notes'}
            rows=[]
            for row in raw:
                if not isinstance(row,dict) or set(row)-allowed: raise HTTPException(422,'A journal entry contains unsupported fields')
                normalized={}
                ledger=str(row.get('ledger_name') or '').strip()
                if len(ledger)>2000: raise HTTPException(422,'A journal ledger name is too long')
                normalized['ledger_name']=ledger
                for key in ('debit','credit'):
                    try: value=None if row.get(key) in ('',None) else float(str(row.get(key)).replace(',',''))
                    except (ValueError,TypeError): raise HTTPException(422,'Journal debit and credit amounts must be numbers')
                    if value is not None and (not math.isfinite(value) or value<0):
                        raise HTTPException(422,'Journal debit and credit amounts must be finite and non-negative')
                    normalized[key]=value
                note=row.get('notes')
                normalized['notes']=str(note).strip()[:2000] if note is not None else None
                rows.append(normalized)
            clean[field]=rows
            continue
        value = "" if raw is None else str(raw).strip()
        if field.endswith("_trn"):
            value = _digits(value)
        elif field=='currency' and value:
            value=value.upper()
            if not re.fullmatch('[A-Z]{3}',value): raise HTTPException(422,'Currency must be a three-letter code')
        elif field=='vat_rate' and value:
            from math import isfinite
            try: value=float(value)
            except ValueError: raise HTTPException(422,'VAT rate must be a number')
            if not isfinite(value) or not 0<=value<=100: raise HTTPException(422,'Review the source VAT percentage')
        elif field in AMOUNT_FIELDS and value:
            try:
                value = round(float(value.replace(",", "")), 2)
                from math import isfinite
                if not isfinite(value): raise ValueError('Non-finite amount')
            except ValueError:
                raise HTTPException(400, f"{field} must be a number")
        elif field in DATE_FIELDS and value:
            try:
                value = date.fromisoformat(value).isoformat()
            except ValueError:
                raise HTTPException(400, f"{field} must be a date in YYYY-MM-DD format")
        clean[field] = value if value != "" else None

    current = dict(doc.extracted_data or {})
    changed = {f: v for f, v in clean.items() if current.get(f) != v}
    if not changed:
        return {"id": doc.id, "changed": [], "trn_review": _trn_problems(current)}

    for v in linked:
        if v.status in ('draft','pending_approval'):
            v.status='rejected'; v.rejection_reason='Superseded by corrected source'; v.updated_at=datetime.utcnow()
            await audit_log(db,'voucher',v.id,'superseded_by_source_correction',client_id=doc.client_id,
                tenant_id=doc.tenant_id,actor=user.email,details={'fields':sorted(changed),'retained':True})
    if linked: doc.status='reviewed'; doc.declared_side=None

    for field, new_value in changed.items():
        await audit_log(db, "document", doc.id, "field_corrected", client_id=doc.client_id,tenant_id=doc.tenant_id,actor=user.email,
                        details={"field": field, "old": current.get(field), "new": new_value,
                                 "by": getattr(user, "email", None)})
    corrections = dict(doc.corrections or {})
    corrections.update(changed)
    doc.corrections = corrections
    doc.extracted_data = recheck(_with_corrections(current, corrections))
    doc.updated_at = datetime.utcnow()
    if doc.client_id and getattr(user,'id',None):
        from app.services.accounting_jobs import enqueue_company_preparation
        from app.services.master_workflow import schedule_discovery
        await schedule_discovery(db, doc.client_id, doc.tenant_id, user.id)
        await enqueue_company_preparation(db,doc.client_id,doc.tenant_id,user.id,str(uuid.uuid4()))
    await db.commit()
    return {"id": doc.id, "changed": sorted(changed), "trn_review": doc.extracted_data.get("trn_review") or []}


@router.put("/{doc_id}/declared-side")
async def set_declared_side(
    doc_id: str,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    side = (payload or {}).get("declared_side")
    if side not in DECLARED_SIDES:
        raise HTTPException(400, f"declared_side must be one of: {', '.join(DECLARED_SIDES)}")
    result = await db.execute(select(Document).filter(Document.id == doc_id))
    doc = result.scalar_one_or_none()
    tid = tenant_filter(user)
    if not doc or (tid and doc.tenant_id != tid):
        raise HTTPException(404, "Document not found")
    if doc.source_document_id:
        raise HTTPException(409, "Set the document role on the shared source in the primary company.")
    if doc.status == "voucher_created":
        raise HTTPException(409, "A voucher already exists for this document")
    from app.services.inventory_transformations import require_editable_source
    await require_editable_source(db,doc)
    doc.declared_side = side
    client_row = (await db.execute(select(Client).filter(Client.id == doc.client_id))).scalar_one_or_none()
    written = _write_back_resolution(doc, client_row)
    if doc.client_id and getattr(user,'id',None):
        from app.services.master_workflow import schedule_discovery
        await schedule_discovery(db, doc.client_id, doc.tenant_id, user.id)
        from app.services.accounting_jobs import enqueue_company_preparation
        await enqueue_company_preparation(db,doc.client_id,doc.tenant_id,user.id,str(uuid.uuid4()))
    await db.commit()
    return {"id": doc.id, "declared_side": side, "verified_from_text": written}


async def _vendor_default_for(db: AsyncSession, tenant_id: str, client_id: str, data: dict):
    """Saved default expense ledger for this supplier, or None."""
    key = vendor_key(data.get("vendor_name"), data.get("vendor_trn"))
    if key == "name:":
        return None
    row = (await db.execute(
        select(VendorDefault).filter(
            VendorDefault.tenant_id == tenant_id,
            VendorDefault.client_id == client_id,
            VendorDefault.vendor_key == key,
        )
    )).scalar_one_or_none()
    return row


@router.post("/{doc_id}/create-voucher")
async def create_voucher_from_document(
    doc_id: str,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    result = await prepare_document_voucher(doc_id, db, user)
    await db.commit()
    return result


async def prepare_document_voucher(doc_id, db, user, *, decision=None):
    """Build a reviewed-source draft within the caller's transaction."""
    result = await db.execute(select(Document).filter(Document.id == doc_id).with_for_update())
    doc = result.scalar_one_or_none()
    if not doc:
        raise HTTPException(404, "Document not found")
    tid=tenant_filter(user)
    if tid and doc.tenant_id!=tid: raise HTTPException(404,'Document not found')
    from app.services.inventory_transformations import require_editable_source
    await require_editable_source(db,doc)
    if doc.status in ('archived','uploaded','processing','failed'):
        raise HTTPException(409,'An active extracted document is required')
    active=(await db.execute(select(Voucher.id).where(Voucher.document_id==doc.id,
        Voucher.tenant_id==doc.tenant_id,Voucher.status.notin_(['rejected','cancelled_in_tally'])))).first()
    if active: raise HTTPException(409,'A voucher already exists for this source document')
    if not doc.extracted_data:
        raise HTTPException(400, "No extracted data. Run extraction first.")
    if doc.declared_side in {"delivery_note", "grn", "purchase_order"}:
        raise HTTPException(400, "Purchase orders, delivery notes and GRNs are memo-only records. Save them from the logistics panel; they do not create vouchers.")
    if doc.extracted_data.get("document_type") == "bank_statement":
        raise HTTPException(400, "A bank statement is reconciled, not posted as a voucher. Use Bank Reconciliation to match its lines to vouchers.")
    client_row = (await db.execute(select(Client).filter(Client.id == doc.client_id))).scalar_one_or_none()
    from app.services.decision_engine import source_hold
    if client_row:
        reason = source_hold(doc,client_row)
        if reason:
            raise HTTPException(422,reason)
    _write_back_resolution(doc, client_row)
    doc.extracted_data = normalize_credit_reference(_with_corrections(doc.extracted_data, doc.corrections))
    if doc.extracted_data.get("intelligence"):
        from app.services.accounting_pipeline import verify_source_quality
        await verify_source_quality(db, doc)
    # Receipts, payments, bank transactions and journal vouchers don't carry TRNs
    if doc.declared_side not in ("our_receipt_voucher", "our_payment_voucher", "cash_payment_voucher",
                                 "bank_charges_voucher", "bank_interest_received_voucher", "journal_voucher", "contra_voucher"):
        trn_flags = doc.extracted_data.get("trn_review") or []
        if trn_flags:
            details = "; ".join(f"{t['field']} '{t['value']}' has {t['digits']} digits (must be 15)" for t in trn_flags)
            raise HTTPException(400, f"TRN needs review before creating a voucher: {details}")

    if doc.declared_side in ("our_credit_note", "supplier_credit_note"):
        if doc.extracted_data.get('credit_reference_review'):
            raise HTTPException(422, doc.extracted_data['credit_reference_review'])
        if not doc.extracted_data.get("reference_invoice_number"):
            raise HTTPException(422, "This credit note has no referenced invoice. Correct the invoice number it refers to before creating the voucher.")

    # Duplicate detection: check if a voucher for this invoice number already exists
    from app.api.v1.vouchers import check_duplicate_invoice
    invoice_number = (
        doc.extracted_data.get("document_number")
        or doc.extracted_data.get("invoice_number")
    )
    kind={'supplier_invoice':'Purchase','our_sales_invoice':'Sales','supplier_credit_note':'Debit Note',
        'our_credit_note':'Credit Note','our_payment_voucher':'Payment','cash_payment_voucher':'Payment',
        'our_receipt_voucher':'Receipt','bank_charges_voucher':'Payment','bank_interest_received_voucher':'Receipt',
        'journal_voucher':'Journal','contra_voucher':'Contra'}.get(doc.declared_side)
    party_name=doc.extracted_data.get('buyer_name' if doc.declared_side in ('our_sales_invoice','our_credit_note','our_receipt_voucher') else 'vendor_name')
    duplicate_id = await check_duplicate_invoice(db, doc.client_id, invoice_number or "",party_name=party_name,
        voucher_type=kind,tenant_id=doc.tenant_id)
    if duplicate_id:
        raise HTTPException(
            409,
            f"Duplicate invoice detected. A voucher for invoice '{invoice_number}' "
            f"already exists (voucher ID: {duplicate_id}). "
            "Open the existing voucher or correct the source reference if this is a different document."
        )

    client_row = (await db.execute(select(Client).filter(Client.id == doc.client_id))).scalar_one_or_none()
    own_name = (client_row.tally_company or client_row.name) if client_row else None
    data = _apply_declared_side(doc, client_row)
    from app.services.extended_accounting import reviewed_terms,prepare_source,finish_suggestion
    accounting_terms=reviewed_terms(doc,client_row)
    if accounting_terms and accounting_terms.reviewed_expense_ledger:
        data['default_expense_ledger']=accounting_terms.reviewed_expense_ledger
    vd = await _vendor_default_for(db, tenant_filter(user) or "system", doc.client_id, data)
    if accounting_terms and accounting_terms.asset_treatment:
        from app.services.extended_accounting import verify_asset_account
        await verify_asset_account(client_row,accounting_terms)
    elif vd:
        data["default_expense_ledger"] = vd.expense_ledger
        if vd.cost_centre and not data.get("cost_centre"):
            data["cost_centre"] = vd.cost_centre
    else:
        from app.services.expense_selection import select_service_expense
        data = await select_service_expense(db, client_row, data)
    if doc.declared_side == "our_sales_invoice" and client_row:
        from app.services.expense_selection import service_income_ledger
        data = {**data, "service_income_ledger": service_income_ledger(client_row)}
    accounting_context=None
    if accounting_terms:
        try:data,accounting_context=prepare_source(data,accounting_terms)
        except ValueError as exc:raise HTTPException(422,str(exc)) from exc
    try:
        from app.services.extended_accounting import apply_advance
        advance=await apply_advance(db,client_row,doc,accounting_terms,data) if accounting_terms else None
        suggestion = advance[0] if advance else suggest_voucher_entries(data, own_company=own_name)
        if accounting_terms:
            if advance:accounting_context.update(advance[1])
            suggestion=finish_suggestion(suggestion,data,accounting_terms,accounting_context)
            from app.services.extended_accounting import settlement_fx
            accounting_context['calculation_source']={k:data.get(k) for k in ('document_date','document_number')}
            suggestion=await settlement_fx(db,client_row,suggestion,accounting_terms,accounting_context)
        if suggestion.get("needs_review"):
            raise HTTPException(status_code=422, detail=suggestion.get("review_reason", "Needs review"))
        if not accounting_terms and not vd:
            from app.services.expense_selection import reuse_standard_account
            await reuse_standard_account(db, client_row, suggestion, data)
    except ValueError as exc:
        raise HTTPException(400, str(exc))

    if suggestion.get('voucher_type') in ('Credit Note','Debit Note') and suggestion.get('stock_items'):
        from app.services.return_stock import prepare_return_stock
        from app.services.trading_details import normalize_stock_items
        suggestion['stock_items'] = await prepare_return_stock(db, doc,
            normalize_stock_items(suggestion['stock_items'],suggestion['voucher_type']),suggestion['voucher_type'],
            decision=decision)
        from app.services.return_review import price_only
        if not suggestion['stock_items'] and price_only(doc):
            suggestion['invoice_subtype'] = 'accounting_invoice'  # Confirmed: a price change, no goods moved.

    # Extraction suggestions must not become chart entries without review.
    tid = tenant_filter(user) or "system"


    extracted = doc.extracted_data or {}
    side_party_field = {
        "our_sales_invoice": "buyer_name",
        "supplier_invoice": "vendor_name",
        "our_credit_note": "buyer_name",
        "supplier_credit_note": "vendor_name",
        "our_receipt_voucher": "buyer_name",
        "our_payment_voucher": "vendor_name",
        "cash_payment_voucher": "vendor_name",
        "bank_charges_voucher": "vendor_name",
        "bank_interest_received_voucher": "vendor_name",
    }.get(doc.declared_side)
    voucher_party = extracted.get(side_party_field) if side_party_field else (own_name or "")
    party_address = extracted.get("buyer_address") if side_party_field == "buyer_name" else extracted.get("vendor_address")
    if doc.declared_side in SETTLEMENT_SIDES:
        # Our own vouchers print us as issuer, so extraction can put us in the party slot.
        # Use the counterparty already resolved for the ledger lines.
        voucher_party, party_address = settlement_party(doc, client_row)
    if accounting_context and accounting_context.get('counterparty'):
        voucher_party=accounting_context['counterparty']
    delivery_notes = _delivery_notes_from_extracted(extracted) if str(suggestion.get("voucher_type", "")).lower() != "purchase" else []
    logistics_mode = "references_only"
    allocation_review = None
    from app.services.delivery_allocation import requires_linked_notes
    if (str(suggestion.get("voucher_type", "")).lower() in ("sales", "purchase")
            and suggestion.get("invoice_subtype") == "item_invoice" and
            await requires_linked_notes(db, doc, extracted, purchase=suggestion.get('voucher_type') == 'Purchase')):
        from app.services.delivery_allocation import allocate_delivery_notes
        allocated_notes, ready, allocation_review = await allocate_delivery_notes(
            db, doc, extracted, suggestion.get("stock_items") or [], purchase=str(suggestion.get("voucher_type", "")).lower() == "purchase"
        )
        if ready:
            if str(suggestion.get("voucher_type", "")).lower() != "purchase":
                delivery_notes = allocated_notes
            logistics_mode = "linked_notes"

    from app.services.trading_details import normalize_stock_items
    voucher = Voucher(
        id=str(uuid.uuid4()),
        tenant_id=tenant_filter(user) or "system",
        client_id=doc.client_id,
        document_id=doc.id,
        voucher_type=suggestion.get("voucher_type", "journal"),
        declared_side=doc.declared_side,
        invoice_subtype=suggestion.get("invoice_subtype", "accounting_invoice"),
        narration=suggestion.get("narration", ""),
        amount=float(suggestion.get("total_amount") or 0),
        tax_amount=float(accounting_context['base_tax'] if accounting_context else extracted.get("vat_amount") or 0),
        accounting_context=accounting_context,
        currency=suggestion.get("currency", "AED"),
        ledger_entries=suggestion.get("entries", []),
        stock_items=normalize_stock_items(suggestion.get("stock_items") or [], suggestion.get("voucher_type")),
        party_name=voucher_party or extracted.get("vendor_name") or extracted.get("buyer_name"),
        party_address=party_address,
        created_by=getattr(user, "email", None) or getattr(user, "username", None),
        bill_ref=(next((e.get("bill_ref") for e in suggestion.get("entries", []) if e.get("bill_ref")), None)
                  if suggestion.get("voucher_type") in ("Receipt", "Payment") else invoice_number) or None,
        dispatch_details=extracted.get("dispatch_details"),
        reference_invoice=extracted.get("reference_invoice_number") or None,
        delivery_notes=delivery_notes,
        logistics_mode=logistics_mode,
        receipt_notes=(allocated_notes if logistics_mode == "linked_notes" else _receipt_notes_from_extracted(extracted)) if str(suggestion.get("voucher_type", "")).lower() == "purchase" else [],
        voucher_date=datetime.strptime(extracted["document_date"], "%Y-%m-%d").date()
            if extracted.get("document_date") else date.today(),
        status="draft",
    )
    db.add(voucher)
    voucher.review_flags = _delivery_note_flags(extracted, voucher.voucher_date)
    if allocation_review and delivery_notes:
        voucher.review_flags.append({"code": "delivery_allocation_review", "message": allocation_review})

    from app.services.audit_service import log as audit_log
    from app.services.benchmark_provenance import proposal_digest
    await audit_log(db, "voucher", voucher.id, "created_from_document",
                    client_id=doc.client_id,
                    details={"document_id": doc.id, "invoice_number": invoice_number,
                             "proposal_digest_v1": proposal_digest(voucher),
                             "proposal_release": settings.RELEASE_SHA,
                             "voucher_type": voucher.voucher_type, "amount": float(voucher.amount)},
                    tenant_id=tenant_filter(user))

    doc.status = "voucher_created"
    doc.updated_at = datetime.utcnow()
    await db.flush()
    return {
        "id": voucher.id,
        "voucher_id": voucher.id,
        "voucher_type": voucher.voucher_type,
        "amount": float(voucher.amount),
        "status": voucher.status,
        "logistics_mode": logistics_mode,
        "delivery_allocation_ready": logistics_mode == "linked_notes",
        "delivery_allocation_review": allocation_review,
    }


# â”€â”€ Ledger auto-create â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def _doc_to_dict_base(doc: Document) -> dict:
    return {
        "id": doc.id,
        "client_id": doc.client_id,
        "source_document_id": doc.source_document_id,
        "accounting_review": getattr(doc,"accounting_review",None),
        "bundle_parent_id": getattr(doc,"bundle_parent_id",None),
        "bundle_range": getattr(doc,"bundle_range",None),
        "filename": doc.file_name,
        "file_name": doc.file_name,
        "file_type": doc.file_type,
        "s3_key": doc.s3_key,
        "status": doc.status,
        "extraction_status": doc.status,
        "document_type": doc.document_type,
        "confidence_score": doc.confidence_score,
        "is_handwritten": doc.is_handwritten,
        "extracted_data": None if doc.status == "processing" else doc.extracted_data,
        "notes": doc.notes,
        "retention_until": doc.retention_until.isoformat() if doc.retention_until else None,
        "legal_hold": bool(doc.legal_hold),
        "legal_hold_reason": doc.legal_hold_reason,
        "uploaded_by": doc.uploaded_by,
        "created_at": doc.created_at.isoformat() if doc.created_at else None,
        "updated_at": doc.updated_at.isoformat() if doc.updated_at else None,
    }

@router.patch("/{doc_id}/assign-client")
async def assign_client(
    doc_id: str,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Assign or reassign a client to a document."""
    result = await db.execute(select(Document).filter(Document.id == doc_id))
    doc = result.scalar_one_or_none()
    tid = tenant_filter(user)
    if not doc or (tid and doc.tenant_id != tid):
        raise HTTPException(404, "Document not found")
    from app.services.inventory_transformations import require_editable_source
    await require_editable_source(db,doc)
    if doc.source_document_id or (await db.execute(select(Document.id).where(
        Document.tenant_id == doc.tenant_id, Document.source_document_id == doc.id))).first():
        raise HTTPException(409, "Shared documents cannot be reassigned to another company.")
    if doc.status == 'voucher_created':
        raise HTTPException(409, 'This document already has a voucher. Its company cannot be changed.')
    new_client_id = payload.get("client_id")
    client = None
    if new_client_id:
        client = (await db.execute(select(Client).where(
            Client.id == new_client_id,
            Client.tenant_id == doc.tenant_id,
        ))).scalar_one_or_none()
        if not client:
            raise HTTPException(404, "Client not found")
        if client.parent_client_id:
            raise HTTPException(409, "Assign documents to the shared company.")
    previous_client_id = doc.client_id
    if new_client_id and doc.content_hash:
        duplicate=(await db.execute(select(Document.id).where(Document.id!=doc.id,
            Document.tenant_id==doc.tenant_id,Document.client_id==new_client_id,
            Document.content_hash==doc.content_hash,Document.status!='archived'))).first()
        if duplicate: raise HTTPException(409,'This file is already assigned to the selected company')
    doc.client_id = new_client_id
    if doc.extracted_data:
        data = classify_invoice_direction(doc.extracted_data, client.trn if client else None,
            (client.tally_company or client.name) if client else '')
        doc.extracted_data = recheck(_with_corrections(data, doc.corrections))
        doc.document_type = data.get('document_type')
        if previous_client_id != new_client_id and (data.get('verified_declared_side') or data.get('invoice_direction_review')):
            doc.declared_side = None
        if data.get('invoice_direction_review'):
            doc.status = 'needs_review'
    doc.updated_at = datetime.utcnow()
    await audit_log(db, "document", doc.id, "document_client_assigned", client_id=new_client_id,
                    actor=user.email, tenant_id=doc.tenant_id,
                    details={"previous_client_id": previous_client_id, "current_client_id": new_client_id})
    if new_client_id and doc.extracted_data and getattr(user,'id',None):
        from app.services.accounting_jobs import enqueue_company_preparation
        await enqueue_company_preparation(db,new_client_id,doc.tenant_id,user.id,str(uuid.uuid4()))
    await db.commit()
    return {"id": doc.id, "client_id": doc.client_id, "message": "Client assigned"}


def _receipt_notes_from_extracted(extracted):
    from app.services.trading_details import normalize_receipt_notes
    return normalize_receipt_notes(extracted.get("receipt_notes") or extracted.get("delivery_notes"))


def _delivery_notes_from_extracted(extracted):
    """Delivery notes for a voucher: the extracted list, or the single delivery note number."""
    notes = extracted.get("delivery_notes")
    if isinstance(notes, list) and notes:
        from app.services.trading_details import normalize_delivery_notes
        return normalize_delivery_notes(notes) or None
    if extracted.get("delivery_note_number"):
        return [{"delivery_note_no": extracted["delivery_note_number"]}]
    return None


class VendorDefaultIn(BaseModel):
    vendor_name: str
    vendor_trn: str | None = None
    expense_ledger: str
    cost_centre: str | None = None


class CreateBankChargesLedgerIn(BaseModel):
    confirmed: bool


@router.post("/{doc_id}/create-bank-charges-ledger")
async def create_bank_charges_ledger_for_supplier(
    doc_id: str,
    body: CreateBankChargesLedgerIn,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """After explicit confirmation, ensure Bank Charges exists in Tally and save it for this supplier."""
    if user.role not in ("ca_admin", "super_admin"):
        raise HTTPException(403, "Only a CA admin can create company ledgers")
    if not body.confirmed:
        raise HTTPException(422, "Confirm creation of the Bank Charges ledger")

    tid = tenant_filter(user)
    query = select(Document).where(Document.id == doc_id)
    if tid:
        query = query.where(Document.tenant_id == tid)
    doc = (await db.execute(query)).scalar_one_or_none()
    if not doc:
        raise HTTPException(404, "Document not found")
    if doc.declared_side != "supplier_invoice" or doc.status == "voucher_created":
        raise HTTPException(409, "An active supplier invoice is required")
    data = doc.extracted_data or {}
    supplier_name = str(data.get("vendor_name") or "").strip()
    supplier_trn = str(data.get("vendor_trn") or "").strip() or None
    if not supplier_name:
        raise HTTPException(422, "The document needs a supplier name before saving its expense ledger")

    client = (await db.execute(select(Client).where(
        Client.id == doc.client_id, Client.tenant_id == doc.tenant_id
    ))).scalar_one_or_none()
    if not client or not client.tally_company:
        raise HTTPException(409, "Configure the saved Tally company first")
    saved_guid = (client.tally_setup or {}).get("company_guid")
    if not saved_guid:
        raise HTTPException(409, "Refresh and verify the connected Tally company before creating a ledger")

    from app.services.linked_tally import TallyGateway, txt, inventory_key, xml_root, company_post_lock
    from app.core.tally_routing import route_tally_xml
    from app.api.v1.tally import _create_ledger_xml
    from app.services.audit_service import log as audit_log

    name, group = "Bank Charges", "Indirect Expenses"
    gateway = TallyGateway(client, client.tally_company, date.today(), date.today())
    async with company_post_lock(client, client.tally_company):
        company = await gateway.object("Company", client.tally_company, ["Name", "GUID"])
        if txt(company, "GUID") != saved_guid:
            raise HTTPException(409, "The connected Tally company changed; no ledger was created")

        async def find_ledger():
            found = []
            for node in await gateway.collection("SupplierExpenseLedger", "Ledger", ["Name", "Parent"]):
                node_name = txt(node, "NAME") or node.get("NAME", "")
                if inventory_key(node_name) == inventory_key(name):
                    found.append(node)
            if len(found) > 1:
                raise HTTPException(409, "Tally returned duplicate Bank Charges ledgers; resolve them before continuing")
            return found[0] if found else None

        node = await find_ledger()
        if node is not None and inventory_key(txt(node, "PARENT")) != inventory_key(group):
            raise HTTPException(409, "Bank Charges already exists under a different Tally group; review it before continuing")
        if node is not None:
            already_exists = True
        else:
            already_exists = False
            if not body.confirmed:
                return {"verified": False, "exists": False, "requires_confirmation": True,
                        "ledger": name, "group": group}
        if node is None:
            await audit_log(db, "document", doc.id, "supplier_expense_ledger_creation_approved",
                            client_id=client.id, tenant_id=doc.tenant_id,
                            actor=user.email, details={"ledger": name, "group": group,
                                                       "company_guid": saved_guid})
            await db.commit()
            try:
                response = await route_tally_xml(client, _create_ledger_xml(client.tally_company, name, group))
                xml_root(response)
            except Exception as exc:
                raise HTTPException(409, "Tally did not confirm ledger creation; refresh and check before retrying") from exc
            node = await find_ledger()
            if node is None or inventory_key(txt(node, "PARENT")) != inventory_key(group):
                raise HTTPException(409, "Tally did not verify Bank Charges under Indirect Expenses")
            await audit_log(db, "document", doc.id, "supplier_expense_ledger_creation_verified",
                            client_id=client.id, tenant_id=doc.tenant_id,
                            actor=user.email, details={"ledger": name, "group": group,
                                                       "company_guid": saved_guid})

    key = vendor_key(supplier_name, supplier_trn)
    default = (await db.execute(select(VendorDefault).where(
        VendorDefault.tenant_id == doc.tenant_id,
        VendorDefault.client_id == client.id,
        VendorDefault.vendor_key == key,
    ))).scalar_one_or_none()
    if default is None:
        db.add(VendorDefault(tenant_id=doc.tenant_id, client_id=client.id, vendor_key=key,
                             vendor_name=supplier_name, expense_ledger=name))
    else:
        default.vendor_name = supplier_name
        default.expense_ledger = name
    await db.commit()
    return {"verified": True, "exists": already_exists, "ledger": name,
            "group": group, "expense_ledger": name}


@router.get("/vendor-defaults/{client_id}")
async def list_vendor_defaults(client_id: str, db: AsyncSession = Depends(get_db), user=Depends(get_current_user)):
    tid = tenant_filter(user) or "system"
    rows = (await db.execute(
        select(VendorDefault).filter(VendorDefault.tenant_id == tid, VendorDefault.client_id == client_id)
        .order_by(VendorDefault.vendor_name)
    )).scalars().all()
    return [
        {"vendor_name": r.vendor_name, "vendor_key": r.vendor_key,
         "expense_ledger": r.expense_ledger, "cost_centre": r.cost_centre}
        for r in rows
    ]


@router.put("/vendor-defaults/{client_id}")
async def save_vendor_default(client_id: str, body: VendorDefaultIn, db: AsyncSession = Depends(get_db),
                              user=Depends(get_current_user)):
    """Reviewer chooses the expense ledger once for a supplier; later invoices from that supplier use it."""
    tid = tenant_filter(user) or "system"
    if not body.expense_ledger.strip():
        raise HTTPException(400, "expense_ledger is required")
    key = vendor_key(body.vendor_name, body.vendor_trn)
    if key == "name:":
        raise HTTPException(400, "vendor_name is required")
    row = (await db.execute(
        select(VendorDefault).filter(VendorDefault.tenant_id == tid, VendorDefault.client_id == client_id,
                                     VendorDefault.vendor_key == key)
    )).scalar_one_or_none()
    if row is None:
        row = VendorDefault(tenant_id=tid, client_id=client_id, vendor_key=key, vendor_name=body.vendor_name.strip(),
                            expense_ledger=body.expense_ledger.strip(),
                            cost_centre=(body.cost_centre or None))
        db.add(row)
    else:
        row.vendor_name = body.vendor_name.strip()
        row.expense_ledger = body.expense_ledger.strip()
        row.cost_centre = body.cost_centre or None
    await db.commit()
    return {"vendor_key": key, "expense_ledger": row.expense_ledger, "cost_centre": row.cost_centre}


def _doc_to_dict(doc: Document, *, compact=False) -> dict:
    """Document response, including the side the user declared (used by the Type column)."""
    out = _doc_to_dict_base(doc)
    data = out.get("extracted_data") or {}
    if data.get("intelligence"):
        data = dict(data)
        report = data.pop("intelligence")
        if not compact:
            data["intelligence"] = {
                **report, "profile":{k:v for k,v in report["profile"].items() if k not in ("vision_tokens","layout")},
                "memory":{k:v for k,v in report["memory"].items() if k!="baseline_tokens"}}
        out["extracted_data"] = data
    out["declared_side"] = doc.declared_side
    return out
