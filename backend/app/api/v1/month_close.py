"""One screen and one approval for a month."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError

from app.api.v1.accounting_review import company_for
from app.core.database import get_db
from app.core.deps import get_current_user
from app.services import month_close

router = APIRouter()


class MonthApproval(BaseModel):
    reviewed: bool
    version: str = Field(min_length=64, max_length=64)


async def administrator(db, user, client_id):
    if user.role not in ("ca_admin", "super_admin"):
        raise HTTPException(403, "Only an authorised administrator can approve and post.")
    return await company_for(db, user, client_id)


async def saved(db):
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "Another approval for this month was just saved. Refresh to see it.") from exc


@router.get("/{client_id}/month")
async def month_view(client_id: str, month: str | None = None, db=Depends(get_db), user=Depends(get_current_user)):
    return await month_close.view(db, await company_for(db, user, client_id), month)


@router.post("/{client_id}/month/{month}/approve", status_code=202)
async def approve_month(client_id: str, month: str, body: MonthApproval, db=Depends(get_db), user=Depends(get_current_user)):
    client = await administrator(db, user, client_id)
    if not body.reviewed:
        raise HTTPException(422, "Confirm that you reviewed the summary and the exceptions.")
    try:
        await month_close.approve_month(db, client, month, body.version, user)
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "Another approval for this month was just saved. Refresh to see it.") from exc
    await saved(db)
    return {"message": "Approved. Entries post in order, and you can close this page."}


@router.post("/{client_id}/month/{month}/resume", status_code=202)
async def resume_month(client_id: str, month: str, db=Depends(get_db), user=Depends(get_current_user)):
    client = await administrator(db, user, client_id)
    try:
        await month_close.resume_month(db, client, month, user)
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "Another approval for this month was just saved. Refresh to see it.") from exc
    await saved(db)
    return {"message": "Resuming. Each entry is checked in Tally before anything is written."}


@router.post("/{client_id}/month/{month}/stop")
async def stop_month(client_id: str, month: str, db=Depends(get_db), user=Depends(get_current_user)):
    client = await administrator(db, user, client_id)
    await month_close.stop_month(db, client, month, user)
    await saved(db)
    return {"message": "Stopped. An entry already being sent to Tally will finish."}
