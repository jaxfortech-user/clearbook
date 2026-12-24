"""
Tally Connector management (per machine).

A CA firm creates one connector per Tally PC, installs ClearbookConnector.exe
there with that connector's key, and assigns its clients to it.

POST   /api/v1/connector/connectors                  create a connector (returns its key once)
GET    /api/v1/connector/connectors                  list connectors with live status and clients
PUT    /api/v1/connector/connectors/{id}/clients     set exactly which clients this PC serves
GET    /api/v1/connector/connectors/{id}/setup-file  download clearbook-setup.json for this PC
POST   /api/v1/connector/connectors/{id}/rotate-key  issue a new key (old key stops working)
DELETE /api/v1/connector/connectors/{id}             delete; its clients become unassigned

Legacy (kept for the current settings page):
POST /api/v1/connector/generate-key  rotates the tenant's first connector key
GET  /api/v1/connector/key           returns the tenant's first connector key
GET  /api/v1/connector/status        status of every client in the tenant
"""
import json
import logging
import secrets
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.deps import get_current_user
from app.core.tally_tunnel import tunnel_manager
from app.models.client import Client
from app.models.tally_connector import TallyConnector
from app.models.tenant import Tenant
from app.models.user import User

logger = logging.getLogger(__name__)
router = APIRouter()

CLEARBOOK_HOST = "clearbook-app.duckdns.org"


class ConnectorCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)


def _new_key() -> str:
    return "cb_" + secrets.token_hex(24)  # 48 hex chars, 192-bit


def _config_template(api_key: str) -> dict:
    return {
        "clearbook_host": CLEARBOOK_HOST,
        "api_key": api_key,
        "tally_host": "127.0.0.1",
        "tally_port": 9000,
    }


