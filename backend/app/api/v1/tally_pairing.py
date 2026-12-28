"""One-time pairing for the Windows connector."""
import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from app.core.config import settings
from app.core.database import get_db
from app.core.deps import get_current_user
from app.models.tally_pairing import TallyPairing
from app.models.tally_connector import TallyConnector
from app.models.user import User
from app.models.client import Client
from app.core.tally_tunnel import tunnel_manager
from app.services.turnstile import throttle
from app.services.subscriptions import subscription, require_active

admin_router = APIRouter()
public_router = APIRouter()


def code_hash(code):
    return hmac.new(settings.SECRET_KEY.encode(), ('tally-pair:' + code).encode(), hashlib.sha256).hexdigest()


def normalize_code(code):
    return re.sub(r'[\s-]', '', code).upper()


class PairName(BaseModel):
    name: str = Field(min_length=1, max_length=255)


class PairCode(BaseModel):
    code: str = Field(min_length=16, max_length=32)


class PairCompany(BaseModel):
    client_id: str = Field(min_length=1, max_length=36)
    tally_company: str = Field(min_length=1, max_length=255)


def require_admin(user):
    if user.role != 'ca_admin' or not user.tenant_id:
        raise HTTPException(403, 'A firm administrator must pair Tally PCs.')


@admin_router.post('/pairings', status_code=201)
async def create_pairing(body: PairName, db=Depends(get_db), user=Depends(get_current_user)):
    require_admin(user)
    name = body.name.strip()
    if not name:
        raise HTTPException(422, 'Enter a PC name.')
    code = secrets.token_hex(8).upper()
    row = TallyPairing(tenant_id=user.tenant_id, created_by=user.id, name=name,
        code_hash=code_hash(code), expires_at=datetime.utcnow()+timedelta(minutes=10))
    db.add(row)
    await db.commit()
    return {'id': row.id, 'code': '-'.join(code[i:i+4] for i in range(0,16,4)),
            'expires_at': row.expires_at.isoformat()+'Z'}


@admin_router.get('/pairings/{pairing_id}')
async def pairing_status(pairing_id: str, db=Depends(get_db), user=Depends(get_current_user)):
    require_admin(user)
    row = (await db.execute(select(TallyPairing).where(TallyPairing.id == pairing_id,
        TallyPairing.tenant_id == user.tenant_id))).scalar_one_or_none()
    if not row:
        raise HTTPException(404, 'Pairing not found.')
    state = ('revoked' if row.revoked_at else 'paired' if row.redeemed_at else
             'expired' if row.expires_at <= datetime.utcnow() else 'waiting')
    online = bool(row.connector_id and tunnel_manager.is_connected(row.connector_id))
    connector = (await db.execute(select(TallyConnector).where(TallyConnector.id == row.connector_id,
        TallyConnector.tenant_id == user.tenant_id))).scalar_one_or_none() if row.connector_id else None
    return {'state': state, 'connector_id': row.connector_id, 'online': online,
            'tally_alive': bool(online and tunnel_manager.tally_alive(row.connector_id)),
            'tally_state': connector.status if connector and online else 'offline',
            'companies': tunnel_manager.company_names(row.connector_id) if online else []}


@admin_router.delete('/pairings/{pairing_id}')
async def revoke_pairing(pairing_id: str, db=Depends(get_db), user=Depends(get_current_user)):
    require_admin(user)
    row = (await db.execute(select(TallyPairing).where(TallyPairing.id == pairing_id,
        TallyPairing.tenant_id == user.tenant_id).with_for_update())).scalar_one_or_none()
    if not row:
        raise HTTPException(404, 'Pairing not found.')
    if row.redeemed_at:
        raise HTTPException(409, 'This code was already used. Manage the paired PC in Tally PCs.')
    row.revoked_at = datetime.utcnow()
    await db.commit()
    return {'revoked': True}


@admin_router.post('/pairings/{pairing_id}/company')
async def connect_pairing_company(pairing_id: str, body: PairCompany,
                                  db=Depends(get_db), user=Depends(get_current_user)):
    require_admin(user)
    row = (await db.execute(select(TallyPairing).where(TallyPairing.id == pairing_id,
        TallyPairing.tenant_id == user.tenant_id))).scalar_one_or_none()
    if not row or not row.connector_id or not row.redeemed_at:
        raise HTTPException(409, 'Pair the PC first.')
    return await connect_pc_company(row.connector_id, body, db, user)


