import asyncio
import logging
from datetime import datetime, timedelta
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert

from app.services.email_delivery import email_ready, send_email
from app.core.database import AsyncSessionLocal
from app.models.subscription import Challenge, Notice, Subscription, Usage
from app.models.user import User

logger = logging.getLogger(__name__)


def milestones(sub, used, now):
    remaining = sub.end - now
    if remaining <= timedelta():
        return ["expired"]
    kinds = [f"{mark}%" for mark in (50, 80, 100) if used*100 >= mark*sub.documents]
    if remaining <= timedelta(days=1):
        kinds.append("final day")
    elif remaining <= timedelta(days=2):
        kinds.append("two days left")
    return kinds


async def schedule(db, now):
    await db.execute(delete(Challenge).where(Challenge.issued < now-timedelta(minutes=10)))
    q = (select(Subscription, User.email, func.count(Usage.document_id))
         .join(User, Subscription.owner_id == User.id)
         .outerjoin(Usage, (Subscription.tenant_id == Usage.tenant_id) &
                    (Subscription.start == Usage.period) & (Usage.state == "used"))
         .where(Subscription.plan == "trial", Subscription.suspended.is_(None),
                Subscription.end > now-timedelta(days=2))
         .group_by(Subscription.tenant_id, User.email))
    for sub, email, count in (await db.execute(q)).all():
        for kind in milestones(sub, count, now):
            await db.execute(insert(Notice).values(tenant_id=sub.tenant_id, period=sub.start,
                recipient=email, kind=kind).on_conflict_do_nothing())
    await db.commit()


async def deliver():
    async with AsyncSessionLocal() as db:
        now = datetime.utcnow()
        row = (await db.execute(select(Notice, Subscription).join(Subscription).where(
            Notice.sent.is_(None), Notice.attempts < 6, Notice.next_attempt <= now)
            .order_by(Notice.next_attempt).limit(1).with_for_update(of=Notice, skip_locked=True))).first()
        if not row:
            return False
        notice, sub = row
        if notice.kind == "upgrade":
            body = f"Firm {sub.tenant_id} requested an upgrade. Review it in the administration dashboard."
        elif sub.start != notice.period or sub.suspended or sub.plan != "trial" or (
                (notice.kind == "expired") != (now >= sub.end)):
            await db.delete(notice)
            await db.commit()
            return True
        elif notice.kind.endswith("%"):
            body = f"Your firm has processed at least {notice.kind} of its trial document allowance."
        else:
            body = f"Your trial ends on {sub.end:%d %b %Y at %H:%M} UTC. After expiry your workspace is read-only."
        try:
            await send_email(notice.recipient, f"Jaxfor Finance trial - {notice.kind}", body,
                idempotency_key=f"trial/{sub.tenant_id}/{notice.period.isoformat()}/{notice.kind}")
            notice.sent = now
        except Exception:
            logger.exception("Trial notice failed for tenant %s", sub.tenant_id)
            notice.attempts += 1
            notice.next_attempt = now+timedelta(minutes=2**notice.attempts)
        await db.commit()
        return True


async def run_notices():
    while True:
        try:
            if email_ready():
                async with AsyncSessionLocal() as db:
                    await schedule(db, datetime.utcnow())
                for _ in range(100):
                    if not await deliver():
                        break
        except Exception:
            logger.exception("Trial notification worker failed")
        await asyncio.sleep(300)
