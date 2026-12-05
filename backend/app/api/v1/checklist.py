"""Compatibility API for the single client-period checklist.

Legacy checklist tables are retained as historical evidence, never reset or used
as a second source of close status. All mutations use the period controls.
"""
from datetime import date
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from app.core.database import get_db
from app.core.deps import get_current_user, tenant_filter
from app.models.client import Client
from app.models.client_period import ClientPeriod, ChecklistStatus
from app.api.v1.periods import update_checklist_item as update_period_item, ChecklistUpdate

router = APIRouter()

async def owned_period(client_id, period, db, user):
    query = select(Client).where(Client.id == client_id)
    if tenant_filter(user):
        query = query.where(Client.tenant_id == tenant_filter(user))
    client = (await db.execute(query)).scalar_one_or_none()
    if client is None:
        raise HTTPException(404, "Client not found")
    try:
        start = date.fromisoformat((period or date.today().strftime("%Y-%m")) + "-01")
    except ValueError:
        raise HTTPException(422, "Period must use YYYY-MM")
    record = (await db.execute(select(ClientPeriod).where(
        ClientPeriod.client_id == client_id, ClientPeriod.tenant_id == client.tenant_id,
        ClientPeriod.period_start == start,
    ).options(selectinload(ClientPeriod.checklist_items), selectinload(ClientPeriod.vat_return)))).scalar_one_or_none()
    if record is None:
        raise HTTPException(409, "Open this accounting period in Clients > company > Periods first. Both screens use that same checklist.")
    return record

def serialize(record):
    states = {ChecklistStatus.COMPLETE: "complete", ChecklistStatus.NOT_APPLICABLE: "na"}
    items = [{"id": i.id, "item_key": i.item_key, "label": i.title,
        "task": i.title, "category": i.phase.value.replace("_", " ").title(),
        "description": i.description, "priority": "high" if i.item_key == "ca_signoff" else "medium",
        "position": i.step_number, "status": states.get(i.status, "pending"),
        "completed_by": i.completed_by, "completed_at": i.completed_at.isoformat() if i.completed_at else None,
        "notes": i.notes} for i in record.checklist_items]
    complete = sum(i["status"] in ("complete", "na") for i in items)
    return {"id": record.id, "client_id": record.client_id, "checklist_type": "month_end",
        "period_start": str(record.period_start), "period_end": str(record.period_end),
        "period_status": record.status.value, "items": items,
        "summary": {"total": len(items), "complete": complete, "pending": len(items)-complete}}

@router.get("/{client_id}")
async def get_checklist(client_id: str, period: str | None = Query(None),
                        db=Depends(get_db), user=Depends(get_current_user)):
    return serialize(await owned_period(client_id, period, db, user))

class UpdateItemPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["pending", "complete", "na"]
    notes: str | None = None

@router.put("/{client_id}/{item_id}")
async def update_checklist_item(client_id: str, item_id: str, payload: UpdateItemPayload,
                               period: str | None = Query(None), db=Depends(get_db), user=Depends(get_current_user)):
    record = await owned_period(client_id, period, db, user)
    item = next((i for i in record.checklist_items if i.id == item_id), None)
    if item is None:
        raise HTTPException(404, "Checklist item not found in this client and period")
    status = {"pending": ChecklistStatus.PENDING, "complete": ChecklistStatus.COMPLETE, "na": ChecklistStatus.NOT_APPLICABLE}[payload.status]
    await update_period_item(record.id, item.item_key, ChecklistUpdate(status=status, notes=payload.notes), db, user)
    return serialize(record)

@router.post("/{client_id}/reset")
async def reset_checklist(client_id: str, period: str | None = Query(None),
                          db=Depends(get_db), user=Depends(get_current_user)):
    await owned_period(client_id, period, db, user)
    raise HTTPException(409, "Checklist evidence cannot be deleted by resetting. Update individual steps in the open accounting period.")
