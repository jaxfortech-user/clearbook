from app.core.deps import get_current_user
from fastapi import HTTPException
"""
WebSocket endpoint for the Tally Connector agent.

Each ClearbookConnector.exe install (one Tally PC) opens one persistent WSS
connection authenticated by its own connector API key.

Endpoint: GET /api/v1/tally/ws/?token=<connector_api_key>
"""
import logging
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect, Query
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import AsyncSessionLocal, get_db
from app.core.tally_tunnel import tunnel_manager
from app.models.client import Client
from app.models.tally_connector import TallyConnector
from app.services.tally_queue import schedule_queue_retry

logger = logging.getLogger(__name__)
router = APIRouter()


# ── Auth ──────────────────────────────────────────────────────────────────────

async def _connector_for_token(token: str) -> Optional[tuple[str, str]]:
    """Return (connector_id, tenant_id) for a valid key, else None."""
    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(
                select(TallyConnector.id, TallyConnector.tenant_id).where(
                    TallyConnector.api_key == token
                )
            )
        ).first()
    return (row[0], row[1]) if row else None


async def _set_connector_status(connector_id: str, status: str) -> None:
    """Record a connector's status and mirror it onto the clients assigned to it."""
    async with AsyncSessionLocal() as db:
        await db.execute(
            update(TallyConnector)
            .where(TallyConnector.id == connector_id)
            .values(status=status, last_seen_at=datetime.utcnow())
        )
        await db.execute(
            update(Client)
            .where(Client.connector_id == connector_id)
            .values(tally_connector_status=status)
        )
        await db.commit()


# ── WebSocket endpoint ────────────────────────────────────────────────────────

@router.websocket("/ws/")
async def tally_connector_ws(websocket: WebSocket, token: str = Query(...)):
    auth = await _connector_for_token(token)
    if not auth:
        await websocket.close(code=4001)
        logger.warning("[WS] Auth failed — unknown connector key")
        return

    connector_id, tenant_id = auth
    await websocket.accept()
    tunnel_manager.register(connector_id, websocket)
    tunnel_manager.set_tally_alive(connector_id, True)
    await _set_connector_status(connector_id, "connected")
    schedule_queue_retry(connector_id)
    logger.info("[WS] Connector connected: connector=%s tenant=%s", connector_id, tenant_id)

    last_status = "connected"
    try:
        while True:
            data = await websocket.receive_json()

            # Heartbeat from the connector
            if "tally_alive" in data:
                tunnel_manager.set_tally_alive(connector_id, bool(data["tally_alive"]))
                status = "connected" if data["tally_alive"] else "tally_offline"
                if status != last_status:
                    await _set_connector_status(connector_id, status)
                    last_status = status
                    if status == "connected":
                        schedule_queue_retry(connector_id)  # Tally just came back
                else:
                    async with AsyncSessionLocal() as db:
                        await db.execute(
                            update(TallyConnector)
                            .where(TallyConnector.id == connector_id)
                            .values(last_seen_at=datetime.utcnow())
                        )
                        await db.commit()
                continue

            # Tally response — resolve the pending request
            request_id = data.get("request_id")
            response_xml = data.get("response_xml", "")
            error = data.get("error")

            if error:
                logger.warning("[WS] Tally error for request %s: %s", request_id, error)
                response_xml = f"<ERROR>{error}</ERROR>"
            elif not isinstance(response_xml, str) or not response_xml.strip():
                logger.error("[WS] Connector returned an empty Tally response for request %s", request_id)
                response_xml = "<ERRORMSG>Connector received an empty XML response from the local Tally Gateway</ERRORMSG>"

            if request_id:
                tunnel_manager.resolve(connector_id, request_id, response_xml)

    except WebSocketDisconnect:
        logger.info("[WS] Connector disconnected: connector=%s", connector_id)
    except Exception:
        logger.exception("[WS] Connector loop failed: connector=%s", connector_id)
    finally:
        # Only mark offline if this socket is still the registered one. A newer
        # connection from the same PC must not be knocked offline by an old one.
        if tunnel_manager.deregister(connector_id, websocket):
            await _set_connector_status(connector_id, "offline")


# ── Status endpoint (frontend status dot) ─────────────────────────────────────

@router.get("/ws/connector-status/{client_id}")
async def connector_status(client_id: str, db: AsyncSession = Depends(get_db),
                           user=Depends(get_current_user)):
    from app.models.client import Client
    from app.core.deps import tenant_filter
    query = select(Client).where(Client.id == client_id)
    if tenant_filter(user):
        query = query.where(Client.tenant_id == tenant_filter(user))
    if (await db.execute(query)).scalar_one_or_none() is None:
        raise HTTPException(404, "Client not found")
    """Live status of the connector assigned to this client."""
    result = await db.execute(select(Client).where(Client.id == client_id))
    client = result.scalar_one_or_none()
    if not client:
        return {"status": "not_found", "tally_alive": False}
    is_live = tunnel_manager.is_connected(client.connector_id or "")
    return {
        "status": client.tally_connector_status,
        "tally_alive": is_live,
    }
