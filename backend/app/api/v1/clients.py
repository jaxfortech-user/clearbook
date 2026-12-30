from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from typing import List, Optional
import uuid
from datetime import datetime, date

from app.core.database import get_db
from app.core.deps import get_current_user, tenant_filter
from pydantic import BaseModel
from app.models.client import Client
from app.models.company_erasure import CompanyErasure
from app.models.user import User
from app.schemas.client import ClientCreate, ClientUpdate

from app.core.tally_access import tally_access
from app.services import company_lifecycle as lifecycle

router = APIRouter(dependencies=[Depends(tally_access)], prefix="/clients", tags=["Clients"])


def _client_to_dict(c: Client) -> dict:
    return {
        "id": c.id,
        "name": c.name,
        "trade_name": c.trade_name,
        "trn": c.trn or "",
        "email": c.email,
        "phone": c.phone,
        "address": c.address,
        "entity_type": c.entity_type,
        "type": c.entity_type or "—",
        "industry": c.industry,
        "contact_name": c.contact_name,
        "contact_email": c.contact_email,
        "contact_phone": c.contact_phone,
        "tally_host": c.tally_host,
        "tally_port": c.tally_port,
        "tally_company": c.tally_company,
        "tally_edu_mode": c.tally_edu_mode,
        "tally_last_sync": c.tally_last_sync.isoformat() if c.tally_last_sync else None,
        "tally_connected": bool((c.tally_setup or {}).get("company_guid")),
        "tally_setup_status": (c.tally_setup or {}).get("status", "not_verified"),
        "opening_balances_posted_at": c.opening_balances_posted_at.isoformat() if c.opening_balances_posted_at else None,
        "period_locked_until": c.period_locked_until.isoformat() if getattr(c, "period_locked_until", None) else None,
        "is_active": c.is_active,
        "is_test": bool(c.is_test),
        "status": "active" if c.is_active else "inactive",
        "docs": 0,
        "lastActivity": c.updated_at.strftime("%d %b %Y") if c.updated_at else "—",
        "created_at": c.created_at.isoformat() if c.created_at else None,
        "updated_at": c.updated_at.isoformat() if c.updated_at else None,
    }


