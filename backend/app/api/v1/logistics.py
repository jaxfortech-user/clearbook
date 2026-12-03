"""Memo-only delivery note, purchase order and GRN matching records."""
import uuid
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.deps import get_current_user, tenant_filter
from app.models.logistics import LogisticsRecord
from app.models.voucher import Voucher
from app.models.client import Client

router = APIRouter()
RECORD_TYPES = {"purchase_order", "delivery_note", "grn"}


class LogisticsItem(BaseModel):
    item_name: str = Field(min_length=1, max_length=255)
    quantity: float = Field(gt=0)
    unit: str = Field(min_length=1, max_length=32)


class LogisticsCreate(BaseModel):
    client_id: str
    record_type: str
    record_number: str = Field(min_length=1, max_length=120)
    record_date: date
    invoice_voucher_id: Optional[str] = None
    linked_record_id: Optional[str] = None
    document_id: Optional[str] = None
    items: list[LogisticsItem]
    notes: Optional[str] = None


def _key(name: str, unit: str) -> tuple[str, str]:
    return (" ".join(name.casefold().split()), unit.casefold().strip())


def _item_totals(items: list[dict]) -> dict[tuple[str, str], float]:
    totals: dict[tuple[str, str], float] = {}
    for item in items or []:
        name = str(item.get("item_name") or item.get("name") or item.get("description") or "").strip()
        unit = str(item.get("unit") or item.get("per") or "Nos").strip()
        if not name:
            continue
        totals[_key(name, unit)] = totals.get(_key(name, unit), 0) + float(item.get("quantity") or item.get("qty") or 0)
    return totals


async def _record(db: AsyncSession, record_id: str, tenant_id: str) -> LogisticsRecord:
    record = (await db.execute(select(LogisticsRecord).where(
        LogisticsRecord.id == record_id,
        LogisticsRecord.tenant_id == tenant_id,
    ))).scalar_one_or_none()
    if not record:
        raise HTTPException(404, "Logistics record not found")
    return record