@admin_router.post('/connectors/{connector_id}/company')
async def connect_existing_company(connector_id: str, body: PairCompany,
                                   db=Depends(get_db), user=Depends(get_current_user)):
    require_admin(user)
    return await connect_pc_company(connector_id, body, db, user)


async def connect_pc_company(pc, body, db, user):
    # Check firm ownership before reading live company names or changing mappings.
    connector = (await db.execute(select(TallyConnector).where(
        TallyConnector.id == pc, TallyConnector.tenant_id == user.tenant_id))).scalar_one_or_none()
    if not connector:
        raise HTTPException(404, 'Tally PC not found.')
    name = body.tally_company.strip()
    if not tunnel_manager.tally_alive(pc) or not tunnel_manager.is_connected(pc) or name not in tunnel_manager.company_names(pc):
        raise HTTPException(409, 'Open this company in Tally and wait for the PC to reconnect.')
    from app.api.v1.tally_workspaces import root_company, create_workspace, WorkspaceCreate
    from app.services.linked_tally import TallyGateway, inventory_key
    from app.services.audit_service import log
    from datetime import date
    root = await root_company(db, user, body.client_id, lock=True)
    if inventory_key(name) not in {inventory_key(n) for n in (root.name, root.trade_name, root.tally_company) if n}:
        raise HTTPException(409, 'The Tally company name does not match the shared company.')
    if root.connector_id and root.connector_id != pc:
        result = await create_workspace(root.id, WorkspaceCreate(connector_id=pc, tally_company=name), db, user)
        return {'workspace_id': result['workspace']['id'], 'connected': True}
    if root.connector_id == pc and root.tally_company and root.tally_company != name:
        raise HTTPException(409, 'This PC is already assigned to a different company name.')
    previous_guid = (root.tally_setup or {}).get('company_guid')
    if previous_guid and root.connector_id != pc:
        raise HTTPException(409, 'This company has a previous verified connection. Review its connection before changing PCs.')
    root.connector_id, root.tally_company = pc, name
    root.tally_host, root.tally_port = 'localhost', 9000
    root.tally_connector_status = 'connected'
    catalog = await TallyGateway(root, name, date.today(), date.today()).inventory_masters()
    if previous_guid and previous_guid != catalog['company_guid']:
        raise HTTPException(409, 'The Tally company identity has changed. Review the existing connection before continuing.')
    from app.services.master_catalog import read_chart, build_setup
    await read_chart(root, catalog, optional=True)
    root.tally_setup = build_setup(root, catalog)
    root.tally_last_sync = datetime.utcnow()
    from app.services.master_workflow import after_connection
    await after_connection(db,root,user)
    await log(db, 'client', root.id, 'tally_pc_paired', client_id=root.id, tenant_id=root.tenant_id,
        actor=user.email, details={'connector_id': pc, 'company_guid': catalog['company_guid']})
    await db.commit()
    return {'workspace_id': root.id, 'connected': True}


@public_router.post('/tally-pairing/redeem')
async def redeem_pairing(body: PairCode, request: Request, db=Depends(get_db)):
    await throttle('tally-pair-ip', request.client.host if request.client else 'unknown', 12, 600)
    await throttle('tally-pair-global', 'all', 300, 600)
    code = normalize_code(body.code)
    if not re.fullmatch(r'[0-9A-F]{16}', code):
        raise HTTPException(400, 'Invalid or expired pairing code.')
    row = (await db.execute(select(TallyPairing).where(
        TallyPairing.code_hash == code_hash(code)).with_for_update())).scalar_one_or_none()
    now = datetime.utcnow()
    if not row or row.revoked_at or row.redeemed_at or row.expires_at <= now:
        raise HTTPException(400, 'Invalid or expired pairing code.')
    creator = (await db.execute(select(User).where(User.id == row.created_by,
        User.tenant_id == row.tenant_id))).scalar_one_or_none()
    if not creator or creator.role != 'ca_admin' or not creator.is_active:
        raise HTTPException(403, 'The pairing administrator is no longer available.')
    require_active(await subscription(db, row.tenant_id))
    connector = TallyConnector(tenant_id=row.tenant_id, name=row.name,
        api_key='cb_' + secrets.token_hex(24), status='offline')
    db.add(connector)
    await db.flush()
    row.redeemed_at, row.connector_id = now, connector.id
    await db.commit()
    return {'api_key': connector.api_key, 'name': connector.name}
