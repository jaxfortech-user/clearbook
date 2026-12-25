"""Preview or queue existing documents in one administrator's firm.

No uploads, master approval or posting. Optional extraction retries read the
existing stored files and can incur normal OCR/AI charges.
"""
import argparse
import asyncio
import hashlib
import json
from collections import Counter

from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.models.accounting_work import AccountingJob, AccountingReview
from app.models.audit_log import AuditLog
from app.models.client import Client
from app.models.document import Document
from app.models.user import User
from app.models.voucher import Voucher
from app.services.accounting_jobs import enqueue
from app.services.audit_service import log
from app.services.master_workflow import schedule_discovery
from app.services.subscriptions import require_active, subscription

ACTIVE = ("queued", "running", "retry")
PREPARABLE = ("extracted", "reviewed", "needs_review", "voucher_created")


def document_action(doc, vouchers, review, retry_extraction=False):
    """Return an action or a visible skip reason without altering records."""
    if any(v.status not in ("draft", "rejected") or v.approved_at or v.approved_by
           or v.tally_linked_posting or v.tally_post_started_at or v.tally_post_attempt_id
           or v.tally_voucher_id or v.tally_sync_at or v.tally_verified_at or v.tally_verification
           for v in vouchers):
        return None, "protected_voucher"
    if review and (review.reviewed_at or review.reviewed_by or review.reviewed_fingerprint):
        return None, "reviewed_accounting"
    if (doc.extracted_data or {}).get("document_type") == "bank_statement" or doc.document_type == "bank_statement":
        return None, "bank_reconciliation_workflow"
    if doc.status == "processing":
        return None, "extraction_in_progress"
    if doc.status in PREPARABLE and str((doc.extracted_data or {}).get("source_text") or "").strip():
        return "prepare", None
    if doc.status in (*PREPARABLE, "uploaded", "failed"):
        # Never re-extract a source with an existing voucher. Manual source
        # corrections also require explicit source review rather than overwrite.
        if retry_extraction and not vouchers and not doc.corrections and doc.s3_key:
            return "extract", None
        return None, "source_recovery_required"
    return None, "unsupported_source_state"


def batch_prefix(tenant_id, batch):
    if not batch or len(batch) > 200:
        raise ValueError("Use a nonempty release or batch identifier of at most 200 characters")
    return "company-reprocess:" + hashlib.sha256((tenant_id + ":" + batch).encode()).hexdigest()[:24] + ":"


