"""
TallyTunnelManager — in-memory registry of live Tally Connector sockets.

Keyed by connector_id (one row in tally_connectors = one Tally machine),
not by tenant. A CA firm can have several connectors, and a dropped or
stale socket on one machine never affects the others.

Requests are correlated with UUID4 request_ids so concurrent calls never
cross responses.  This registry lives in one server process; if the API is
ever scaled to several workers/hosts, the registry must move to Redis.
"""
import asyncio
import logging
import hashlib
from time import monotonic
from typing import Dict, Optional
from uuid import uuid4

from fastapi import WebSocket

logger = logging.getLogger(__name__)


class TallyTunnelManager:

    def __init__(self):
        # connector_id → live WebSocket
        self._connections: Dict[str, WebSocket] = {}
        # "connector_id:request_id" → Future[str]
        self._pending: Dict[str, asyncio.Future] = {}
        # connector_id → whether Tally answers on that PC (from the heartbeat)
        self._companies: dict[str, set[str]] = {}
        self._company_names: dict[str, list[str]] = {}
        self._recovery_until: dict[str, float] = {}
        self._policy_scalars: set[str] = set()
        self._heartbeat: dict[str, float] = {}
        self._tally_alive: Dict[str, bool] = {}

    # ── Connection lifecycle ──────────────────────────────────────────────────

    def register(self, connector_id: str, websocket: WebSocket) -> None:
        old = self._connections.get(connector_id)
        if old is not None and old is not websocket:
            # A newer socket for the same machine replaces the old one.
            logger.info("[Tunnel] Replacing stale socket for connector=%s", connector_id)
            self.deregister(connector_id, old)
        self._connections[connector_id] = websocket
        logger.info("[Tunnel] Registered connector=%s", connector_id)

    def deregister(self, connector_id: str, websocket: Optional[WebSocket] = None) -> bool:
        """
        Remove a connector's socket. If `websocket` is given, only remove it
        when it is still the registered socket (a newer connection must not be
        removed by the teardown of an older one).

        Returns True if the connector was actually removed (caller may then mark
        it offline).
        """
        current = self._connections.get(connector_id)
        if websocket is not None and current is not websocket:
            logger.info("[Tunnel] Ignoring deregister of superseded socket connector=%s", connector_id)
            return False
        self._connections.pop(connector_id, None)
        self._companies.pop(connector_id, None)
        self._company_names.pop(connector_id, None)
        self._tally_alive.pop(connector_id, None)
        self._policy_scalars.discard(connector_id)
        self._heartbeat.pop(connector_id, None)
        self._recovery_until.pop(connector_id, None)
        prefix = f"{connector_id}:"
        for fk in [k for k in self._pending if k.startswith(prefix)]:
            future = self._pending.pop(fk, None)
            if future and not future.done():
                future.set_exception(ConnectionError("Tally Connector disconnected during request"))
        logger.info("[Tunnel] Deregistered connector=%s", connector_id)
        return True

    async def disconnect(self, connector_id: str) -> None:
        """Close a connector's socket (used when its key is rotated or it is deleted)."""
        ws = self._connections.get(connector_id)
        self.deregister(connector_id)
        if ws is not None:
            try:
                await ws.close(code=4001)
            except Exception:
                pass

    def owns(self, connector_id, websocket):
        return self._connections.get(connector_id) is websocket

    def update_companies(self, connector_id, ids):
        if not isinstance(ids, list):  # older connector
            return False
        current = {value for value in ids if isinstance(value, str) and len(value) == 64}
        added = current - self._companies.get(connector_id, set())
        self._companies[connector_id] = current
        return bool(added)

    def company_open(self, connector_id, name):
        if not name or connector_id not in self._companies:
            return None
        digest = hashlib.sha256(name.strip().casefold().encode()).hexdigest()
        return digest in self._companies[connector_id]

    def update_company_names(self, connector_id, names):
        ids = self._companies.get(connector_id, set())
        self._company_names[connector_id] = sorted({name for name in (names if isinstance(names, list) else [])
            if isinstance(name, str) and 0 < len(name) <= 255
            and hashlib.sha256(name.strip().casefold().encode()).hexdigest() in ids})

    def company_names(self, connector_id):
        return self._company_names.get(connector_id, [])

    def set_tally_alive(self, connector_id: str, alive: bool, pause_seconds=0) -> None:
        seconds = min(120, max(0, pause_seconds)) if type(pause_seconds) is int else 0
        self._recovery_until[connector_id] = monotonic() + seconds
        self._heartbeat[connector_id] = monotonic()
        self._tally_alive[connector_id] = bool(alive)

    def recovery_seconds(self, connector_id):
        return max(0, int(self._recovery_until.get(connector_id, 0) - monotonic() + 0.999))

    def set_policy_scalars(self, connector_id, supported):
        if supported is True:
            self._policy_scalars.add(connector_id)
        else:
            self._policy_scalars.discard(connector_id)

    def supports_policy_scalars(self, connector_id):
        return connector_id in self._policy_scalars

    def heartbeat_age(self, connector_id):
        last = self._heartbeat.get(connector_id)
        return int(monotonic() - last) if last is not None else None

    def tally_alive(self, connector_id: str) -> bool:
        """Require recent independent confirmation from the connector."""
        age = self.heartbeat_age(connector_id)
        return (age is not None and age < 50 and not self.recovery_seconds(connector_id)
                and self._tally_alive.get(connector_id, False))

    def is_connected(self, connector_id: str) -> bool:
        return bool(connector_id) and connector_id in self._connections

    def connected_connectors(self) -> list[str]:
        return list(self._connections.keys())

    def connection_count(self) -> int:
        return len(self._connections)

    async def disconnect_all(self) -> None:
        """Called on app shutdown to close all active tunnels."""
        for connector_id in list(self._connections.keys()):
            await self.disconnect(connector_id)
        logger.info("[Tunnel] All connections closed on shutdown")

    # ── Request / response ────────────────────────────────────────────────────

    def has_pending_request(self, connector_id: str) -> bool:
        return any(key.startswith(f"{connector_id}:") and not future.done() for key, future in self._pending.items())

    async def send_and_wait(
        self,
        connector_id: str,
        xml_payload: str,
        timeout: float = 30.0,
    ) -> str:
        websocket = self._connections.get(connector_id)
        if not websocket:
            raise ConnectionError("Tally Connector is not connected.")

        request_id = str(uuid4())
        future_key = f"{connector_id}:{request_id}"
        loop = asyncio.get_running_loop()
        future: asyncio.Future[str] = loop.create_future()
        self._pending[future_key] = future

        try:
            await websocket.send_json({"request_id": request_id, "xml": xml_payload})
            return await asyncio.wait_for(asyncio.shield(future), timeout=timeout)
        except asyncio.TimeoutError:
            raise TimeoutError(
                f"Tally did not respond within {timeout}s (request='{request_id}')"
            )
        finally:
            self._pending.pop(future_key, None)

    def resolve(self, connector_id: str, request_id: str, response_xml: str) -> bool:
        """Called when a connector sends back a response."""
        future = self._pending.get(f"{connector_id}:{request_id}")
        if future and not future.done():
            future.set_result(response_xml)
            return True
        logger.warning("[Tunnel] No pending future for request_id=%s", request_id)
        return False


# Global singleton — imported by tally_ws.py, tally_routing.py, connector API
tunnel_manager = TallyTunnelManager()