@router.post("/", status_code=status.HTTP_201_CREATED)
async def create_client(
    payload: ClientCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    data = payload.model_dump(exclude={"type"})
    if payload.type and not payload.entity_type:
        data["entity_type"] = payload.type
    data.pop("type", None)

    tid = tenant_filter(user) or "system"
    from app.services.subscriptions import check_capacity
    await check_capacity(db, tid, Client)
    if await lifecycle.trn_in_use(db, tid, data.get("trn")):
        raise HTTPException(409, "A company with this TRN is already in your client list.")
    client = Client(id=str(uuid.uuid4()), tenant_id=tid, **{k: v for k, v in data.items() if v is not None})
    db.add(client)
    await db.flush()
    await db.refresh(client)
    return _client_to_dict(client)


@router.get("/")
async def list_clients(
    skip: int = 0,
    limit: int = 50,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    q = select(Client).where(Client.is_active == True, Client.parent_client_id.is_(None))
    tid = tenant_filter(user)
    if tid:
        q = q.where(Client.tenant_id == tid)
    result = await db.execute(q.offset(skip).limit(limit))
    return [_client_to_dict(c) for c in result.scalars().all()]


@router.get("/archived")
async def archived_clients(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    """Archived companies and past erasures, for the people who may restore or erase them."""
    if user.role != "ca_admin":
        raise HTTPException(403, "Only a CA admin can see archived companies.")
    rows = (await db.execute(select(Client).where(Client.tenant_id == user.tenant_id, Client.is_active.is_(False),
        Client.parent_client_id.is_(None)).order_by(Client.updated_at.desc()))).scalars().all()
    erased = (await db.execute(select(CompanyErasure).where(CompanyErasure.tenant_id == user.tenant_id)
        .order_by(CompanyErasure.created_at.desc()).limit(20))).scalars().all()
    return dict(companies=[await lifecycle.preview(db, row) for row in rows], erased=[lifecycle.erasure_view(r) for r in erased])


@router.post("/erasures/{erasure_id}/files")
async def retry_erased_files(erasure_id: str, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    record = (await db.execute(select(CompanyErasure).where(CompanyErasure.id == erasure_id,
        CompanyErasure.tenant_id == user.tenant_id).with_for_update())).scalar_one_or_none()
    if user.role != "ca_admin" or not record:
        raise HTTPException(404, "Erasure not found")
    return lifecycle.erasure_view(await lifecycle.remove_files(db, record))


class TypedName(BaseModel):
    name: str


@router.post("/{client_id}/archive")
async def archive_client(client_id: str, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    client = await lifecycle.archive(db, client_id, user)
    return {"message": f"{client.name} is archived. Nothing was deleted.", "id": client.id}


@router.post("/{client_id}/restore")
async def restore_client(client_id: str, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    client = await lifecycle.restore(db, client_id, user)
    return {"message": f"{client.name} is back in your client list.", "client": _client_to_dict(client)}


@router.post("/{client_id}/mark-test")
async def mark_test_client(client_id: str, body: TypedName, db: AsyncSession = Depends(get_db),
                           user: User = Depends(get_current_user)):
    client = await lifecycle.mark_test(db, client_id, body.name, user)
    return {"message": f"{client.name} is marked as a test company.", "id": client.id}


@router.post("/{client_id}/erase")
async def erase_client(client_id: str, body: TypedName, db: AsyncSession = Depends(get_db),
                       user: User = Depends(get_current_user)):
    return lifecycle.erasure_view(await lifecycle.erase(db, client_id, body.name, user))


@router.get("/{client_id}")
async def get_client(
    client_id: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    result = await db.execute(select(Client).where(Client.id == client_id))
    client = result.scalar_one_or_none()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    tid = tenant_filter(user)
    if tid and client.tenant_id != tid:
        raise HTTPException(status_code=403, detail="Access denied")
    return _client_to_dict(client)


@router.patch("/{client_id}")
@router.put("/{client_id}")
async def update_client(
    client_id: str,
    payload: ClientUpdate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    result = await db.execute(select(Client).where(Client.id == client_id))
    client = result.scalar_one_or_none()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    tid = tenant_filter(user)
    if tid and client.tenant_id != tid:
        raise HTTPException(status_code=403, detail="Access denied")

    update_data = payload.model_dump(exclude_unset=True, exclude={"type", "is_test"})
    if update_data.pop("is_active", None) not in (None, client.is_active):
        raise HTTPException(409, "Use Archive or Restore for this company.")
    if client.parent_client_id:
        raise HTTPException(409, "Edit company details on the shared company.")
    if ("trn" in update_data or "name" in update_data) and (await db.execute(
        select(Client.id).where(Client.parent_client_id == client.id))).first():
        raise HTTPException(409, "Company identity is retained while shared Tally workspaces exist.")
    if payload.type and not payload.entity_type:
        update_data["entity_type"] = payload.type
    update_data.pop("type", None)

    if client.is_active and await lifecycle.trn_in_use(db, client.tenant_id, update_data.get("trn"), client.id):
        raise HTTPException(409, "A company with this TRN is already in your client list.")
    for key, value in update_data.items():
        setattr(client, key, value)
    client.updated_at = datetime.utcnow()
    await db.flush()
    await db.refresh(client)
    return _client_to_dict(client)


@router.put("/{client_id}/tally-mapping")
async def update_tally_mapping(
    client_id: str,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    result = await db.execute(select(Client).where(Client.id == client_id))
    client = result.scalar_one_or_none()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")

    from app.api.v1.tally import TallySettingsUpdate, update_tally_settings
    allowed = {key: value for key, value in payload.items() if key in ("tally_host", "tally_port", "tally_company", "connector_id")}
    await update_tally_settings(client.id, TallySettingsUpdate(**allowed), db)
    return _client_to_dict(client)


@router.delete("/{client_id}")
async def delete_client(
    client_id: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Older screens call this. It archives, and never erases."""
    client = await lifecycle.archive(db, client_id, user)
    return {"message": "Client archived; accounting records and evidence retained", "id": client.id, "retained": True}


@router.post("/{client_id}/period-lock")
async def set_period_lock(
    client_id: str,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Lock or unlock the accounting period. locked_until=null removes the lock."""
    result = await db.execute(select(Client).where(Client.id == client_id))
    client = result.scalar_one_or_none()
    if not client:
        raise HTTPException(404, "Client not found")
    locked_until_raw = payload.get("locked_until")
    if locked_until_raw:
        try:
            client.period_locked_until = date.fromisoformat(locked_until_raw)
        except ValueError:
            raise HTTPException(400, "locked_until must be YYYY-MM-DD")
    else:
        client.period_locked_until = None
    client.updated_at = datetime.utcnow()
    await db.commit()
    return {
        "client_id": client_id,
        "period_locked_until": client.period_locked_until.isoformat() if client.period_locked_until else None,
        "message": f"Period locked until {client.period_locked_until}" if client.period_locked_until else "Period lock removed",
    }


@router.post("/{client_id}/test-tally-connection")
async def test_tally_connection(client_id: str, db: AsyncSession = Depends(get_db)):
    from app.api.v1.tally import test_tally_connection as verify_company
    return await verify_company(client_id, db)
