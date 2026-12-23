"""Amounts are integer USD cents. All mutations hold the subscription row lock."""
from datetime import datetime
from typing import NamedTuple

from fastapi import HTTPException
from sqlalchemy import func, select

from app.models.client import Client
from app.models.subscription import Bill, Usage
from app.models.tenant import Tenant


class Plan(NamedTuple):
    clients: int
    documents: int
    annual: int | None
    extra: int


# Zero capacity means unlimited on Enterprise only.
PLANS = {
    "starter": Plan(5, 5000, 200000, 15),
    "pro": Plan(12, 15000, 450000, 9),
    "enterprise": Plan(0, 0, None, 0),
}


def anniversary(start):
    try:
        return start.replace(year=start.year + 1)
    except ValueError:  # Leap day
        return start.replace(year=start.year + 1, day=28)


def rate(sub):
    return PLANS[sub.plan].extra if sub.annual_cents is not None else 0


async def active_clients(db, tid):
    return (await db.execute(select(func.count()).select_from(Client).where(
        Client.tenant_id == tid, Client.is_active.is_(True), Client.parent_client_id.is_(None)))).scalar_one()


async def activate(db, sub, plan, quote, now):
    spec = PLANS[plan]
    if spec.clients and await active_clients(db, sub.tenant_id) > spec.clients:
        raise HTTPException(409, "Too many active clients for this plan.")
    if (quote is not None) != (plan == "enterprise"):
        raise HTTPException(422, "Provide a custom annual USD price only for Enterprise.")
    tenant = (await db.execute(select(Tenant).where(Tenant.id == sub.tenant_id))).scalar_one()
    tenant.plan = sub.plan = plan
    sub.start, sub.end = now, anniversary(now)
    sub.documents, sub.clients, sub.pages = spec.documents, spec.clients, 0
    sub.annual_cents = spec.annual if spec.annual is not None else quote * 100
    sub.upgrade_requested = sub.monthly_fils = None
    db.add(Bill(tenant_id=sub.tenant_id, period=now, month=now.strftime("%Y-%m"),
                kind="annual", plan=plan, unit_cents=sub.annual_cents, quantity=1))


async def record_completion(db, sub, row, now):
    # Called once on reserved -> used, before changing the state. Pending
    # reservations must never push a successful file into paid overage.
    if not rate(sub):
        return
    used = (await db.execute(select(func.count()).select_from(Usage).where(
        Usage.tenant_id == sub.tenant_id, Usage.period == row.period, Usage.state == "used"))).scalar_one()
    if used < sub.documents:
        return
    month = now.strftime("%Y-%m")
    line = (await db.execute(select(Bill).where(
        Bill.tenant_id == sub.tenant_id, Bill.period == row.period,
        Bill.month == month, Bill.kind == "overage").execution_options(populate_existing=True))).scalar_one_or_none()
    if line:
        line.quantity += 1
    else:
        db.add(Bill(tenant_id=sub.tenant_id, period=row.period, month=month,
                    kind="overage", plan=sub.plan, unit_cents=rate(sub), quantity=1))


async def statements(db, tid):
    current = datetime.utcnow().strftime("%Y-%m")
    rows = (await db.execute(select(Bill).where(Bill.tenant_id == tid)
        .order_by(Bill.month.desc(), Bill.period.desc(), Bill.kind))).scalars()
    return [dict(period=r.period.isoformat()+"Z", month=r.month, plan=r.plan, kind=r.kind,
                 quantity=r.quantity, unit_cents=r.unit_cents, total_cents=r.quantity*r.unit_cents,
                 status="accruing" if r.kind == "overage" and r.month == current else "issued")
            for r in rows]
