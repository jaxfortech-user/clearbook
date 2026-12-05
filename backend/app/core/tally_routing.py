"""
Tally routing abstraction.

Every Tally API endpoint calls route_tally_xml() — none talk to Tally directly.

Routing for a client:
  1. Its assigned connector (Client.connector_id) is connected → WebSocket tunnel.
     If the connector is assigned but briefly offline, wait a short grace
     period for it to reconnect before failing.
  2. Development (DEBUG) or client.tally_direct_mode → direct HTTP.
  3. Otherwise ConnectionError.

A client with no assigned connector uses the tenant's connector when the
tenant has exactly one; with several, the client must be assigned explicitly.
"""
import asyncio
import logging

import httpx
from sqlalchemy import select

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.tally_tunnel import tunnel_manager
from app.models.client import Client
from app.models.tally_connector import TallyConnector

logger = logging.getLogger(__name__)

TUNNEL_WAIT_SECONDS = 20


async def _direct_http(host: str, port: int, xml_payload: str) -> str:
    """Send XML directly to Tally over HTTP (development / direct mode)."""
    url = f"http://{host}:{port}"
    async with httpx.AsyncClient(timeout=30.0) as client:
        try:
            response = await client.post(
                url,
                content=xml_payload.encode("utf-8"),
                headers={"Content-Type": "text/xml;charset=utf-8"},
            )
        except httpx.TimeoutException as exc:
            raise ConnectionError("Tally did not respond within 30 seconds. Check that Tally is responsive and the company is open, then retry. Any pending posting must be read back before another send.") from exc
        response.raise_for_status()
        return response.text


async def _connector_for_client(client: Client) -> TallyConnector | None:
    if client.connector_id:
        async with AsyncSessionLocal() as db:
            return (
                await db.execute(
                    select(TallyConnector).where(TallyConnector.id == client.connector_id)
                )
            ).scalar_one_or_none()

    async with AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                select(TallyConnector).where(TallyConnector.tenant_id == client.tenant_id)
            )
        ).scalars().all()
    return rows[0] if len(rows) == 1 else None


async def route_tally_xml(client: Client, xml_payload: str) -> str:
    connector = await _connector_for_client(client)
    direct = settings.DEBUG or getattr(client, "tally_direct_mode", False)

    if connector is not None and not tunnel_manager.is_connected(connector.id) and not direct:
        for _ in range(TUNNEL_WAIT_SECONDS):
            if tunnel_manager.is_connected(connector.id):
                break
            await asyncio.sleep(1)

    if connector is not None and tunnel_manager.is_connected(connector.id):
        if not tunnel_manager.tally_alive(connector.id):
            raise ConnectionError(
                f"Tally is not open on the PC '{connector.name}'. Open Tally with "
                f"the company for '{client.name}' and enable the Tally gateway."
            )
        logger.info("[TallyRoute] Via connector=%s client=%s", connector.id, client.id)
        return await tunnel_manager.send_and_wait(connector.id, xml_payload)

    if direct:
        logger.info("[TallyRoute] Via direct HTTP: %s:%s", client.tally_host, client.tally_port)
        return await _direct_http(client.tally_host, client.tally_port, xml_payload)

    where = f"connector '{connector.name}'" if connector else "a Tally Connector"
    raise ConnectionError(
        f"Tally Connector is not connected for client '{client.name}' "
        f"({where}). Make sure ClearbookConnector.exe is running on that client's Tally PC."
    )
