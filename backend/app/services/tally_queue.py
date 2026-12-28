"""
Tally posting queue.

A voucher that cannot reach Tally (PC offline, connector not running, Tally
closed) is marked `queued_for_tally` instead of failing. When that PC connects
or Tally opens again, its queued vouchers are posted automatically, oldest
first. Nobody has to come back and press "post" again.

Vouchers Tally itself rejects (bad ledger, invalid data) stay `approved` and
are not retried automatically, so the user can fix them.
"""
import asyncio
import logging
from datetime import datetime, timedelta

from sqlalchemy import select

from app.services.email_delivery import email_ready, send_email
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.tally_tunnel import tunnel_manager
from app.models.client import Client
from app.models.tenant import Tenant
from app.models.voucher import Voucher
from app.models.accounting_work import AccountingJob
from app.services.audit_service import log as audit_log

STALE_AFTER_MINUTES = 60
ALERT_CHECK_SECONDS = 600

logger = logging.getLogger(__name__)

QUEUED = "queued_for_tally"
_running: set[str] = set()


def schedule_queue_retry(connector_id: str) -> None:
    """Fire-and-forget: post this connector's queued vouchers in the background."""
    if connector_id in _running:
        return
    asyncio.create_task(retry_queued_for_connector(connector_id))


async def retry_queued_for_connector(connector_id: str) -> None:
    from app.api.v1.vouchers import dispatch_voucher
    from app.models.user import User
    from fastapi import HTTPException

    if connector_id in _running:
        return
    _running.add(connector_id)
    try:
        async with AsyncSessionLocal() as db:
            rows = (
                await db.execute(
                    select(Voucher, Client)
                    .join(Client, (Client.id == Voucher.client_id) & (Client.tenant_id == Voucher.tenant_id))
                    .where(Voucher.status == QUEUED, Client.connector_id == connector_id,
                           ~select(AccountingJob.id).where(AccountingJob.target_id==Voucher.id,
                               AccountingJob.action=='post').exists())
                    .order_by(Voucher.created_at)
                )
            ).all()
        for voucher, client in rows:
            if not tunnel_manager.is_connected(connector_id) or not tunnel_manager.tally_alive(connector_id):
                break
            if not client.tally_company or tunnel_manager.company_open(connector_id, client.tally_company) is False:
                continue
            # Reuse the direct API's admission, atomic claim and readback. Never
            # infer permission from a connector session or a saved email address.
            actor = (voucher.posting_authority or {}).get("actor")
            async with AsyncSessionLocal() as db:
                try:
                    user = await db.get(User, actor) if actor else None
                    if not user or not user.is_active:
                        raise HTTPException(403, "Queued posting requires a current approver.")
                    await dispatch_voucher(
                        voucher.id, client.tally_company, client.tally_host or "localhost",
                        client.tally_port or 9000, False, db, user,
                        queued_attempt=(connector_id, voucher.updated_at))
                except HTTPException as exc:
                    await db.rollback()
                    await audit_log(db, "voucher", voucher.id, "tally_queue_blocked",
                        client_id=voucher.client_id, tenant_id=voucher.tenant_id,
                        details={"actor_id": actor, "code": exc.status_code})
                    await db.commit()
                except Exception:
                    await db.rollback()
                    logger.exception("Queued voucher requires recovery id=%s", voucher.id)
    except Exception:
        logger.exception("[TallyQueue] Retry failed for connector=%s", connector_id)
    finally:
        _running.discard(connector_id)


# ── Stale-queue alerts ────────────────────────────────────────────────────────

async def alert_stale_queue() -> int:
    """
    Email the firm about vouchers that have been queued for more than an hour.
    Each voucher alerts once. Returns the number of emails sent.
    Keep alerts opt-in through ALERT_EMAIL_FROM even when signup mail is enabled.
    The in-app banner always shows the queue.
    """
    if not settings.ALERT_EMAIL_FROM or not email_ready():
        return 0

    threshold = datetime.utcnow() - timedelta(minutes=STALE_AFTER_MINUTES)
    sent = 0
    async with AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                select(Voucher, Client, Tenant)
                .join(Client, (Client.id == Voucher.client_id) & (Client.tenant_id == Voucher.tenant_id))
                .join(Tenant, Tenant.id == Voucher.tenant_id)
                .where(
                    Voucher.status == QUEUED,
                    Voucher.queued_at <= threshold,
                    Voucher.queue_alert_sent_at.is_(None),
                )
            )
        ).all()

        by_tenant: dict[str, dict] = {}
        for voucher, client, tenant in rows:
            entry = by_tenant.setdefault(tenant.id, {"tenant": tenant, "items": []})
            entry["items"].append((voucher, client))

        now = datetime.utcnow()
        for entry in by_tenant.values():
            tenant = entry["tenant"]
            if not tenant.contact_email:
                continue
            lines = []
            for voucher, client in entry["items"]:
                mins = int((now - voucher.queued_at).total_seconds() // 60)
                lines.append(f"- {client.name}: {voucher.voucher_number or voucher.voucher_type} "
                             f"(queued {mins // 60} h {mins % 60} min)")
            body = (
                "Some vouchers have been waiting over an hour to post to Tally.\n\n"
                + "\n".join(lines)
                + "\n\nPlease check that the Tally PC is switched on, ClearbookConnector is running, "
                "and Tally is open with the right company. The vouchers will post automatically "
                "once the PC is back."
            )
            try:
                await send_email(tenant.contact_email, "Clearbook: vouchers waiting for Tally", body)
            except Exception:
                logger.exception("[TallyQueue] Alert email failed for tenant=%s", tenant.id)
                continue
            for voucher, _client in entry["items"]:
                voucher.queue_alert_sent_at = now
                await audit_log(db, "voucher", voucher.id, "queue_alert_sent", client_id=voucher.client_id,
                                details={"to": tenant.contact_email})
            sent += 1
        await db.commit()
    return sent


async def run_alert_loop() -> None:
    """Background task started with the app."""
    while True:
        try:
            await alert_stale_queue()
        except Exception:
            logger.exception("[TallyQueue] Alert check failed")
        await asyncio.sleep(ALERT_CHECK_SECONDS)