@router.post("/")
async def create_logistics_record(
    body: LogisticsCreate,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    tenant_id = tenant_filter(user) or str(user.tenant_id or "")
    client = (await db.execute(select(Client).where(
        Client.id == body.client_id,
        Client.tenant_id == tenant_id if user.role != "super_admin" else True,
    ))).scalar_one_or_none()
    if not client:
        raise HTTPException(404, "Client not found")
    tenant_id = str(client.tenant_id)
    record_type = body.record_type.strip().lower()
    if record_type not in RECORD_TYPES:
        raise HTTPException(400, "record_type must be purchase_order, delivery_note or grn")
    invoice = None
    linked = None
    if record_type == "delivery_note":
        if not body.invoice_voucher_id:
            raise HTTPException(400, "A delivery note must link to its sales invoice")
        invoice = (await db.execute(select(Voucher).where(
            Voucher.id == body.invoice_voucher_id,
            Voucher.client_id == body.client_id,
            Voucher.tenant_id == tenant_id,
        ))).scalar_one_or_none()
        if not invoice or (invoice.voucher_type or "").lower() not in {"sales", "sales_invoice"}:
            raise HTTPException(400, "Choose a sales invoice belonging to this client")
    elif record_type == "grn":
        if not body.invoice_voucher_id or not body.linked_record_id:
            raise HTTPException(400, "A GRN must link to both a purchase order and purchase invoice")
        invoice = (await db.execute(select(Voucher).where(
            Voucher.id == body.invoice_voucher_id,
            Voucher.client_id == body.client_id,
            Voucher.tenant_id == tenant_id,
        ))).scalar_one_or_none()
        linked = await _record(db, body.linked_record_id, tenant_id)
        if not invoice or (invoice.voucher_type or "").lower() not in {"purchase", "purchase_invoice"}:
            raise HTTPException(400, "Choose a purchase invoice belonging to this client")
        if linked.record_type != "purchase_order" or linked.client_id != body.client_id:
            raise HTTPException(400, "The linked record must be this client's purchase order")

    items = [item.model_dump() for item in body.items]
    if not items:
        raise HTTPException(400, "Add at least one item and quantity")
    record = LogisticsRecord(
        id=str(uuid.uuid4()), tenant_id=tenant_id, client_id=body.client_id,
        document_id=body.document_id, record_type=record_type,
        record_number=body.record_number.strip(), record_date=body.record_date,
        invoice_voucher_id=body.invoice_voucher_id, linked_record_id=body.linked_record_id,
        items=items, notes=body.notes,
        created_by=user.email,
    )
    db.add(record)
    await db.flush()
    match = await _match_result(db, invoice, linked, record) if invoice else None
    if match and any(row["received_or_delivered_qty"] - row["invoiced_qty"] > 0.0001 for row in match["items"]):
        raise HTTPException(422, "The cumulative delivery or receipt quantity exceeds the invoice quantity. Correct the quantities before saving.")
    if match and match.get("purchase_order_quantities_match") is False:
        po_items = _item_totals(linked.items or [])
        grns = (await db.execute(select(LogisticsRecord).where(
            LogisticsRecord.linked_record_id == linked.id,
            LogisticsRecord.record_type == "grn",
            LogisticsRecord.tenant_id == tenant_id,
        ))).scalars().all()
        received: dict[tuple[str, str], float] = {}
        for grn in grns:
            for key, quantity in _item_totals(grn.items or []).items():
                received[key] = received.get(key, 0) + quantity
        if any(received.get(key, 0) > po_items.get(key, 0) + 0.0001 for key in set(received) | set(po_items)):
            raise HTTPException(422, "GRN quantities exceed the linked purchase order quantities.")
    await db.commit()
    return {"record": _out(record), "match": match, "accounting_posted": False}


@router.get("/")
async def list_logistics_records(
    client_id: str,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    q = select(LogisticsRecord).where(LogisticsRecord.client_id == client_id)
    tid = tenant_filter(user)
    if tid:
        q = q.where(LogisticsRecord.tenant_id == tid)
    rows = (await db.execute(q.order_by(LogisticsRecord.record_date))).scalars().all()
    return [_out(row) for row in rows]


@router.get("/invoice/{invoice_voucher_id}/match")
async def logistics_invoice_match(
    invoice_voucher_id: str,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    tid = tenant_filter(user)
    invoice = (await db.execute(select(Voucher).where(
        Voucher.id == invoice_voucher_id,
        Voucher.tenant_id == tid if tid else True,
    ))).scalar_one_or_none()
    if not invoice:
        raise HTTPException(404, "Invoice not found")
    records = (await db.execute(select(LogisticsRecord).where(
        LogisticsRecord.invoice_voucher_id == invoice.id,
        LogisticsRecord.tenant_id == invoice.tenant_id,
        LogisticsRecord.record_type.in_(["delivery_note", "grn"]),
    ))).scalars().all()
    return await _match_result(db, invoice, None, None, records)


async def _match_result(db, invoice, linked, current, records=None):
    records = records or (await db.execute(select(LogisticsRecord).where(
        LogisticsRecord.invoice_voucher_id == invoice.id,
        LogisticsRecord.tenant_id == invoice.tenant_id,
        LogisticsRecord.record_type == ("delivery_note" if (invoice.voucher_type or "").lower() in {"sales", "sales_invoice"} else "grn"),
        LogisticsRecord.id != (current.id if current else ""),
    ))).scalars().all()
    expected_items = invoice.stock_items or invoice.line_items or []
    expected = _item_totals(expected_items)
    actual: dict[tuple[str, str], float] = {}
    for record in records:
        for key, quantity in _item_totals(record.items).items():
            actual[key] = actual.get(key, 0) + quantity
    if current:
        for key, quantity in _item_totals(current.items).items():
            actual[key] = actual.get(key, 0) + quantity
    details = []
    for key in sorted(set(expected) | set(actual)):
        expected_qty = expected.get(key, 0)
        actual_qty = actual.get(key, 0)
        details.append({"item": key[0], "unit": key[1], "invoiced_qty": expected_qty,
                        "received_or_delivered_qty": actual_qty, "variance": round(actual_qty - expected_qty, 4)})
    po_match = None
    if linked and linked.record_type == "purchase_order":
        po_records = (await db.execute(select(LogisticsRecord).where(
            LogisticsRecord.linked_record_id == linked.id,
            LogisticsRecord.record_type == "grn",
            LogisticsRecord.tenant_id == invoice.tenant_id,
            LogisticsRecord.id != (current.id if current else ""),
        ))).scalars().all()
        po_actual: dict[tuple[str, str], float] = {}
        for row in po_records + ([current] if current else []):
            for key, qty in _item_totals(row.items).items():
                po_actual[key] = po_actual.get(key, 0) + qty
        po_expected = _item_totals(linked.items or [])
        po_match = bool(po_expected) and all(
            abs(po_actual.get(key, 0) - po_expected.get(key, 0)) < 0.0001
            for key in set(po_actual) | set(po_expected)
        )
    return {
        "invoice_voucher_id": invoice.id,
        "invoice_reference": invoice.bill_ref or invoice.voucher_number,
        "records": [_out(row) for row in records] + ([_out(current)] if current else []),
        "items": details,
        "quantities_match": bool(expected) and all(abs(row["variance"]) < 0.0001 for row in details),
        "purchase_order_quantities_match": po_match,
        "accounting_posted": False,
        "note": "GRNs and delivery notes are memo records; this comparison does not create inventory or accounting postings.",
    }


def _out(record: LogisticsRecord) -> dict:
    return {"id": record.id, "client_id": record.client_id, "record_type": record.record_type,
            "record_number": record.record_number, "record_date": record.record_date.isoformat(),
            "invoice_voucher_id": record.invoice_voucher_id, "linked_record_id": record.linked_record_id,
            "items": record.items or [], "notes": record.notes}