async def run(args):
    async with AsyncSessionLocal() as db:
        actor = (await db.execute(select(User).where(User.email == args.actor,
            User.is_active.is_(True), User.role == "ca_admin"))).scalar_one_or_none()
        if not actor or not actor.tenant_id:
            raise ValueError("Use an active company administrator with a firm tenant")
        actor_id, tenant_id = actor.id, actor.tenant_id
        prefix = batch_prefix(tenant_id, args.batch)
        query = select(Client.id).where(Client.tenant_id == tenant_id, Client.is_active.is_(True))
        if args.client_id is not None:
            query = query.where(Client.id == args.client_id)
        clients = (await db.execute(query.order_by(Client.name, Client.id))).scalars().all()
        if args.client_id is not None and not clients:
            raise ValueError("No active client with that ID in the administrator's firm")

    results = []
    for client_id in clients:
        async with AsyncSessionLocal() as db, db.begin():
            query = select(Client).where(Client.id == client_id, Client.tenant_id == tenant_id,
                                         Client.is_active.is_(True))
            if args.apply:
                query = query.with_for_update()
            client = (await db.execute(query)).scalar_one_or_none()
            if not client:
                continue
            scope = dict(tenant_id=tenant_id, client_id=client.id)
            if args.apply:
                current_actor = (await db.execute(select(User).where(User.id == actor_id,
                    User.tenant_id == tenant_id, User.is_active.is_(True), User.role == "ca_admin"))).scalar_one_or_none()
                if not current_actor:
                    raise ValueError("The administrator is no longer authorised")
                require_active(await subscription(db, tenant_id, True))
            jobs = (await db.execute(select(AccountingJob).filter_by(**scope).where(
                AccountingJob.request_key.startswith(prefix)))).scalars().all()
            reviews = (await db.execute(select(AccountingReview).filter_by(**scope))).scalars().all()
            summary = dict(company=client.name, client_id=client.id, batch=args.batch,
                           mode="status" if args.status else "apply" if args.apply else "preview")
            if args.status:
                summary.update(jobs=dict(Counter(j.state for j in jobs)),
                               review_states=dict(Counter(r.state for r in reviews)))
                results.append(summary)
                print(json.dumps(summary))
                continue
            active = (await db.execute(select(AccountingJob).filter_by(**scope).where(
                AccountingJob.state.in_(ACTIVE)))).scalars().all()
            if any(j.action in ("post", "master_setup") for j in active):
                summary.update(skipped_company="approved_work_in_progress")
                results.append(summary)
                print(json.dumps(summary))
                continue
            query = select(Document).filter_by(**scope).where(Document.status != "archived").order_by(Document.id)
            if args.apply:
                query = query.with_for_update()
            docs = (await db.execute(query)).scalars().all()
            vouchers = (await db.execute(select(Voucher).filter_by(**scope))).scalars().all()
            history = (await db.execute(select(AuditLog).where(AuditLog.entity_type == "voucher",
                AuditLog.client_id == client.id,
                (AuditLog.tenant_id == tenant_id) | AuditLog.tenant_id.is_(None)))).scalars().all()
            voucher_history = {}
            for event in history:
                voucher_history.setdefault(event.entity_id, []).append(event.action)
            by_doc, reviewed = {}, {r.document_id: r for r in reviews}
            for v in vouchers:
                by_doc.setdefault(v.document_id, []).append(v)
            done = {j.target_id for j in jobs}
            busy = {j.target_id for j in active if j.action in ("prepare", "extract")}
            counts, skipped = Counter(), Counter()
            recovery = []
            for doc in docs:
                if doc.id in done:
                    skipped["already_in_batch"] += 1
                    continue
                if doc.id in busy:
                    skipped["source_job_in_progress"] += 1
                    continue
                if any(v.status == "draft" and voucher_history.get(v.id) != ["created_from_document"]
                       for v in by_doc.get(doc.id, [])):
                    skipped["manual_or_edited_draft"] += 1
                    continue
                action, reason = document_action(doc, by_doc.get(doc.id, []), reviewed.get(doc.id), args.retry_extraction)
                if not action:
                    skipped[reason] += 1
                    if reason == "source_recovery_required":
                        recovery.append(dict(id=doc.id, file=doc.file_name))
                    continue
                counts[action] += 1
                if args.apply:
                    await enqueue(db, **scope, actor_id=actor_id, action=action, target_id=doc.id,
                                  request_key=prefix + doc.id)
            if args.apply and counts:
                await schedule_discovery(db, client.id, tenant_id, actor_id)
                await log(db, "client", client.id, "existing_documents_reprocess_queued", **scope,
                    actor=args.actor, details=dict(batch=args.batch, queued=dict(counts), skipped=dict(skipped)))
            summary.update(documents=len(docs), queued=dict(counts) if args.apply else {},
                           would_queue=dict(counts) if not args.apply else {}, skipped=dict(skipped),
                           source_recovery=recovery)
            results.append(summary)
            print(json.dumps(summary))
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--actor", required=True, help="Active ca_admin email, scoped to that firm only")
    parser.add_argument("--client-id", help="Restrict preview, apply or status to one active client")
    parser.add_argument("--batch", required=True, help="Release SHA. Repeating the same batch is idempotent")
    parser.add_argument("--retry-extraction", action="store_true", help="Retry missing source text from stored files when there is no voucher or manual correction")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--status", action="store_true")
    asyncio.run(run(parser.parse_args()))
