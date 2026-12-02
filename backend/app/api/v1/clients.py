from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, delete
from typing import List, Optional
import uuid
from datetime import datetime, date

from app.core.database import get_db
from app.core.deps import get_current_user, tenant_filter
from app.models.client import Client
from app.models.user import User
from app.schemas.client import ClientCreate, ClientUpdate

router = APIRouter(prefix="/clients", tags=["Clients"])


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
        "tally_connected": bool(c.tally_company),
        "opening_balances_posted_at": c.opening_balances_posted_at.isoformat() if c.opening_balances_posted_at else None,
        "period_locked_until": c.period_locked_until.isoformat() if getattr(c, "period_locked_until", None) else None,
        "is_active": c.is_active,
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
    q = select(Client).where(Client.is_active == True)
    tid = tenant_filter(user)
    if tid:
        q = q.where(Client.tenant_id == tid)
    result = await db.execute(q.offset(skip).limit(limit))
    return [_client_to_dict(c) for c in result.scalars().all()]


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

    update_data = payload.model_dump(exclude_unset=True, exclude={"type"})
    if payload.type and not payload.entity_type:
        update_data["entity_type"] = payload.type
    update_data.pop("type", None)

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

    for field in ("tally_host", "tally_port", "tally_company", "tally_edu_mode"):
        if field in payload:
            setattr(client, field, payload[field])
    client.updated_at = datetime.utcnow()
    await db.flush()
    await db.refresh(client)
    data = _client_to_dict(client)
    # Onboarding: push the standard masters to this company as soon as it is mapped.
    # A sync failure is reported in the response; it does not undo the mapping.
    if client.tally_company:
        from app.api.v1.tally_masters import push_standard_masters
        try:
            data["masters"] = await push_standard_masters(client_id=client.id, db=db, current_user=user)
        except Exception as exc:
            data["masters"] = {"error": str(exc)}
    return data


@router.delete("/{client_id}")
async def delete_client(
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

    from app.models.voucher import Voucher
    from app.models.document import Document

    # Collect S3 keys before deleting DB rows
    docs_result = await db.execute(
        select(Document.s3_key).where(Document.client_id == client_id)
    )
    s3_keys = [row[0] for row in docs_result.fetchall() if row[0]]

    # Delete DB records in FK order
    await db.execute(delete(Voucher).where(Voucher.client_id == client_id))
    await db.execute(delete(Document).where(Document.client_id == client_id))
    await db.execute(delete(Client).where(Client.id == client_id))
    await db.commit()

    # Delete S3 files (best-effort — DB already committed)
    if s3_keys:
        try:
            from app.services.s3_service import s3_client
            from app.core.config import settings
            # S3 delete_objects accepts up to 1000 keys per call
            for i in range(0, len(s3_keys), 1000):
                batch = [{"Key": k} for k in s3_keys[i:i + 1000]]
                s3_client.delete_objects(
                    Bucket=settings.S3_BUCKET_NAME,
                    Delete={"Objects": batch, "Quiet": True},
                )
        except Exception:
            pass  # S3 cleanup failure doesn't roll back the already-committed deletion

    return {"message": "Client and all related data deleted", "id": client_id, "files_deleted": len(s3_keys)}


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
    result = await db.execute(select(Client).where(Client.id == client_id))
    client = result.scalar_one_or_none()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    if not client.tally_company:
        raise HTTPException(status_code=400, detail="No Tally company mapped for this client")

    from app.api.v1.tally import route_tally_xml
    import xml.etree.ElementTree as ET
    xml = """<ENVELOPE><HEADER><TALLYREQUEST>Export Data</TALLYREQUEST></HEADER>
<BODY><EXPORTDATA><REQUESTDESC><REPORTNAME>List of Companies</REPORTNAME>
</REQUESTDESC></EXPORTDATA></BODY></ENVELOPE>"""
    try:
        response = await route_tally_xml(client, xml)
        root = ET.fromstring(response)
        companies = [c.text for c in root.iter("BASICCOMPANYNAME") if c.text]
        return {"connected": True, "company_list": companies}
    except Exception as e:
        return {"connected": False, "company_list": [], "error": str(e)}
