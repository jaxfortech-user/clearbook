"""One screen and one approval for a month."""
from fastapi import APIRouter, Depends, HTTPException
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError

from app.api.v1.accounting_review import company_for
from app.core.database import get_db
from app.core.deps import get_current_user
from app.services import month_close, month_guide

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


class AssetDecision(BaseModel):
    seen: datetime
    treatment: Literal["capitalize", "expense"]
    ledger: str = Field(min_length=1, max_length=255)
    reason: str = Field(min_length=3, max_length=1000)


class Place(BaseModel):
    godown: str = Field(min_length=1, max_length=255)
    batch: str = Field(min_length=1, max_length=255)


class ReturnDecision(BaseModel):
    seen: str = Field(max_length=40)
    moved: bool
    places: dict[str, Place] = Field(default_factory=dict, max_length=100)


async def continued(db, client, document_id, user):
    going = await month_close.continue_run(db, client, document_id, user.id)
    await saved(db)
    return {"message": "Saved. You already approved this entry with the month, so it posts next if its accounts are unchanged."
            if going else "Saved. The entry is being prepared for your approval."}


@router.post("/{client_id}/month/decisions/{document_id}/asset", status_code=202)
async def decide_asset(client_id: str, document_id: str, body: AssetDecision, db=Depends(get_db), user=Depends(get_current_user)):
    from sqlalchemy import select
    from app.api.v1.documents import AccountingReviewRequest, review_accounting_terms
    from app.models.document import Document
    client = await administrator(db, user, client_id)
    doc = (await db.execute(select(Document).where(Document.id == document_id, Document.client_id == client.id,
                                                   Document.tenant_id == client.tenant_id))).scalar_one_or_none()
    if not doc:
        raise HTTPException(404, "Document not found")
    # The same review as the full form, so every ledger, period and source check still applies.
    terms = {**((doc.accounting_review or {}).get("terms") or {}), "asset_treatment": body.treatment,
             "asset_basis": body.reason.strip(), "reviewed_expense_ledger": body.ledger}
    await review_accounting_terms(document_id, AccountingReviewRequest(
        expected_updated_at=body.seen, reviewed=True, terms=terms), db, user)
    return await continued(db, client, document_id, user)


@router.post("/{client_id}/month/decisions/{document_id}/return", status_code=202)
async def decide_return(client_id: str, document_id: str, body: ReturnDecision, db=Depends(get_db), user=Depends(get_current_user)):
    client = await administrator(db, user, client_id)
    await month_close.save_return(db, client, document_id, body.seen, body.moved,
                                  {k: p.model_dump() for k, p in body.places.items()}, user)
    await saved(db)
    return await continued(db, client, document_id, user)


class MonthAnswer(BaseModel):
    key: str = Field(min_length=1, max_length=80)
    value: str | None = Field(default=None, max_length=20)


class MonthQuestion(BaseModel):
    text: str = Field(min_length=1, max_length=800)


class HandOver(BaseModel):
    done: bool


async def noted(db):
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "Someone else just saved this. Refresh to see it.") from exc


def written(text):
    if not text.strip():
        raise HTTPException(422, "Write a short note first.")
    return text.strip()


@router.get("/{client_id}/month/{month}/documents")
async def month_documents(client_id: str, month: str, db=Depends(get_db), user=Depends(get_current_user)):
    return await month_guide.documents(db, await company_for(db, user, client_id), month)


@router.post("/{client_id}/month/{month}/documents/answer")
async def answer_check(client_id: str, month: str, body: MonthAnswer, db=Depends(get_db), user=Depends(get_current_user)):
    client = await company_for(db, user, client_id)
    try:
        await month_guide.answer(db, client, month, body.key, body.value, user)
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "Someone else just saved this. Refresh to see it.") from exc
    await noted(db)
    return {"message": "Saved." if body.value else "Answer removed."}


@router.post("/{client_id}/month/{month}/questions/{document_id}")
async def ask_ca(client_id: str, month: str, document_id: str, body: MonthQuestion, db=Depends(get_db), user=Depends(get_current_user)):
    await month_guide.question(db, await company_for(db, user, client_id), month, document_id, written(body.text), user)
    await noted(db)
    return {"message": "Sent to your CA. Carry on with the next question."}


@router.post("/{client_id}/month/{month}/questions/{document_id}/reply")
async def reply_to_question(client_id: str, month: str, document_id: str, body: MonthQuestion, db=Depends(get_db), user=Depends(get_current_user)):
    await month_guide.reply(db, await administrator(db, user, client_id), month, document_id, written(body.text), user)
    await noted(db)
    return {"message": "Your reply is saved. The document still waits for its check to pass."}


@router.post("/{client_id}/month/{month}/hand-over")
async def hand_over(client_id: str, month: str, body: HandOver, db=Depends(get_db), user=Depends(get_current_user)):
    await month_guide.hand_over(db, await company_for(db, user, client_id), month, body.done, user)
    await noted(db)
    return {"message": "Your CA will see that this month is ready." if body.done else "Taken back. Tell your CA again when it is ready."}
