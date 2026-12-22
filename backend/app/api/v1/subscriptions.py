from datetime import datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import select, func

from app.api.v1.auth import issue_session
from app.core.config import settings
from app.core.database import get_db
from app.core.deps import get_current_user, require_ca_admin, require_super_admin
from app.models.subscription import Subscription, Notice, Usage
from app.models.tenant import Tenant
from app.models.user import User
from app.models.client import Client
from app.models.tally_connector import TallyConnector
from app.models.audit_log import AuditLog
from app.services import signup
from app.services.audit_service import log
from app.services.subscriptions import subscription, summary, totals

router = APIRouter(tags=["Firm subscriptions"])


@router.post("/auth/trial")
async def send_code(payload: signup.Start, request: Request, db=Depends(get_db)):
    return await signup.start(db, payload, request.client.host if request.client else "unknown")


@router.post("/auth/trial/verify", status_code=201)
async def verify(payload: signup.Finish, db=Depends(get_db)):
    return await issue_session(db, await signup.finish(db, payload))


class GoogleLogin(BaseModel):
    token: SecretStr


@router.post("/auth/google")
async def google_login(payload: GoogleLogin, request: Request, db=Depends(get_db)):
    await signup.throttle("google", request.client.host if request.client else "unknown", 60, 600)
    claims = await signup.google_identity(payload.token)
    user = (await db.execute(select(User).join(Subscription, Subscription.owner_id == User.id).where(
        Subscription.google_subject == claims["sub"], Subscription.tenant_id == User.tenant_id,
        User.email == claims["email"].lower()))).scalar_one_or_none()
    if not user:
        raise HTTPException(403, "Use your password or register a new firm with Google.")
    return await issue_session(db, user)


@router.get("/subscription")
async def current(db=Depends(get_db), user=Depends(get_current_user)):
    sub = await subscription(db, user.tenant_id)
    if not sub:
        return None
    return {**await summary(db, sub), "owner": user.id == sub.owner_id}


@router.post("/subscription/upgrade")
async def upgrade(db=Depends(get_db), user=Depends(require_ca_admin)):
    sub = await subscription(db, user.tenant_id, True)
    if not sub or sub.owner_id != user.id:
        raise HTTPException(403, "Only the firm owner can request an upgrade.")
    if not sub.upgrade_requested:
        sub.upgrade_requested = datetime.utcnow()
        if settings.UPGRADE_EMAIL:
            db.add(Notice(tenant_id=sub.tenant_id, period=sub.start, recipient=settings.UPGRADE_EMAIL,
                          kind="upgrade"))
        await log(db, "tenant", sub.tenant_id, "upgrade_requested", tenant_id=sub.tenant_id, actor=user.email)
        await db.commit()
    return {"requested": True}


@router.get("/admin/subscriptions")
async def firms(offset: int = 0, db=Depends(get_db), admin=Depends(require_super_admin)):
    now = datetime.utcnow()
    expired_at_read = Subscription.end <= now
    counts = (await db.execute(select(Subscription.plan, Subscription.suspended.is_not(None),
        expired_at_read, func.count(), func.sum(Subscription.monthly_fils)).group_by(
        Subscription.plan, Subscription.suspended.is_not(None), expired_at_read))).all()
    metrics = dict(total=0, active=0, expired=0, paid=0, suspended=0, converted=0, monthly_fils=0)
    for plan, suspended, expired, count, fils in counts:
        metrics["total"] += count
        metrics["converted"] += count if plan != "trial" else 0
        state = "suspended" if suspended else "expired" if expired else "active" if plan == "trial" else "paid"
        metrics[state] += count
        if state == "paid":
            metrics["monthly_fils"] += fils or 0
    rows = (await db.execute(select(Subscription, Tenant.name, Tenant.contact_email)
        .join(Tenant, Tenant.id == Subscription.tenant_id)
        .order_by(Subscription.upgrade_requested.desc().nullslast(), Subscription.accepted_at.desc(),
                  Subscription.tenant_id).offset(max(0,offset)).limit(25))).all()
    items = []
    for sub, name, email in rows:
        items.append({**await summary(db, sub), "name": name, "email": email, "country": sub.country})
    return {"items": items, "metrics": metrics}