async def _tenant_connector(db: AsyncSession, tenant_id: str, connector_id: str) -> TallyConnector:
    row = (
        await db.execute(
            select(TallyConnector).where(
                TallyConnector.id == connector_id,
                TallyConnector.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="Connector not found")
    return row


def _live_status(connector: TallyConnector) -> str:
    """Stored status while the socket is live, otherwise offline."""
    if tunnel_manager.is_connected(connector.id):
        return connector.status or "connected"
    return "offline"


# ── Per-machine connectors ────────────────────────────────────────────────────

@router.post("/connectors")
async def create_connector(
    payload: ConnectorCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    connector = TallyConnector(
        tenant_id=str(current_user.tenant_id),
        name=payload.name.strip(),
        api_key=_new_key(),
        status="offline",
    )
    db.add(connector)
    await db.commit()
    await db.refresh(connector)
    logger.info("Created connector %s for tenant %s", connector.id, connector.tenant_id)
    return {
        "id": connector.id,
        "name": connector.name,
        "api_key": connector.api_key,
        "config_template": _config_template(connector.api_key),
    }


@router.get("/connectors")
async def list_connectors(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    connectors = (
        await db.execute(
            select(TallyConnector)
            .where(TallyConnector.tenant_id == str(current_user.tenant_id))
            .order_by(TallyConnector.created_at)
        )
    ).scalars().all()

    clients = (
        await db.execute(
            select(Client).where(Client.tenant_id == str(current_user.tenant_id))
        )
    ).scalars().all()

    out = []
    for c in connectors:
        assigned = [
            {"id": cl.id, "name": cl.name,
             "company_open": tunnel_manager.company_open(c.id, cl.tally_company)
             if tunnel_manager.tally_alive(c.id) else None}
            for cl in clients if cl.connector_id == c.id
        ]
        out.append({
            "id": c.id,
            "name": c.name,
            "status": _live_status(c),
            "companies": tunnel_manager.company_names(c.id) if tunnel_manager.is_connected(c.id) else [],
            "last_seen_at": c.last_seen_at.isoformat() if c.last_seen_at else None,
            "clients": assigned,
        })
    unassigned = [{"id": cl.id, "name": cl.name} for cl in clients if not cl.connector_id and not cl.parent_client_id]
    all_clients = [
        {"id": cl.id, "name": cl.name, "connector_id": cl.connector_id}
        for cl in sorted(clients, key=lambda x: (x.name or "").lower()) if not cl.parent_client_id
    ]
    return {"connectors": out, "unassigned_clients": unassigned, "all_clients": all_clients}


@router.post("/connectors/{connector_id}/rotate-key")
async def rotate_connector_key(
    connector_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    connector = await _tenant_connector(db, str(current_user.tenant_id), connector_id)
    connector.api_key = _new_key()
    await db.commit()
    # The machine must re-install/re-configure with the new key; drop the old socket.
    await tunnel_manager.disconnect(connector.id)
    return {
        "id": connector.id,
        "name": connector.name,
        "api_key": connector.api_key,
        "config_template": _config_template(connector.api_key),
    }


@router.delete("/connectors/{connector_id}")
async def delete_connector(
    connector_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    connector = await _tenant_connector(db, str(current_user.tenant_id), connector_id)
    shared = (await db.execute(select(Client.id).where(Client.tenant_id == connector.tenant_id,
        Client.connector_id == connector.id, Client.parent_client_id.is_not(None)))).first()
    primary_ids = (await db.execute(select(Client.id).where(Client.tenant_id == connector.tenant_id,
        Client.connector_id == connector.id))).scalars().all()
    if primary_ids and (await db.execute(select(Client.id).where(
            Client.tenant_id == connector.tenant_id, Client.parent_client_id.in_(primary_ids)))).first():
        raise HTTPException(409, "This PC is the primary connection for a shared company.")
    if shared:
        raise HTTPException(409, "This PC has a shared company workspace. Keep its connection to preserve posting history.")
    await db.execute(
        update(Client)
        .where(Client.connector_id == connector.id)
        .values(connector_id=None, tally_connector_status="not_installed")
    )
    await db.delete(connector)
    await db.commit()
    await tunnel_manager.disconnect(connector_id)
    return {"success": True}


@router.get("/connectors/{connector_id}/setup-file")
async def connector_setup_file(
    connector_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Setup file for one Tally PC. The CA saves it in the same folder as
    ClearbookConnector.exe; the connector imports it on first run, so there
    is no key to paste.
    """
    connector = await _tenant_connector(db, str(current_user.tenant_id), connector_id)
    body = json.dumps(_config_template(connector.api_key), indent=2)
    return Response(
        content=body,
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="clearbook-setup.json"'},
    )


class ConnectorClients(BaseModel):
    client_ids: list[str]


@router.put("/connectors/{connector_id}/clients")
async def set_connector_clients(
    connector_id: str,
    payload: ConnectorClients,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Set exactly which clients this connector (Tally PC) serves.
    Clients listed are assigned (moving them off any other connector);
    clients previously on this connector but not listed are unassigned.
    """
    tenant_id = str(current_user.tenant_id)
    connector = await _tenant_connector(db, tenant_id, connector_id)
    wanted = set(payload.client_ids)
    clients = (
        await db.execute(select(Client).where(Client.tenant_id == tenant_id))
    ).scalars().all()
    if not wanted <= {c.id for c in clients if not c.parent_client_id}:
        raise HTTPException(status_code=400, detail="One or more clients do not belong to this firm")

    status = _live_status(connector)
    for c in clients:
        if c.parent_client_id:
            continue
        if c.connector_id == connector.id and c.id not in wanted:
            child = (await db.execute(select(Client.id).where(Client.parent_client_id == c.id))).first()
            if child:
                raise HTTPException(409, "Keep the primary PC assigned while shared workspaces exist.")
        if c.id in wanted:
            if c.connector_id != connector.id and (await db.execute(select(Client.id).where(
                    Client.parent_client_id == c.id))).first():
                raise HTTPException(409, "The primary PC cannot be moved while shared workspaces exist.")
            c.connector_id = connector.id
            c.tally_connector_status = status
        elif c.connector_id == connector.id:
            c.connector_id = None
            c.tally_connector_status = "not_installed"
    await db.commit()
    return {"success": True, "assigned": len(wanted)}


# ── Legacy endpoints (current settings page) ──────────────────────────────────

async def _default_connector(db: AsyncSession, tenant_id: str) -> Optional[TallyConnector]:
    return (
        await db.execute(
            select(TallyConnector)
            .where(TallyConnector.tenant_id == tenant_id)
            .order_by(TallyConnector.created_at)
        )
    ).scalars().first()


@router.post("/generate-key")
async def generate_connector_key(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Rotate the tenant's first connector key, creating one if none exists."""
    tenant_id = str(current_user.tenant_id)
    tenant = (await db.execute(select(Tenant).where(Tenant.id == tenant_id))).scalar_one_or_none()
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    connector = await _default_connector(db, tenant_id)
    if connector is None:
        connector = TallyConnector(tenant_id=tenant_id, name="Default Tally PC", api_key=_new_key(), status="offline")
        db.add(connector)
    else:
        connector.api_key = _new_key()
        await tunnel_manager.disconnect(connector.id)
    tenant.connector_api_key = connector.api_key
    await db.commit()
    await db.refresh(connector)
    return {"api_key": connector.api_key, "config_template": _config_template(connector.api_key)}


@router.get("/key")
async def get_connector_key(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    connector = await _default_connector(db, str(current_user.tenant_id))
    return {"connector_api_key": connector.api_key if connector else None}


@router.get("/status")
async def connector_status_all(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Live status of every client, using each client's own connector."""
    tenant_id = str(current_user.tenant_id)
    clients = (
        await db.execute(select(Client).where(Client.tenant_id == tenant_id))
    ).scalars().all()
    connectors = {
        c.id: c
        for c in (
            await db.execute(select(TallyConnector).where(TallyConnector.tenant_id == tenant_id))
        ).scalars().all()
    }
    result = []
    for c in clients:
        conn = connectors.get(c.connector_id or "")
        result.append({
            "client_id": str(c.id),
            "client_name": c.name,
            "connector_id": c.connector_id,
            "status": c.tally_connector_status,
            "tally_alive": tunnel_manager.is_connected(c.connector_id or "") and tunnel_manager.tally_alive(c.connector_id),
            "connector_name": conn.name if conn else None,
        })
    return result
