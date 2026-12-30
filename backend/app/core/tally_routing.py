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
from weakref import WeakValueDictionary
from app.core import tally_reuse
from app.core.tally_guard import validate_export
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
                    select(TallyConnector).where(TallyConnector.id == client.connector_id, TallyConnector.tenant_id == client.tenant_id)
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


async def discovery_health(client):
    """Read heartbeat metadata only. Polling never touches Tally."""
    connector = await _connector_for_client(client)
    key = ("connector", connector.id) if connector else ("direct", client.tally_host, client.tally_port)
    remaining = max(0, int(_report_backoff.get(key, 0) - monotonic() + 0.999))
    if not connector:
        return {"connector": "direct" if settings.DEBUG or getattr(client, "tally_direct_mode", False)
                else "unassigned", "pause_seconds": remaining}
    cid = connector.id
    remaining = max(remaining, tunnel_manager.recovery_seconds(cid))
    age = tunnel_manager.heartbeat_age(cid)
    connected = tunnel_manager.is_connected(cid)
    return {"connector": "disconnected" if not connected else "checking" if age is None
            else "stale" if age >= 50 else "connected",
            "policy_scalars": tunnel_manager.supports_policy_scalars(cid),
            "heartbeat_seconds": age, "pause_seconds": remaining,
            "tally": "unknown" if not connected or age is None or age >= 50 else
            "busy" if tunnel_manager.has_pending_request(cid) else
            "responding" if tunnel_manager.tally_alive(cid) else "unavailable"}


_pc_locks = WeakValueDictionary()


def _unsent(error):
    """Mark a failure that happened before anything left for Tally, so a write can safely be tried again."""
    error.write_not_sent = True
    return error


async def route_tally_xml(client: Client, xml_payload: str) -> str:
    validate_export(xml_payload)
    dashboard = _dashboard_route.get()
    if dashboard is None and (saved := tally_reuse.recall(client, xml_payload)) is not None:
        return saved
    question = xml_payload
    connector = dashboard[0] if dashboard else await _connector_for_client(client)
    key = ("connector", connector.id) if connector else ("direct", client.tally_host, client.tally_port)
    lock = _pc_locks.setdefault(key, asyncio.Lock())
    try:
        await asyncio.wait_for(lock.acquire(), 35)
    except TimeoutError as exc:
        raise _unsent(ConnectionError("Tally is busy. Wait for the current request to finish.")) from exc
    try:
        if _report_backoff.get(key, 0) > monotonic():
            raise _unsent(ConnectionError("Tally is recovering from a timeout. Wait two minutes before retrying."))
        _report_backoff.pop(key, None)
        # Older Windows connectors reject unknown company fields. Negotiate
        # within the existing request, without retries or unbounded exports.
        if connector and "<SUBTYPE>Company</SUBTYPE>" in xml_payload and not tunnel_manager.supports_policy_scalars(connector.id):
            from app.core.tally_guard import POLICY_SCALARS
            for field in POLICY_SCALARS:
                xml_payload = xml_payload.replace(f"<FETCH>{field}</FETCH>", "")
            validate_export(xml_payload)
        from xml.etree.ElementTree import fromstring
        envelope = fromstring(re.sub(r"&#0*4;", "", xml_payload))
        requests = [(n.text or "").strip().casefold() for n in envelope.iter()
                    if n.tag.rsplit("}", 1)[-1].upper() == "TALLYREQUEST"]
        if len(requests) != 1:
            raise ValueError("Expected one Tally request.")
        if requests[0] not in ("export", "export data", "import", "import data"):
            raise ValueError("Unexpected Tally operation.")
        if requests[0].startswith("import"):
            return await _import_scoped(client, xml_payload, connector, key)
        answer = await _dispatch(client, xml_payload, connector, key)
        if dashboard is None:
            tally_reuse.remember(client, question, answer)
        return answer
    finally:
        lock.release()


