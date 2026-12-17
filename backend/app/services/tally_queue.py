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
import uuid
from datetime import datetime, timedelta

from sqlalchemy import select, update

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.tally_tunnel import tunnel_manager
from app.models.client import Client
from app.models.tenant import Tenant
from app.models.voucher import Voucher
from app.models.document import Document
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
    from app.api.v1.vouchers import _post_to_tally_sync, _verify_tally_voucher

    if connector_id in _running:
        return
    _running.add(connector_id)
    try:
        async with AsyncSessionLocal() as db:
            rows = (
                await db.execute(
                    select(Voucher, Client)
                    .join(Client, Client.id == Voucher.client_id)
                    .where(Voucher.status == QUEUED, Client.connector_id == connector_id,
                           ~select(AccountingJob.id).where(AccountingJob.target_id==Voucher.id,
                               AccountingJob.action=='post').exists())
                    .order_by(Voucher.created_at)
                )
            ).all()
            document_ids = [voucher.document_id for voucher, _ in rows if voucher.document_id]
            documents = {}
            if document_ids:
                docs = (await db.execute(select(Document).where(Document.id.in_(document_ids)))).scalars().all()
                documents = {doc.id: doc.extracted_data for doc in docs}

        if rows:
            logger.info("[TallyQueue] Retrying %d queued voucher(s) for connector=%s", len(rows), connector_id)

        for voucher, client in rows:
            if not tunnel_manager.is_connected(connector_id) or not tunnel_manager.tally_alive(connector_id):
                break  # went offline again; the next connect/heartbeat retries
            company = client.tally_company
            if not company or tunnel_manager.company_open(connector_id, company) is False:
                continue

            attempt_id = str(uuid.uuid4())
            async with AsyncSessionLocal() as db:
                claim = await db.execute(
                    update(Voucher)
                    .where(Voucher.id == voucher.id, Voucher.status == QUEUED,
                           Voucher.updated_at==voucher.updated_at)
                    .values(status="posting_to_tally", tally_post_started_at=datetime.utcnow(),
                            tally_post_attempt_id=attempt_id, updated_at=datetime.utcnow())
                    .execution_options(synchronize_session=False)
                )
                if claim.rowcount != 1:
                    await db.rollback()
                    continue
                await audit_log(db, "voucher", voucher.id, "tally_post_claimed", client_id=voucher.client_id,
                                tenant_id=voucher.tenant_id, details={"via": "queue", "attempt_id": attempt_id})
                await db.commit()

            result = await _post_to_tally_sync(
                voucher, company, client.tally_host or "localhost", client.tally_port or 9000,
                bool(client.tally_edu_mode), client_obj=client,
                party_data=documents.get(voucher.document_id),
                attempt_id=attempt_id,
            )

            async with AsyncSessionLocal() as db:
                fresh = (await db.execute(select(Voucher).where(
                    Voucher.id == voucher.id, Voucher.tally_post_attempt_id == attempt_id,
                ).with_for_update())).scalar_one_or_none()
                if not fresh:
                    continue
                if result.get("offline"):
                    fresh.status = QUEUED
                    fresh.tally_post_started_at = None
                    fresh.updated_at = datetime.utcnow()
                    await audit_log(db, "voucher", fresh.id, "tally_queue_deferred", client_id=fresh.client_id,
                                    tenant_id=fresh.tenant_id,
                                    details={"via": "queue", "attempt_id": attempt_id,
                                             "error": str(result.get("error", ""))[:500]})
                    await db.commit()
                    break
                if result.get("success"):
                    now = datetime.utcnow()
                    fresh.tally_voucher_id = result.get("tally_voucher_id", "")
                    fresh.tally_company = company
                    fresh.tally_sync_at = now
                    fresh.status = "synced_to_tally"
                    fresh.updated_at = now
                    await audit_log(db, "voucher", fresh.id, "posted_to_tally", client_id=fresh.client_id,
                                    details={"tally_company": company, "via": "queue",
                                             "tally_voucher_id": fresh.tally_voucher_id})
                    verification = result.get("verification") if fresh.logistics_mode == "linked_notes" else await _verify_tally_voucher(
                        client, company, str(fresh.id), fresh.voucher_date,
                        entries=fresh.approved_entries or fresh.ledger_entries or [],
                        narration=fresh.narration or "", voucher_number=fresh.voucher_number,
                        bill_ref=fresh.bill_ref, reference_invoice=fresh.reference_invoice,
                        stock_items=fresh.stock_items,
                        delivery_notes=None if (fresh.voucher_type or "").lower() == "purchase" else fresh.delivery_notes,
                        receipt_notes=(getattr(fresh, "receipt_notes", None) or fresh.delivery_notes) if (fresh.voucher_type or "").lower() == "purchase" else [],
                        invoice_subtype=fresh.invoice_subtype,
                        tally_master_id=fresh.tally_voucher_id, voucher_type=fresh.voucher_type,
                    )
                    verified = bool(verification.get("verified"))
                    fresh.tally_verified_at = now if verified else None
                    fresh.tally_verification = verification
                    fresh.status = "synced_to_tally" if verified else "verification_failed"
                    fresh.tally_post_started_at = None
                    await audit_log(db, "voucher", fresh.id,
                                    "tally_verified" if verified else "tally_verify_failed",
                                    client_id=fresh.client_id, details={"via": "queue", "verification": verification})
                elif result.get("ambiguous"):
                    fresh.status = "verification_failed"
                    fresh.tally_verified_at = None
                    fresh.tally_post_started_at = None
                    fresh.tally_verification = {"verified": False,
                                                "reason": "Queued Tally write response was ambiguous; manual recovery required.",
                                                "attempt_id": attempt_id,
                                                "error": str(result.get("error", ""))[:500]}
                    fresh.updated_at = datetime.utcnow()
                    await audit_log(db, "voucher", fresh.id, "tally_post_ambiguous", client_id=fresh.client_id,
                                    tenant_id=fresh.tenant_id, details={"via": "queue", **fresh.tally_verification})
                else:
                    # Tally rejected it: keep it approved for a person to fix.
                    fresh.status = "approved"
                    fresh.tally_post_started_at = None
                    fresh.updated_at = datetime.utcnow()
                    await audit_log(db, "voucher", fresh.id, "tally_post_failed", client_id=fresh.client_id,
                                    tenant_id=fresh.tenant_id,
                                    details={"via": "queue", "attempt_id": attempt_id,
                                             "error": str(result.get("error", ""))[:500]})
                await db.commit()
    except Exception:
        logger.exception("[TallyQueue] Retry failed for connector=%s", connector_id)
    finally:
        _running.discard(connector_id)