@router.get("/admin/subscriptions/{tid}")
async def history(tid: str, db=Depends(get_db), admin=Depends(require_super_admin)):
    records = (await db.execute(select(AuditLog).where(AuditLog.tenant_id == tid)
        .order_by(AuditLog.created_at.desc()).limit(50))).scalars()
    usage = (await db.execute(select(Usage.state, func.count(), func.sum(Usage.attempts))
        .where(Usage.tenant_id == tid).group_by(Usage.state))).all()
    connectors = (await db.execute(select(func.count()).select_from(TallyConnector).where(
        TallyConnector.tenant_id == tid, TallyConnector.status == "connected"))).scalar_one()
    sub = await subscription(db, tid)
    if not sub:
        raise HTTPException(404, "Subscription not found")
    cost = None
    if settings.EXTRACTION_INPUT_USD_PER_MILLION is not None and settings.EXTRACTION_OUTPUT_USD_PER_MILLION is not None:
        cost = round((sub.input_tokens * settings.EXTRACTION_INPUT_USD_PER_MILLION +
                      sub.output_tokens * settings.EXTRACTION_OUTPUT_USD_PER_MILLION) / 1000000, 4)
    return {"tokens": sub.input_tokens+sub.output_tokens, "estimated_usd": cost, "events": [dict(action=e.action, actor=e.actor, when=e.created_at,
                        reason=(e.details or {}).get("reason") if e.action=="subscription_changed" else None)
                       for e in records],
            "connectors": connectors, "usage": [dict(state=s, files=n, attempts=a) for s,n,a in usage]}


class Change(BaseModel):
    model_config = {"extra":"forbid", "str_strip_whitespace": True}
    action: Literal["extend", "activate", "suspend", "resume", "limits"]
    reason: str = Field(min_length=5, max_length=400)
    days: int | None = Field(None, ge=1, le=366)
    plan: Literal["starter", "professional", "enterprise"] | None = None
    monthly_fils: int | None = Field(None, ge=0, le=100000000)
    clients: int | None = Field(None, ge=1, le=100000)
    seats: int | None = Field(None, ge=1, le=100000)
    pages: int | None = Field(None, ge=1, le=10000000)
    documents: int | None = Field(None, ge=1, le=1000000)


@router.post("/admin/subscriptions/{tid}")
async def change(tid: str, payload: Change, db=Depends(get_db), admin=Depends(require_super_admin)):
    sub = await subscription(db, tid, True)
    if not sub:
        raise HTTPException(404, "Subscription not found")
    before = await summary(db, sub)
    now = datetime.utcnow()
    action = payload.action
    if action in ("activate", "extend") and not payload.days:
        raise HTTPException(422, "Enter the number of days")
    if action == "activate":
        if not payload.plan or payload.monthly_fils is None or sub.suspended:
            raise HTTPException(422, "Choose an active firm, plan and agreed monthly fee")
        if before["pending"]:
            raise HTTPException(409, "Wait for pending processing to finish before starting a new period")
        sub.plan = payload.plan
        tenant = (await db.execute(select(Tenant).where(Tenant.id == tid))).scalar_one()
        tenant.plan = payload.plan
        sub.start, sub.end = now, now+timedelta(days=payload.days)
        sub.monthly_fils = payload.monthly_fils
        sub.upgrade_requested = None
    elif action == "extend":
        sub.end = max(now, sub.end)+timedelta(days=payload.days)
    elif action in ("suspend", "resume"):
        sub.suspended = now if action == "suspend" else None
    if action in ("limits", "activate"):
        if not all((payload.documents, payload.pages, payload.clients, payload.seats)):
            raise HTTPException(422, "Supply all four limits")
        docs, pages, _ = await totals(db, sub)
        if docs > payload.documents or pages > payload.pages:
            raise HTTPException(409, "Limits cannot be lower than allocated usage")
        for model, limit in ((User,payload.seats), (Client,payload.clients)):
            count = (await db.execute(select(func.count()).select_from(model).where(
                model.tenant_id == tid, model.is_active.is_(True)))).scalar_one()
            if count > limit:
                raise HTTPException(409, "Limits cannot be lower than active users or clients")
        sub.documents, sub.pages = payload.documents, payload.pages
        sub.clients, sub.seats = payload.clients, payload.seats
    after = await summary(db, sub)
    await log(db, "tenant", tid, "subscription_changed", tenant_id=tid, actor=admin.email,
              details=dict(reason=payload.reason, operation=action, before=before, after=after))
    await db.commit()
    return after
