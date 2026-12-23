"""Meter processing in the same transaction as the document/job or statement.
All capacity changes serialize on one subscription row per firm in PostgreSQL.
"""
from datetime import datetime
import asyncio
from fastapi import HTTPException
from sqlalchemy import func, select
from app.core.config import settings
from app.models.subscription import Subscription, Usage
from app.models.client import Client
from app.models.user import User
from app.services.billing import active_clients, record_completion, rate


async def subscription(db, tid, lock=False):
    if not tid:
        return None
    q = select(Subscription).where(Subscription.tenant_id == tid)
    if lock:
        q = q.with_for_update().execution_options(populate_existing=True)
    return (await db.execute(q)).scalar_one_or_none()


def require_active(sub):
    if sub and sub.suspended:
        raise HTTPException(403, "Firm suspended. Contact Jaxfor support.")
    if sub and datetime.utcnow() >= sub.end:
        raise HTTPException(402, "This workspace is read-only. Upgrade to resume processing.")


async def check_capacity(db, tid, model):
    sub = await subscription(db, tid, True)
    if not sub:
        return
    require_active(sub)
    limit, label = (sub.clients, "client") if model is Client else (sub.seats, "user")
    query = select(func.count()).select_from(model).where(model.tenant_id == tid, model.is_active.is_(True))
    if model is Client:
        query = query.where(Client.parent_client_id.is_(None))
    count = (await db.execute(query)).scalar_one()
    if limit and count >= limit:
        raise HTTPException(402, f"Your plan allows {limit} active {label}(s). Upgrade for more.")


async def totals(db, sub):
    return (await db.execute(select(func.count(), func.coalesce(func.sum(Usage.pages), 0),
        func.coalesce(func.sum(Usage.attempts), 0)).where(
        Usage.tenant_id == sub.tenant_id, Usage.period == sub.start,
        Usage.state.in_(("reserved", "used"))))).one()


async def summary(db, sub):
    count, pages, _ = await totals(db, sub)
    pending = (await db.execute(select(func.count()).select_from(Usage).where(
        Usage.tenant_id == sub.tenant_id, Usage.period == sub.start,
        Usage.state == "reserved"))).scalar_one()
    return dict(active_clients=await active_clients(db, sub.tenant_id),
                start=sub.start.isoformat()+"Z", annual_cents=sub.annual_cents, extra_cents=rate(sub),
                tenant_id=sub.tenant_id, plan=sub.plan, end=sub.end.isoformat()+"Z",
                expired=datetime.utcnow() >= sub.end, suspended=bool(sub.suspended),
                requested=bool(sub.upgrade_requested), documents=sub.documents, pages=sub.pages,
                used=count-pending, pending=pending, pages_allocated=pages,
                seats=sub.seats, clients=sub.clients)


def count_pages(data, ext):
    if ext.lower().strip(".") != "pdf":
        return 1
    import fitz
    try:
        with fitz.open(stream=data, filetype="pdf") as pdf:
            if pdf.needs_pass or not pdf.page_count:
                raise ValueError()
            return pdf.page_count
    except Exception as exc:
        raise HTTPException(422, "Upload an unlocked, readable PDF.") from exc


async def meter(db, tid, doc_id, *, data=None, ext=None, event="reserve", tokens=None):
    sub = await subscription(db, tid, True)
    if not sub:
        return
    row = (await db.execute(select(Usage).where(Usage.tenant_id == tid,
        Usage.document_id == doc_id).execution_options(populate_existing=True))).scalar_one_or_none()
    if tokens:
        sub.input_tokens += tokens[0]
        sub.output_tokens += tokens[1]
    if event in ("used", "failed"):
        if row and row.state == "reserved":
            now = datetime.utcnow()
            if event == "used":
                await record_completion(db, sub, row, now)
            row.state = event
            row.updated = now
        return
    require_active(sub)
    if sub.plan == "trial" and sub.input_tokens + sub.output_tokens >= settings.TRIAL_EXTRACTION_TOKEN_LIMIT:
        raise HTTPException(402, "Trial extraction token limit reached. Contact support.")
    if not row:
        if data is None:
            raise HTTPException(409, "Processing reservation missing. Contact support.")
        pages = await asyncio.to_thread(count_pages, data, ext)
        row = Usage(tenant_id=tid, document_id=doc_id, pages=pages, attempts=0)
    if row.attempts >= 3:
        raise HTTPException(429, "Processing attempt limit reached. Contact support.")
    if row.state != "used" and (row.state != "reserved" or row.period != sub.start):
        if sub.annual_cents is None:
            count, pages, _ = await totals(db, sub)
            if count >= sub.documents or (sub.pages and pages + row.pages > sub.pages):
                raise HTTPException(402, "Document limit reached. Check pending files or upgrade.")
        row.state = "reserved"
        row.period = sub.start
        db.add(row)
    if event == "attempt" and sub.annual_cents is None:
        attempts = (await db.execute(select(func.coalesce(func.sum(Usage.attempts), 0)).where(
            Usage.tenant_id == tid, Usage.period == sub.start))).scalar_one()
        if attempts >= 3 * sub.documents:
            raise HTTPException(429, "Firm processing attempt limit reached.")
    if event == "attempt":
        row.attempts += 1
    row.updated = datetime.utcnow()
    await db.flush()


async def guard_request(request, user, db):
    sub = await subscription(db, user.tenant_id)
    if not sub:
        return
    path = request.url.path.removeprefix("/api/v1/").rstrip("/")
    if hasattr(db, "sync_session") and not db.sync_session.info.get("firm_scope"):
        db.sync_session.info["firm_scope"] = sub.tenant_id
        # Constrain even legacy ORM lookups that select records by ID alone.
        from sqlalchemy import event
        from sqlalchemy.orm import with_loader_criteria
        from app.core.database import Base
        tid = user.tenant_id
        def scope(state):
            if state.is_select or state.is_update or state.is_delete:
                for mapper in Base.registry.mappers:
                    cls = mapper.class_
                    if hasattr(cls, "tenant_id"):
                        state.statement = state.statement.options(
                            with_loader_criteria(cls, cls.tenant_id == tid, include_aliases=True))
        event.listen(db.sync_session, "do_orm_execute", scope)
    if sub.suspended:
        require_active(sub)
    if path.startswith("connector/") and user.role != "ca_admin":
        raise HTTPException(403, "Only firm admins can manage connections.")
    if path in ("subscription", "subscription/upgrade", "auth/me"):
        return
    if datetime.utcnow() < sub.end and sub.plan == "trial" and path.startswith("chat") and request.method == "POST":
        from app.services.signup import throttle
        await throttle("trial-chat", sub.tenant_id, 50, 86400)
    if datetime.utcnow() < sub.end:
        return
    # Only local, non-mutating views may be accessed after the period ends.
    import re
    if request.method == "GET" and re.fullmatch(
        r"(dashboard|tally-queue|clients(/[^/]+)?|tenants/me|documents(/[^/]+(/file-url)?|/client/[^/]+)?|"
        r"vouchers(/[^/]+(/audit-log|/pdf)?|/client/[^/]+)?|bank-reconciliation(/[^/]+|/client/[^/]+)?|periods(/[^/]+)?)", path):
        return
    require_active(sub)
