from app.core.deps import get_current_user
from fastapi import HTTPException
"""
WebSocket endpoint for the Tally Connector agent.

Each ClearbookConnector.exe install (one Tally PC) opens one persistent WSS
connection authenticated by its own connector API key.

Endpoint: GET /api/v1/tally/ws/?token=<connector_api_key>
"""
import logging
import asyncio
from xml.sax.saxutils import escape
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
        if row:
            from app.services.subscriptions import subscription
            sub = await subscription(db, row[1])
            if sub and (sub.suspended or sub.end <= datetime.utcnow()):
                return None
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
            # Going on or offline is not a change to the company. Keep its own timestamp,
            # or every prepared entry would be reported as changed after a reconnect.
            .values(tally_connector_status=status, updated_at=Client.updated_at)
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
    tunnel_manager.set_tally_alive(connector_id, False)
    last_status = "checking"
    modern = False
    try:
        await _set_connector_status(connector_id, last_status)
        while True:
            try:
                # Legacy connectors only report again on an application ping.
                data = await asyncio.wait_for(websocket.receive_json(), 50 if modern else 15)
            except asyncio.TimeoutError:
                if modern:
                    await websocket.close(code=1011)
                    break
                await websocket.send_json({"type": "ping"})
                continue
            if not tunnel_manager.owns(connector_id, websocket):
                await websocket.close(code=1000)
                break
            if "tally_alive" in data:
                modern = "state" in data
                alive = data["tally_alive"] is True
                added = tunnel_manager.update_companies(connector_id, data.get("company_ids"))
                tunnel_manager.update_company_names(connector_id, data.get("company_names"))
                tunnel_manager.set_policy_scalars(connector_id, data.get("policy_scalars"))
                tunnel_manager.set_tally_alive(connector_id, alive, data.get("pause_seconds"))
                status = "connected" if alive else {
                    "unresponsive": "tally_unresponsive", "no_company": "no_company"
                }.get(data.get("state"), "tally_offline")
                if status != last_status or (alive and added):
                    await _set_connector_status(connector_id, status)
                    last_status = status
                    if status == "connected":
                        schedule_queue_retry(connector_id)  # Tally just came back
                        from app.services.decision_jobs import reconnected
                        try:
                            await reconnected(AsyncSessionLocal,tenant_id,connector_id)
                        except Exception:
                            logger.exception("Master reconnect scheduling deferred")
                            last_status = "checking"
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
                response_xml = f"<ERROR>{escape(str(error))}</ERROR>"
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
        "status": client.tally_connector_status if is_live else "offline",
        "tally_alive": is_live and tunnel_manager.tally_alive(client.connector_id),
    }
