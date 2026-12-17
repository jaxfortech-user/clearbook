from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from pydantic import BaseModel
from typing import Optional
import uuid
from datetime import datetime

from app.core.database import get_db
from app.core.deps import get_current_user
from app.models.client import Client
from sqlalchemy.exc import IntegrityError
from app.models.ledger import Ledger

router = APIRouter()


class LedgerCreate(BaseModel):
    name: str
    tally_name: str
    group: Optional[str] = None
    description: Optional[str] = None


class LedgerUpdate(BaseModel):
    name: Optional[str] = None
    tally_name: Optional[str] = None
    group: Optional[str] = None
    description: Optional[str] = None
    is_active: Optional[bool] = None


def _to_dict(l: Ledger):
    return {
        "id": l.id,
        "client_id": l.client_id,
        "name": l.name,
        "tally_name": l.tally_name,
        "group": l.group,
        "description": l.description,
        "is_active": l.is_active,
        "created_at": l.created_at.isoformat() if l.created_at else None,
    }


async def owner(db, user, client_id):
    q = select(Client).where(Client.id == client_id, Client.is_active.is_(True))
    if user.role != "super_admin":
        q = q.where(Client.tenant_id == user.tenant_id)
    client = (await db.execute(q)).scalar_one_or_none()
    if not client:
        raise HTTPException(404, "Client not found")
    return client


async def save(db):
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "An active ledger with this Tally name already exists for this client")


@router.get("/")
async def list_ledgers(
    client_id: str,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    client = await owner(db, user, client_id)
    q = select(Ledger).where(Ledger.is_active == True, Ledger.client_id == client.id,
                             Ledger.tenant_id == client.tenant_id)
    result = await db.execute(q.order_by(Ledger.name))
    return [_to_dict(l) for l in result.scalars().all()]


@router.post("/", status_code=201)
async def create_ledger(
    req: LedgerCreate,
    client_id: str,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    client = await owner(db, user, client_id)
    ledger = Ledger(
        id=str(uuid.uuid4()),
        tenant_id=client.tenant_id, client_id=client.id,
        name=req.name,
        tally_name=req.tally_name,
        group=req.group,
        description=req.description,
    )
    db.add(ledger)
    await save(db)
    await db.refresh(ledger)
    return _to_dict(ledger)


@router.patch("/{ledger_id}")
async def update_ledger(
    ledger_id: str,
    req: LedgerUpdate,
    client_id: str,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    client = await owner(db, user, client_id)
    result = await db.execute(select(Ledger).filter(Ledger.id == ledger_id, Ledger.client_id == client.id,
                                                    Ledger.tenant_id == client.tenant_id))
    ledger = result.scalar_one_or_none()
    if not ledger:
        raise HTTPException(404, "Ledger not found")
    for field, val in req.model_dump(exclude_none=True).items():
        setattr(ledger, field, val)
    ledger.updated_at = datetime.utcnow()
    await save(db)
    return _to_dict(ledger)


@router.delete("/{ledger_id}", status_code=204)
async def delete_ledger(
    ledger_id: str,
    client_id: str,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    client = await owner(db, user, client_id)
    result = await db.execute(select(Ledger).filter(Ledger.id == ledger_id, Ledger.client_id == client.id,
                                                    Ledger.tenant_id == client.tenant_id))
    ledger = result.scalar_one_or_none()
    if not ledger:
        raise HTTPException(404, "Ledger not found")
    ledger.is_active = False
    ledger.updated_at = datetime.utcnow()
    await save(db)