# ── Stale-queue alerts ────────────────────────────────────────────────────────

async def _send_alert_email(to_address: str, subject: str, body: str) -> None:
    """Send via SES. Runs in a thread so the event loop is not blocked."""
    import boto3

    def _send():
        ses = boto3.client("ses", region_name=settings.AWS_REGION)
        ses.send_email(
            Source=settings.ALERT_EMAIL_FROM,
            Destination={"ToAddresses": [to_address]},
            Message={"Subject": {"Data": subject}, "Body": {"Text": {"Data": body}}},
        )

    await asyncio.to_thread(_send)


async def alert_stale_queue() -> int:
    """
    Email the firm about vouchers that have been queued for more than an hour.
    Each voucher alerts once. Returns the number of emails sent.
    Email is only sent when ALERT_EMAIL_FROM is configured; the in-app banner
    always shows the queue regardless.
    """
    if not settings.ALERT_EMAIL_FROM:
        return 0

    threshold = datetime.utcnow() - timedelta(minutes=STALE_AFTER_MINUTES)
    sent = 0
    async with AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                select(Voucher, Client, Tenant)
                .join(Client, Client.id == Voucher.client_id)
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
                await _send_alert_email(tenant.contact_email, "Clearbook: vouchers waiting for Tally", body)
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
