"""
Tally queue status for the app's banner.

GET /api/v1/tally-queue
  Vouchers waiting for a Tally PC, grouped by client, with how long the
  oldest has waited and whether that client's PC is reachable.
"""
from datetime import datetime

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.deps import get_current_user, tenant_filter
from app.core.tally_tunnel import tunnel_manager
from app.models.client import Client
from app.models.tally_connector import TallyConnector
from app.models.user import User
from app.models.voucher import Voucher

router = APIRouter()
QUEUED = "queued_for_tally"
STALE_MINUTES = 60


def _pc_state(connector_id: str | None) -> str:
    if not connector_id:
        return "no_pc"
    if tunnel_manager.is_connected(connector_id):
        return "online" if tunnel_manager.tally_alive(connector_id) else "tally_closed"
    return "offline"


@router.get("")
async def tally_queue_status(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    tid = tenant_filter(current_user)
    q = (
        select(Voucher, Client)
        .join(Client, Client.id == Voucher.client_id)
        .where(Voucher.status == QUEUED)
    )
    if tid:
        q = q.where(Voucher.tenant_id == tid)
    rows = (await db.execute(q)).all()

    connector_ids = {c.connector_id for _, c in rows if c.connector_id}
    names = {}
    if connector_ids:
        names = {
            c.id: c.name
            for c in (
                await db.execute(select(TallyConnector).where(TallyConnector.id.in_(connector_ids)))
            ).scalars().all()
        }

    now = datetime.utcnow()
    per_client: dict[str, dict] = {}
    oldest_overall = 0
    for voucher, client in rows:
        queued_at = voucher.queued_at or voucher.updated_at or now
        mins = max(0, int((now - queued_at).total_seconds() // 60))
        oldest_overall = max(oldest_overall, mins)
        item = per_client.setdefault(client.id, {
            "client_id": client.id,
            "name": client.name,
            "count": 0,
            "oldest_minutes": 0,
            "pc_name": names.get(client.connector_id or "", None),
            "pc_state": _pc_state(client.connector_id),
        })
        item["count"] += 1
        item["oldest_minutes"] = max(item["oldest_minutes"], mins)

    return {
        "count": len(rows),
        "oldest_minutes": oldest_overall,
        "stale": oldest_overall >= STALE_MINUTES,
        "clients": sorted(per_client.values(), key=lambda x: -x["oldest_minutes"]),
    }
