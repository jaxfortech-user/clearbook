"""Manage independently verified Tally PCs for one shared company."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from app.core.database import get_db
from app.core.deps import get_current_user
from app.core.tally_tunnel import tunnel_manager
from app.models.client import Client
from app.models.tally_connector import TallyConnector
from app.services.tally_workspaces import sync_sources
from app.services.linked_tally import TallyGateway, inventory_key
from app.services.audit_service import log
from datetime import date, datetime

router = APIRouter()


class WorkspaceCreate(BaseModel):
    connector_id: str = Field(min_length=1, max_length=36)
    tally_company: str = Field(min_length=1, max_length=255)


async def root_company(db, user, client_id, lock=False):
    if not user.tenant_id:
        raise HTTPException(403, 'Use an account in the company’s firm')
    q = select(Client).where(Client.id == client_id, Client.tenant_id == user.tenant_id,
                             Client.parent_client_id.is_(None), Client.is_active.is_(True))
    root = (await db.execute(q.with_for_update() if lock else q)).scalar_one_or_none()
    if not root:
        raise HTTPException(404, 'Company not found')
    return root


def describe(client, connector, primary=False):
    return {'id': client.id, 'primary': primary, 'connector_id': client.connector_id,
            'pc_name': connector.name if connector else ('Existing connection' if primary else 'Unknown PC'),
            'tally_company': client.tally_company, 'verified': bool((client.tally_setup or {}).get('company_guid')),
            'online': bool(connector and tunnel_manager.is_connected(connector.id)
                           and tunnel_manager.tally_alive(connector.id))}


@router.get('/{client_id}/tally-workspaces')
async def list_workspaces(client_id: str, db=Depends(get_db), user=Depends(get_current_user)):
    root = await root_company(db, user, client_id)
    children = (await db.execute(select(Client).where(Client.tenant_id == root.tenant_id,
        Client.parent_client_id == root.id, Client.is_active.is_(True)))).scalars().all()
    pcs = (await db.execute(select(TallyConnector).where(
        TallyConnector.tenant_id == root.tenant_id))).scalars().all()
    by_id = {pc.id: pc for pc in pcs}
    return [describe(c, by_id.get(c.connector_id), c.id == root.id) for c in [root, *children]]


@router.post('/{client_id}/tally-workspaces', status_code=201)
async def create_workspace(client_id: str, body: WorkspaceCreate, db=Depends(get_db), user=Depends(get_current_user)):
    if user.role not in ('ca_admin', 'super_admin'):
        raise HTTPException(403, 'An administrator must connect a Tally PC')
    root = await root_company(db, user, client_id, lock=True)
    if not root.connector_id:
        raise HTTPException(409, 'Assign the existing company connection to its PC before adding another')
    if not (root.tally_setup or {}).get('company_guid'):
        raise HTTPException(409, 'Verify the primary Tally company before adding another PC')
    allowed_names = {inventory_key(n) for n in (root.name, root.trade_name, root.tally_company) if n}
    if inventory_key(body.tally_company.strip()) not in allowed_names:
        raise HTTPException(409, 'Use the same company name as the shared company or its primary Tally connection')
    pc = (await db.execute(select(TallyConnector).where(TallyConnector.id == body.connector_id,
        TallyConnector.tenant_id == root.tenant_id))).scalar_one_or_none()
    if not pc:
        raise HTTPException(404, 'Tally PC not found in this firm')
    existing = (await db.execute(select(Client.id).where(Client.tenant_id == root.tenant_id,
        Client.connector_id == pc.id, (Client.id == root.id) | (Client.parent_client_id == root.id)))).first()
    if existing:
        raise HTTPException(409, 'This company already has a workspace on that PC')
    if not tunnel_manager.is_connected(pc.id) or not tunnel_manager.tally_alive(pc.id):
        raise HTTPException(409, 'Connect the selected Tally PC first')
    workspace = Client(tenant_id=root.tenant_id, parent_client_id=root.id, name=root.name,
        trade_name=root.trade_name, trn=root.trn, address=root.address, entity_type=root.entity_type,
        industry=root.industry, connector_id=pc.id, tally_company=body.tally_company.strip(),
        tally_host='localhost', tally_port=9000, tally_connector_status='connected',
        period_locked_until=root.period_locked_until)
    db.add(workspace)
    await db.flush()
    # Read the named company on the selected PC before saving its identity.
    catalog = await TallyGateway(workspace, workspace.tally_company, date.today(), date.today()).inventory_masters()
    from app.services.master_catalog import read_chart, build_setup
    await read_chart(workspace, catalog, optional=True)
    workspace.tally_setup = build_setup(workspace, catalog)
    workspace.tally_last_sync = datetime.utcnow()
    from app.services.master_workflow import after_connection
    await after_connection(db,workspace,user)
    sync = await sync_sources(db, root, workspace)
    await log(db, 'client', workspace.id, 'tally_workspace_created', client_id=root.id,
        tenant_id=root.tenant_id, actor=user.email,
        details={'connector_id': pc.id, 'company_guid': catalog['company_guid']})
    await db.commit()
    return {'workspace': describe(workspace, pc), 'sync': sync}


@router.post('/{client_id}/tally-workspaces/{workspace_id}/open')
async def open_workspace(client_id: str, workspace_id: str, db=Depends(get_db), user=Depends(get_current_user)):
    root = await root_company(db, user, client_id, lock=True)
    if workspace_id == root.id:
        return {'id': root.id, 'sync': None}
    workspace = (await db.execute(select(Client).where(Client.id == workspace_id,
        Client.tenant_id == root.tenant_id, Client.parent_client_id == root.id,
        Client.is_active.is_(True)))).scalar_one_or_none()
    if not workspace:
        raise HTTPException(404, 'Tally workspace not found')
    result = await sync_sources(db, root, workspace)
    await db.commit()
    return {'id': workspace.id, 'sync': result}