async def _dispatch(client, xml_payload, connector, key):
    dashboard = _dashboard_route.get()
    if dashboard is not None:
        connector, is_disconnected, key, deadline, client_id = dashboard
        if client.id != client_id:
            raise ValueError("Cannot switch companies during a report.")
        await asyncio.sleep(REPORT_PAUSE)
        if monotonic() >= deadline:
            raise TimeoutError("Report time limit reached. Select a shorter period or retry when Tally is idle.")
        if is_disconnected and await is_disconnected():
            raise ConnectionError("The report was closed before the next Tally export.")
    direct = settings.DEBUG or getattr(client, "tally_direct_mode", False)

    if dashboard is None and connector is not None and not tunnel_manager.is_connected(connector.id) and not direct:
        for _ in range(TUNNEL_WAIT_SECONDS):
            if tunnel_manager.is_connected(connector.id):
                break
            await asyncio.sleep(1)

    # A lost response can leave Tally busy even after our deadline.
    read_only = bool(re.search(r"<TALLYREQUEST>\s*EXPORT\s*</TALLYREQUEST>", xml_payload, re.I))
    if dashboard is not None and not read_only:
        raise ValueError("Dashboard requests can only export from Tally.")
    timeout = TALLY_READ_TIMEOUT_SECONDS if read_only else 30.0
    if dashboard is not None:
        timeout = min(30.0, deadline - monotonic())
        if timeout < 5:
            raise TimeoutError("Report time limit reached.")
    if connector is not None or direct:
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
                result = await asyncio.wait_for(request, timeout)
                if not result.strip() or result.startswith("<ERRORMSG>Connector received an empty") or result.startswith("<ERROR>Tally did not respond"):
                    raise ConnectionError("Tally did not respond. Check the books before resending.")
                if result.strip().startswith("<ERROR>"):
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
                result = await asyncio.wait_for(request, timeout)
                if not result.strip():
                    raise ConnectionError("Tally did not respond.")
                return result
        except asyncio.CancelledError:
            if sent:
                _pause_reports(key, xml_payload, "cancelled")
            raise
        except (ConnectionError, TimeoutError, httpx.HTTPError) as exc:
            if sent:
                _pause_reports(key, xml_payload, type(exc).__name__)
            else:
                _unsent(exc)
            if dashboard and sent:
                if isinstance(exc, TimeoutError):
                    raise TimeoutError("Tally did not respond to the report. No entries were sent. Wait two minutes before trying again.") from exc
                if "did not respond" in str(exc).lower() or isinstance(exc, httpx.TransportError):
                    raise ConnectionError("Tally did not respond to the report. No entries were sent. Wait two minutes before trying again.") from exc
            raise

    where = f"connector '{connector.name}'" if connector else "a Tally Connector"
    raise _unsent(ConnectionError(
        f"Tally Connector is not connected for client '{client.name}' "
        f"({where}). Make sure ClearbookConnector.exe is running on that client's Tally PC."
    ))

async def _import_scoped(client, payload, connector, key):
    """Validate the actual envelope and live destination inside the PC lock."""
    leaving = []
    try:
        return await _import_checked(client, payload, connector, key, leaving)
    except Exception as exc:
        if not leaving:
            _unsent(exc)
        raise


async def _import_checked(client, payload, connector, key, leaving):
    from xml.sax.saxutils import escape
    from app.services.linked_tally import xml_root, LinkedPostingError
    from app.services.posting_controls import dispatch_fence, guard_master_values
    if _dashboard_route.get() is not None:
        raise ValueError("Reporting sessions are read-only.")
    root = xml_root(payload)
    name = client.tally_company
    guid = (client.tally_setup or {}).get("company_guid")
    if (not client.is_active or not name or not guid or len(root.findall(".//TALLYREQUEST")) != 1
            or root.findall(".//SVCURRENTCOMPANY") == []
            or [n.text for n in root.iter("SVCURRENTCOMPANY")] != [name]):
        raise LinkedPostingError("Import requires one active, verified company.")
    if client.connector_id and (not connector or connector.id != client.connector_id):
        raise LinkedPostingError("The assigned connector is unavailable.")
    guard_master_values(root)
    nodes = [n for n in root.iter() if n.tag.rsplit("}", 1)[-1].upper() == "VOUCHER"]
    if nodes and (len(nodes) != 1 or nodes[0].get("ACTION", "").lower() != "create"):
        raise LinkedPostingError("Only one claimed voucher creation is permitted.")
    identity = (
        "<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST>"
        f'<TYPE>Object</TYPE><SUBTYPE>Company</SUBTYPE><ID TYPE="Name">{escape(name)}</ID>'
        "</HEADER><BODY><DESC><STATICVARIABLES>"
        f"<SVCURRENTCOMPANY>{escape(name)}</SVCURRENTCOMPANY>"
        "<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES>"
        "<FETCHLIST><FETCH>Name</FETCH><FETCH>GUID</FETCH></FETCHLIST></DESC></BODY></ENVELOPE>"
    )
    validate_export(identity)
    live = xml_root(await _dispatch(client, identity, connector, key))
    # Tally can add summary counters such as <COMPANY>0</COMPANY> to its reply.
    # Use the same exact-name identity as every other company read.
    companies = [n for n in live.iter("COMPANY")
                 if (n.get("NAME") or n.findtext("NAME") or "").strip() == name.strip()]
    guids = {(g.text or "").strip() for n in companies for g in n.findall("GUID")}
    if len(companies) != 1 or guids != {guid.strip()}:
        reason = ("company not returned" if not companies else "more than one company returned"
                  if len(companies) > 1 else "company ID differs" if any(guids) else "company ID missing")
        raise LinkedPostingError("The live Tally company does not match the approved destination "
                                 f"({reason}). This write was not sent.")
    async with dispatch_fence(client, nodes[0] if nodes else None):
        leaving.append(True)
        tally_reuse.forget(client, masters=not nodes)
        response = await _dispatch(client, payload, connector, key)
        xml_root(response)
        return response
