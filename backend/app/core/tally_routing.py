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
from time import monotonic
import re
from contextlib import asynccontextmanager
from contextvars import ContextVar

import httpx
from sqlalchemy import select

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.tally_tunnel import tunnel_manager
from app.models.client import Client
from app.models.tally_connector import TallyConnector

logger = logging.getLogger(__name__)

TUNNEL_WAIT_SECONDS = 20
TALLY_READ_TIMEOUT_SECONDS = 60
_dashboard_route = ContextVar("dashboard_tally_route", default=None)
_active_dashboard_pcs = set()
_report_backoff = {}
REPORT_BUDGET = 90
REPORT_PAUSE = 0.15
REPORT_COOLDOWN = 120


def _pause_reports(key, xml, reason):
    _report_backoff[key] = monotonic() + REPORT_COOLDOWN
    # Never log raw XML, company or ledger names.
    stage = re.search(r"<(?:SUBTYPE|ID)>([a-zA-Z ]{1,64})</", xml)
    logger.warning("Tally report paused pc=%s stage=%s reason=%s", key,
                   stage[1] if stage else "export", reason)



async def _direct_http(host: str, port: int, xml_payload: str, timeout: float = 30.0) -> str:
    """Send XML directly to Tally over HTTP (development / direct mode)."""
    url = f"http://{host}:{port}"
    async with httpx.AsyncClient(timeout=timeout) as client:
        try:
            response = await client.post(
                url,
                content=xml_payload.encode("utf-8"),
                headers={"Content-Type": "text/xml;charset=utf-8"},
            )
        except httpx.TimeoutException as exc:
            raise ConnectionError(f"Tally did not respond within {timeout:g} seconds. Check that Tally is responsive and the company is open, then retry. Any pending posting must be read back before another send.") from exc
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


@asynccontextmanager
async def dashboard_tally_read(client: Client, *, is_disconnected=None):
    """Run one manually requested report read at a time per Tally PC."""
    if not client.tally_company:
        raise ValueError("Configure this company's Tally connection before reading the report.")
    connector = await _connector_for_client(client)
    key = ("connector", connector.id) if connector else ("direct", client.tally_host, client.tally_port)
    if key in _active_dashboard_pcs:
        raise ConnectionError("This Tally PC is already reading a report. Wait for that read to finish.")
    token = _dashboard_route.set((connector, is_disconnected, key, monotonic() + REPORT_BUDGET, client.id))
    _active_dashboard_pcs.add(key)
    try:
        yield
    finally:
        _dashboard_route.reset(token)
        _active_dashboard_pcs.remove(key)


@asynccontextmanager
async def report_session(client):
    """Standalone service reads share the enclosing report's PC and deadline."""
    if _dashboard_route.get() is not None:
        yield
    else:
        async with dashboard_tally_read(client):
            yield


async def route_tally_xml(client: Client, xml_payload: str) -> str:
    dashboard = _dashboard_route.get()
    if dashboard is not None:
        connector, is_disconnected, key, deadline, client_id = dashboard
        if client.id != client_id:
            raise ValueError("Cannot switch companies during a report.")
        if _report_backoff.get(key, 0) > monotonic():
            raise ConnectionError("Tally is recovering from a timeout. Reports pause for two minutes. Confirm Tally is responsive before trying again.")
        _report_backoff.pop(key, None)
        await asyncio.sleep(REPORT_PAUSE)
        if monotonic() >= deadline:
            raise TimeoutError("Report time limit reached. Select a shorter period or retry when Tally is idle.")
        if is_disconnected and await is_disconnected():
            raise ConnectionError("The report was closed before the next Tally export.")
    else:
        connector = await _connector_for_client(client)
    direct = settings.DEBUG or getattr(client, "tally_direct_mode", False)

    if dashboard is None and connector is not None and not tunnel_manager.is_connected(connector.id) and not direct:
        for _ in range(TUNNEL_WAIT_SECONDS):
            if tunnel_manager.is_connected(connector.id):
                break
            await asyncio.sleep(1)

    # Exports are read-only and safe to retry after a timeout. Never retry an
    # import/write here: a lost response may mean Tally already accepted it.
    read_only = bool(re.search(r"<TALLYREQUEST>\s*EXPORT\s*</TALLYREQUEST>", xml_payload, re.I))
    if dashboard is not None and not read_only:
        raise ValueError("Dashboard requests can only export from Tally.")
    attempts = 2 if read_only and dashboard is None else 1
    timeout = TALLY_READ_TIMEOUT_SECONDS if read_only else 30.0
    if dashboard is not None:
        timeout = min(30.0, deadline - monotonic())
        if timeout < 5:
            raise TimeoutError("Report time limit reached.")
    for attempt in range(attempts):
        sent = False
        try:
            if connector is not None and tunnel_manager.is_connected(connector.id):
                if dashboard is not None and tunnel_manager.has_pending_request(connector.id):
                    raise ConnectionError("Tally is handling another request. Try again after it finishes.")
                if not tunnel_manager.tally_alive(connector.id):
                    raise ConnectionError(
                        f"Tally on '{connector.name}' is offline, checking, or not responding. "
                        f"Open '{client.tally_company or client.name}' and check Settings > Tally PCs."
                    )
                if tunnel_manager.company_open(connector.id, client.tally_company) is False:
                    raise ConnectionError(
                        f"Open '{client.tally_company}' on '{connector.name}' and wait for the next 15-second check."
                    )
                logger.info("[TallyRoute] Via connector=%s client=%s", connector.id, client.id)
                sent = True
                request = tunnel_manager.send_and_wait(connector.id, xml_payload, timeout=timeout)
                result = await asyncio.wait_for(request, timeout) if dashboard else await request
                if dashboard and result.strip().startswith("<ERROR>"):
                    from xml.etree.ElementTree import fromstring
                    message = fromstring(result).text or "Tally connector failed to read the report."
                    if message.startswith(("Open ", "Invalid Tally company")):
                        sent = False  # connector rejected the request before sending XML
                    raise ConnectionError(message)
                return result

            if direct:
                logger.info("[TallyRoute] Via direct HTTP: %s:%s", client.tally_host, client.tally_port)
                sent = True
                request = _direct_http(client.tally_host, client.tally_port, xml_payload, timeout=timeout)
                return await asyncio.wait_for(request, timeout) if dashboard else await request
            break
        except asyncio.CancelledError:
            if dashboard and sent:
                _pause_reports(key, xml_payload, "cancelled")
            raise
        except (ConnectionError, TimeoutError, httpx.TransportError) as exc:
            if dashboard and sent:
                _pause_reports(key, xml_payload, type(exc).__name__)
                if isinstance(exc, TimeoutError):
                    raise TimeoutError("Tally did not respond to the report. No entries were sent. Wait two minutes before trying again.") from exc
                if "did not respond" in str(exc).lower() or isinstance(exc, httpx.TransportError):
                    raise ConnectionError("Tally did not respond to the report. No entries were sent. Wait two minutes before trying again.") from exc
            if not isinstance(exc, (ConnectionError, TimeoutError, httpx.TimeoutException, httpx.ConnectError)):
                raise
            if attempt + 1 >= attempts:
                raise
            logger.warning("Read-only Tally request timed out; retrying once client=%s error=%s", client.id, exc)
            await asyncio.sleep(1)

    where = f"connector '{connector.name}'" if connector else "a Tally Connector"
    raise ConnectionError(
        f"Tally Connector is not connected for client '{client.name}' "
        f"({where}). Make sure ClearbookConnector.exe is running on that client's Tally PC."
    )
