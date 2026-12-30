"""
Voucher approval workflow endpoints â€” fully async.
Status flow: draft â†’ pending_approval â†’ approved â†’ synced_to_tally | rejected

Phase 1 MVP additions:
  - Audit logging on every status change
  - Tally read-back verification after posting
  - Duplicate invoice detection before voucher creation from a document
"""
import copy
import logging
import json
import math
from decimal import Decimal
import uuid
from datetime import datetime, date, timedelta
from typing import Optional, List, Literal
from fastapi import APIRouter, HTTPException, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, update, or_

from app.core.database import get_db
from app.core.deps import get_current_user, tenant_filter
from app.models.voucher import Voucher
from app.models.client import Client
from app.models.document import Document
from app.models.user import User
from app.services.audit_service import log as audit_log
from app.services.trading_details import TradingDetails, StockLine, DeliveryNote, normalize_delivery_notes, normalize_receipt_notes, normalize_stock_items, validate_note_direction, linked_note_plan

logger = logging.getLogger(__name__)
POSTING_STALE_AFTER = timedelta(minutes=5)

router = APIRouter(dependencies=[Depends(get_current_user)])

VOIDED_BEFORE_TALLY_REASON = "Voided before Tally posting by user request."

import re


def _retag_voucher(xml: str, voucher_id: str, repost: bool) -> str:
    """Stamp the Tally voucher with its Clearbook id (REMOTEID). Alter on re-post, Create on first post."""
    action = "Alter" if repost else "Create"

    def fix(m):
        tag = re.sub(r'\sACTION="[^"]*"', "", m.group(0))
        tag = re.sub(r'\sREMOTEID="[^"]*"', "", tag)
        return tag.replace("<VOUCHER", f'<VOUCHER REMOTEID="{voucher_id}" ACTION="{action}"', 1)

    new, n = re.subn(r"<VOUCHER\b[^>]*>", fix, xml, count=1)
    if n != 1:
        raise RuntimeError("Could not find the voucher tag in the Tally request")
    # REMOTEID alone is not retained as the native GUID on all Tally versions.
    # Supply both identities so subsequent exports can identify this voucher.
    from xml.etree import ElementTree as ET
    root = ET.fromstring(new)
    node = root.find(".//VOUCHER")
    if node is None:
        raise RuntimeError("Could not find the voucher in the Tally request")
    guid = node.find("GUID")
    if guid is None:
        guid = ET.SubElement(node, "GUID")
    guid.text = voucher_id
    return ET.tostring(root, encoding="unicode")


# -- Schemas -----------------------------------------------------------------

class VoucherEntrySchema(BaseModel):
    ledger_name: str
    is_debit: bool
    vat_amount: Optional[float] = 0.0
    bill_ref: Optional[str] = None
    bill_type: Literal['New Ref','Agst Ref','Advance','On Account'] | None = None
    line_narration: Optional[str] = None
    amount: float
    notes: Optional[str] = None
    cost_centre: Optional[str] = None


class VoucherCreateRequest(BaseModel):
    client_id: str
    document_id: Optional[str] = None
    voucher_type: str
    voucher_date: Optional[str] = None
    party_name: Optional[str] = None
    narration: Optional[str] = None
    amount: float
    tax_amount: float = 0.0
    currency: str = "AED"
    ledger_entries: Optional[List[VoucherEntrySchema]] = None


class VoucherApproveRequest(BaseModel):
    entries: Optional[List[VoucherEntrySchema]] = None
    approved_by: Optional[str] = None
    post_to_tally: bool = False
    tally_company: Optional[str] = None
    tally_host: str = "localhost"
    tally_port: int = 9000


class VoucherRejectRequest(BaseModel):
    reason: str


# -- Endpoints ---------------------------------------------------------------

@router.get("/client/{client_id}")
async def list_vouchers_by_client(
    client_id: str,
    status: str = Query(None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    q = select(Voucher).filter(Voucher.client_id == client_id)
    tid = tenant_filter(user)
    if tid:
        q = q.filter(Voucher.tenant_id == tid)
    if status:
        q = q.filter(Voucher.status == status)
    q = q.order_by(Voucher.created_at.desc()).limit(100)
    result = await db.execute(q)
    return [_voucher_to_dict(v) for v in result.scalars().all()]


@router.get("/pending-approval")
async def pending_approval(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    q = select(Voucher).filter(Voucher.status == "pending_approval",
        Voucher.client_id.in_(select(Client.id).where(Client.parent_client_id.is_(None), Client.is_active.is_(True)))).order_by(Voucher.created_at.desc())
    tid = tenant_filter(user)
    if tid:
        q = q.filter(Voucher.tenant_id == tid)
    result = await db.execute(q)
    return [_voucher_to_dict(v) for v in result.scalars().all()]


@router.get("/")
async def list_vouchers(
    client_id: str = Query(None),
    status: str = Query(None),
    include_voided: bool = Query(False),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    q = select(Voucher)
    tid = tenant_filter(user)
    if tid:
        q = q.filter(Voucher.tenant_id == tid)
    if client_id:
        q = q.filter(Voucher.client_id == client_id)
    else:
        q = q.filter(Voucher.client_id.in_(select(Client.id).where(Client.parent_client_id.is_(None), Client.is_active.is_(True))))
    if status:
        q = q.filter(Voucher.status == status)
    if not include_voided:
        q = q.filter(or_(Voucher.rejection_reason.is_(None), Voucher.rejection_reason != VOIDED_BEFORE_TALLY_REASON))
    q = q.order_by(Voucher.created_at.desc()).limit(100)
    result = await db.execute(q)
    return [_voucher_to_dict(v) for v in result.scalars().all()]


@router.get("/{voucher_id}")
async def get_voucher(voucher_id: str, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    q = select(Voucher).filter(Voucher.id == voucher_id)
    tid = tenant_filter(user)
    if tid:
        q = q.filter(Voucher.tenant_id == tid)
    result = await db.execute(q)
    v = result.scalar_one_or_none()
    if not v:
        raise HTTPException(404, "Voucher not found")
    return _voucher_to_dict(v)


@router.get("/{voucher_id}/audit-log")
async def get_voucher_audit_log(voucher_id: str, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    voucher_query = select(Voucher).where(Voucher.id == voucher_id)
    tid = tenant_filter(user)
    if tid:
        voucher_query = voucher_query.where(Voucher.tenant_id == tid)
    if not (await db.execute(voucher_query)).scalar_one_or_none():
        raise HTTPException(404, "Voucher not found")
    from app.models.audit_log import AuditLog
    from sqlalchemy import select as sel
    q = sel(AuditLog).filter(AuditLog.entity_id == voucher_id).order_by(AuditLog.created_at.asc())
    if tid:
        q = q.filter(AuditLog.tenant_id == tid)
    result = await db.execute(q)
    return [
        {
            "id": a.id,
            "action": a.action,
            "actor": a.actor,
            "details": a.details,
            "created_at": a.created_at.isoformat() if a.created_at else None,
        }
        for a in result.scalars().all()
    ]


@router.post("/")
async def create_voucher(
    req: VoucherCreateRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    tid = tenant_filter(user)
    client_query = select(Client).where(Client.id == req.client_id)
    if tid:
        client_query = client_query.where(Client.tenant_id == tid)
    client = (await db.execute(client_query)).scalar_one_or_none()
    if not client:
        raise HTTPException(404, "Client not found")
    if req.document_id:
        document_query = select(Document).where(
            Document.id == req.document_id,
            Document.client_id == req.client_id,
        )
        if tid:
            document_query = document_query.where(Document.tenant_id == tid)
        if not (await db.execute(document_query)).scalar_one_or_none():
            raise HTTPException(404, "Source document not found for this client")
    parsed_date = (
        datetime.strptime(req.voucher_date, "%Y-%m-%d").date()
        if req.voucher_date
        else date.today()
    )
    auto_entries = (
        [e.model_dump() for e in req.ledger_entries]
        if req.ledger_entries
        else _auto_ledger_entries(req.voucher_type, req.party_name, req.amount)
    )

    tid = str(client.tenant_id)
    v = Voucher(
        id=str(uuid.uuid4()),
        tenant_id=tid,
        client_id=req.client_id,
        document_id=req.document_id,
        voucher_type=req.voucher_type,
        voucher_date=parsed_date,
        party_name=req.party_name,
        narration=req.narration,
        amount=req.amount,
        tax_amount=req.tax_amount,
        ledger_entries=auto_entries or None,
        created_by=getattr(user, "email", None) or getattr(user, "username", None),
        status="draft",
    )
    db.add(v)
    await audit_log(db, "voucher", v.id, "created", client_id=req.client_id,
                    details={"voucher_type": req.voucher_type, "amount": req.amount},
                    tenant_id=tid)
    await db.commit()
    await db.refresh(v)
    return _voucher_to_dict(v)


@router.post("/{voucher_id}/approve")
async def approve_voucher(
    voucher_id: str,
    req: VoucherApproveRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    response = await record_voucher_approval(voucher_id, req, db, current_user)
    await db.commit()
    return response


async def record_voucher_approval(voucher_id, req, db, current_user):
    """Caller commits the approval together with any dependent posting jobs."""
    if req.post_to_tally:
        raise HTTPException(422, "Approval and Tally posting are separate controlled steps. Approve the voucher first, then post it from the voucher screen.")
    result = await db.execute(select(Voucher).filter(Voucher.id == voucher_id).with_for_update())
    v = result.scalar_one_or_none()
    if not v:
        raise HTTPException(404, "Voucher not found")
    tid = tenant_filter(current_user)
    if tid and v.tenant_id != tid:
        raise HTTPException(404, "Voucher not found")
    if v.status != "pending_approval":
        raise HTTPException(400, f"Cannot approve a voucher with status '{v.status}'")

    # Single-CA firms may prepare and explicitly approve the same voucher.
    # Approval still requires an authorised CA and a recorded maker.
    approver = (current_user.email or current_user.id).strip()
    if current_user.role not in ("ca_admin", "super_admin"):
        raise HTTPException(403, "Only a CA admin or super admin can approve a voucher.")
    if not v.created_by:
        raise HTTPException(400, "Voucher has no recorded maker; assign a maker before approval.")
    self_approved = v.created_by.strip().casefold() in {
        approver.casefold(), str(current_user.id).strip().casefold()}

    # Period lock: block approvals for vouchers in a locked period
    client_query = select(Client).filter(Client.id == v.client_id)
    if tid:
        client_query = client_query.filter(Client.tenant_id == tid)
    _cl_check = (await db.execute(client_query.with_for_update())).scalar_one_or_none()
    if _cl_check and _cl_check.period_locked_until and v.voucher_date <= _cl_check.period_locked_until:
        raise HTTPException(400, f"The period up to {_cl_check.period_locked_until} is locked. No new approvals are allowed for that period.")

    _bank_msg = await _check_bank_statement_match(db, v)
    if _bank_msg:
        raise HTTPException(400, _bank_msg)
    _cn_msg = await _check_credit_note_reference(db, v)
    if _cn_msg:
        raise HTTPException(400, _cn_msg)

    approved = [e.model_dump() for e in req.entries] if req.entries else v.ledger_entries
    if (v.voucher_type or "").lower() in ("sales", "purchase", "credit note", "debit note"):
        from decimal import Decimal
        try:
            details = _trading_details(v)
            validate_note_direction(details, v.voucher_type)
            if details.logistics_mode == "linked_notes":
                from app.services.linked_tally import details_for
                details_for(v)
                if _cl_check and _cl_check.period_locked_until and any(n.date <= _cl_check.period_locked_until for n in details.delivery_notes + details.receipt_notes):
                    raise HTTPException(409, "A delivery/receipt date falls in a locked period")
            else:
                from app.api.v1.tally import _dispatch_payload
                _dispatch_payload([n.model_dump(mode="json") for n in details.delivery_notes], receipt_notes=[n.model_dump(mode="json") for n in details.receipt_notes])
        except ValueError as exc:
            raise HTTPException(422, f"Complete and save invoice details before approval: {exc}")
        if details.stock_items:
            subtotal = sum(s.amount for s in details.stock_items)
            if subtotal + Decimal(str(v.tax_amount or 0)) - Decimal(str(v.amount)) > Decimal("0.01"):
                raise HTTPException(422, "Stock total plus VAT cannot exceed the voucher total")
            expected = {}
            for s in details.stock_items:
                key = (s.ledger_name.casefold(), (s.cost_centre or "").casefold())
                expected[key] = expected.get(key, Decimal(0)) + s.amount
            debit = (v.voucher_type or "").lower() in ("purchase", "credit note")
            for (ledger, cc), total in expected.items():
                actual = sum(Decimal(str(e.get("amount") or 0)) for e in (approved or []) if str(e.get("ledger_name") or "").casefold() == ledger and str(e.get("cost_centre") or "").casefold() == cc and e.get("is_debit") == debit)
                if actual + Decimal("0.01") < total:
                    raise HTTPException(422, f"Item allocations for {ledger} / {cc or 'no cost centre'} do not match the financial ledger entries")
    # Refuse blank or zero rows, and unbalanced entries, before anything can reach Tally.
    from app.services.continuous_checks import journal
    try:
        if not isinstance(approved,list) or not all(isinstance(row,dict) for row in approved):
            raise ValueError("Invalid approval rows")
        journal(approved)
    except ValueError as exc:
        if str(exc) == "Unbalanced journal":
            raise HTTPException(400, "Entries do not balance. Check debit and credit totals.") from None
        raise HTTPException(400, "Check each ledger name, debit or credit direction and positive amount.") from None
    if (v.voucher_type or "").lower() in ("sales", "purchase", "credit note", "debit note"):
        debit_total = sum(Decimal(str(e["amount"])) for e in approved if e.get("is_debit"))
        context=getattr(v,'accounting_context',None)
        expected=Decimal(str(context['debit_total'])) if context else Decimal(str(v.amount))
        if context and approved!=context.get('expected_entries'):
            raise HTTPException(409,'Extended accounting entries changed. Rebuild and review the source terms.')
        if abs(debit_total - expected) > Decimal("0.01"):
            raise HTTPException(422, "Financial ledger totals must equal the invoice header total")
    if v.voucher_type=="Purchase" and getattr(v,"document_id",None) and _cl_check:
        from app.services.extended_accounting import check_asset_approval
        original = (await db.execute(select(Document).filter_by(
            id=v.document_id,tenant_id=v.tenant_id,client_id=v.client_id))).scalar_one_or_none()
        if original is None:
            raise HTTPException(409,"Review the missing purchase source before approval.")
        check_asset_approval(original,_cl_check,v)
    v.approved_entries = approved
    if getattr(v,'accounting_context',None):
        from app.services.extended_accounting import validate_context,validate_available_application
        source=await db.get(Document,v.document_id)
        if source is None:raise HTTPException(409,'A retained source is required for extended accounting')
        validate_context(source,_cl_check,v)
        await validate_available_application(db,source,_cl_check,v)
    if _cl_check is not None:
        from app.services.bill_ledger import validate_settlement
        await validate_settlement(db,_cl_check,v)
    v.approved_by = approver
    v.approved_at = datetime.utcnow()
    from app.services.posting_controls import snapshot
    v.posting_authority = await snapshot(db, v, _cl_check, current_user.id)
    v.status = "approved"
    v.updated_at = datetime.utcnow()
    await audit_log(db, "voucher", v.id, "approved", client_id=v.client_id,
                    tenant_id=v.tenant_id, actor=approver,
                    details={"posting_authority": v.posting_authority, "entries_count": len(approved or []),
                             "prepared_by": v.created_by, "approved_by": approver,
                             "self_approved": self_approved,
                             "approval_mode": "single_ca" if self_approved else "independent"})
    return {
        "message": "Voucher approved. Post it to Tally as the separate next step.",
        "voucher_id": v.id,
        "status": v.status,
    }


@router.post("/{voucher_id}/reject")
async def reject_voucher(
    voucher_id: str,
    req: VoucherRejectRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    q = select(Voucher).filter(Voucher.id == voucher_id)
    tid = tenant_filter(user)
    if tid:
        q = q.filter(Voucher.tenant_id == tid)
    result = await db.execute(q.with_for_update())
    v = result.scalar_one_or_none()
    if not v:
        raise HTTPException(404, "Voucher not found")
    if v.status not in ("draft", "pending_approval") or v.tally_linked_posting:
        raise HTTPException(409, "Only drafts awaiting approval can be rejected. Verify cancellation of any posted invoice and linked notes before replacing it")
    v.status = "rejected"
    v.rejection_reason = req.reason
    v.updated_at = datetime.utcnow()
    await audit_log(db, "voucher", v.id, "rejected", client_id=v.client_id,
                    details={"reason": req.reason})
    await db.commit()
    return {"message": "Voucher rejected", "voucher_id": v.id}


class UpdateEntriesRequest(BaseModel):
    entries: List[VoucherEntrySchema]
    expected_updated_at: datetime


class TradingDetailsUpdate(TradingDetails):
    expected_updated_at: datetime
    amount: Decimal = Field(gt=0, max_digits=15, decimal_places=2)
    tax_amount: Decimal = Field(ge=0, max_digits=15, decimal_places=2)


class TallyInventoryMappingRequest(BaseModel):
    company_guid: str = Field(min_length=1, max_length=255)
    source_kind: Literal["godowns", "stock_items", "units", "batches"]
    source_name: str = Field(min_length=1, max_length=255)
    tally_name: str = Field(min_length=1, max_length=255)
    tally_unit: str | None = Field(default=None, max_length=32)
    stock_item_name: str | None = Field(default=None, max_length=255)


class CreateTallyStockItemRequest(BaseModel):
    company_guid: str = Field(min_length=1, max_length=255)
    name: str = Field(min_length=1, max_length=255)
    unit: str = Field(min_length=1, max_length=64)
    parent_group: str = Field(min_length=1, max_length=255)


def _inventory_key(value):
    return " ".join(str(value or "").split()).casefold()


@router.get("/{voucher_id}/tally-inventory")
async def tally_inventory(voucher_id: str, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    """Refresh company-scoped inventory masters for the linked-note editor."""
    query = select(Voucher).where(Voucher.id == voucher_id)
    if user.role != "super_admin": query = query.where(Voucher.tenant_id == user.tenant_id)
    voucher = (await db.execute(query)).scalar_one_or_none()
    if not voucher: raise HTTPException(404, "Voucher not found")
    client = (await db.execute(select(Client).where(Client.id == voucher.client_id, Client.tenant_id == voucher.tenant_id))).scalar_one_or_none()
    if not client or not client.tally_company: raise HTTPException(409, "Configure the saved Tally company first")
    from app.services.linked_tally import TallyGateway
    try:
        notes = normalize_receipt_notes(voucher.receipt_notes or (voucher.delivery_notes if (voucher.voucher_type or "").lower() == "purchase" else [])) if (voucher.voucher_type or "").lower() == "purchase" else normalize_delivery_notes(voucher.delivery_notes)
        first = min((n.get("date") for n in notes if n.get("date")), default=voucher.voucher_date)
        first = first if isinstance(first, date) else date.fromisoformat(str(first))
        gateway = TallyGateway(client, client.tally_company, first, voucher.voucher_date)
        catalog = await gateway.inventory_masters({row["name"] for row in normalize_stock_items(voucher.stock_items, voucher.voucher_type)})
        all_maps = client.tally_inventory_mappings or {}
        company_maps = all_maps.get(catalog["company_guid"], {})
        mapped_stock_names = [value.get("name") for value in company_maps.get("stock_items", {}).values()
                              if isinstance(value, dict) and value.get("name")]
        if mapped_stock_names:
            catalog["batches"].update(await gateway.batch_masters(mapped_stock_names))
        return {**catalog, "mappings": company_maps,
                "client_id": client.id, "voucher_id": voucher.id}
    except Exception as exc:
        raise HTTPException(503, f"Could not sync inventory masters from Tally: {exc}")


@router.post("/{voucher_id}/restore-return-stock")
async def restore_return_stock(voucher_id: str, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    query = select(Voucher).where(Voucher.id == voucher_id)
    tid = tenant_filter(user)
    if tid: query = query.where(Voucher.tenant_id == tid)
    v = (await db.execute(query.with_for_update())).scalar_one_or_none()
    if not v: raise HTTPException(404,'Voucher not found')
    if v.status != 'draft' or v.voucher_type not in ('Debit Note','Credit Note') or v.tally_linked_posting:
        raise HTTPException(409,'Only an unposted return draft can recover source stock lines')
    if v.stock_items:
        return _voucher_to_dict(v)
    source = (await db.execute(select(Document).where(Document.id == v.document_id,
        Document.client_id == v.client_id,Document.tenant_id == v.tenant_id))).scalar_one_or_none()
    client = (await db.execute(select(Client).where(Client.id == v.client_id,
        Client.tenant_id == v.tenant_id))).scalar_one_or_none()
    if not source or not client: raise HTTPException(422,'The return source and company must be available')
    from app.api.v1.documents import _apply_declared_side
    from app.services.ai_extraction_service import suggest_voucher_entries
    from app.services.return_stock import prepare_return_stock
    suggestion = suggest_voucher_entries(_apply_declared_side(source,client),own_company=client.tally_company or client.name)
    def financial(rows):
        values = {}
        for row in rows or []:
            key = (str(row.get('ledger_name') or '').strip().casefold(),bool(row.get('is_debit')))
            values[key] = values.get(key,Decimal(0))+Decimal(str(row.get('amount') or 0))
        return values
    if (suggestion.get('voucher_type') != v.voucher_type or
        financial(suggestion.get('entries')) != financial(v.ledger_entries) or
        Decimal(str(suggestion.get('total_amount'))) != Decimal(str(v.amount)) or
        source.extracted_data.get('reference_invoice_number') != v.reference_invoice):
        raise HTTPException(409,'The draft financial details differ from its source. Review them before restoring return stock')
    rows = normalize_stock_items(suggestion.get('stock_items'),v.voucher_type)
    if not rows: raise HTTPException(422,'The source contains no physical return items')
    v.stock_items = await prepare_return_stock(db,source,rows,v.voucher_type)
    v.invoice_subtype='item_invoice'
    v.updated_at=datetime.utcnow()
    await audit_log(db,'voucher',v.id,'return_stock_restored',client_id=v.client_id,tenant_id=v.tenant_id,
                    actor=user.email,details={'source_document_id':source.id,'stock_items':v.stock_items})
    await db.commit()
    return _voucher_to_dict(v)


@router.post("/{voucher_id}/tally-inventory/resolve")
async def resolve_tally_inventory(voucher_id: str, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    """Refresh live catalog and persist only conservative unique matches per company."""
    query = select(Voucher).where(Voucher.id == voucher_id)
    if user.role != "super_admin": query = query.where(Voucher.tenant_id == user.tenant_id)
    voucher = (await db.execute(query)).scalar_one_or_none()
    if not voucher: raise HTTPException(404, "Voucher not found")
    if voucher.status not in ("draft", "pending_approval") or voucher.tally_linked_posting:
        raise HTTPException(409, "Inventory matching is locked after posting starts")
    client = (await db.execute(select(Client).where(Client.id == voucher.client_id,
        Client.tenant_id == voucher.tenant_id).with_for_update())).scalar_one_or_none()
    if not client or not client.tally_company: raise HTTPException(409, "Configure the saved Tally company first")
    from app.services.linked_tally import TallyGateway, resolve_inventory_mappings
    try:
        notes = normalize_receipt_notes(voucher.receipt_notes or (voucher.delivery_notes if (voucher.voucher_type or "").lower() == "purchase" else [])) if (voucher.voucher_type or "").lower() == "purchase" else normalize_delivery_notes(voucher.delivery_notes)
        first = min((n.get("date") for n in notes if n.get("date")), default=voucher.voucher_date)
        first = first if isinstance(first, date) else date.fromisoformat(str(first))
        gateway = TallyGateway(client, client.tally_company, first, voucher.voucher_date)
        details = TradingDetails.model_validate({"invoice_subtype": voucher.invoice_subtype or "accounting_invoice",
            "stock_items": normalize_stock_items(voucher.stock_items, voucher.voucher_type),
            "delivery_notes": [] if (voucher.voucher_type or "").lower() == "purchase" else notes,
            "receipt_notes": notes if (voucher.voucher_type or "").lower() == "purchase" else [],
            "logistics_mode": voucher.logistics_mode, "party_address": voucher.party_address})
        catalog = await gateway.inventory_masters({row.name for row in details.stock_items})
        all_maps = copy.deepcopy(client.tally_inventory_mappings or {})
        company_maps = all_maps.get(catalog["company_guid"], {})
        details, company_maps, learned = resolve_inventory_mappings(details, catalog, company_maps)
        missing_batch_items = {row.name for row in details.stock_items} - set(catalog['batches'])
        if missing_batch_items:
            catalog["batches"].update(await gateway.batch_masters(missing_batch_items))
        details, company_maps, learned_again = resolve_inventory_mappings(details, catalog, company_maps)
        for kind, values in learned_again.items(): learned.setdefault(kind, {}).update(values)
        missing_batch_items = {row.name for row in details.stock_items} - set(catalog['batches'])
        if missing_batch_items:
            catalog["batches"].update(await gateway.batch_masters(missing_batch_items))
        if learned:
            all_maps[catalog["company_guid"]] = company_maps
            client.tally_inventory_mappings = all_maps
            client.updated_at = datetime.utcnow()
            await audit_log(db, "client", client.id, "tally_inventory_mappings_learned",
                client_id=client.id, tenant_id=client.tenant_id,
                details={"company_guid": catalog["company_guid"], "matches": learned})
            await db.commit()
        from app.services.linked_tally import inventory_reviews
        reviews = inventory_reviews(normalize_stock_items(voucher.stock_items, voucher.voucher_type), notes, catalog, company_maps)
        return {**catalog, "reviews": reviews, "mappings": company_maps, "auto_matched": learned,
                "client_id": client.id, "voucher_id": voucher.id}
    except Exception as exc:
        await db.rollback()
        raise HTTPException(503, f"Could not resolve inventory from Tally: {exc}")


@router.post("/{voucher_id}/tally-inventory/stock-item")
async def create_tally_stock_item(voucher_id: str, body: CreateTallyStockItemRequest,
        db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    raise HTTPException(410, "Use the company's Tally Setup page to review and create missing masters together")


@router.put("/{voucher_id}/tally-inventory-mapping")
async def save_tally_inventory_mapping(voucher_id: str, body: TallyInventoryMappingRequest,
        db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    """Persist a reviewed source-to-Tally name mapping under the verified company GUID."""
    query = select(Voucher).where(Voucher.id == voucher_id).with_for_update()
    if user.role != "super_admin": query = query.where(Voucher.tenant_id == user.tenant_id)
    voucher = (await db.execute(query)).scalar_one_or_none()
    if not voucher: raise HTTPException(404, "Voucher not found")
    if voucher.status not in ("draft", "pending_approval") or voucher.tally_linked_posting:
        raise HTTPException(409, "Inventory mappings are locked after posting starts")
    client = (await db.execute(select(Client).where(Client.id == voucher.client_id, Client.tenant_id == voucher.tenant_id).with_for_update())).scalar_one_or_none()
    if not client or not client.tally_company: raise HTTPException(409, "Configure the saved Tally company first")
    from app.services.linked_tally import TallyGateway
    try:
        notes = normalize_receipt_notes(voucher.receipt_notes or (voucher.delivery_notes if (voucher.voucher_type or "").lower() == "purchase" else [])) if (voucher.voucher_type or "").lower() == "purchase" else normalize_delivery_notes(voucher.delivery_notes)
        first = min((n.get("date") for n in notes if n.get("date")), default=voucher.voucher_date)
        first = first if isinstance(first, date) else date.fromisoformat(str(first))
        gateway = TallyGateway(client, client.tally_company, first, voucher.voucher_date)
        catalog = await gateway.inventory_masters({row["name"] for row in normalize_stock_items(voucher.stock_items, voucher.voucher_type)})
        existing_maps = (client.tally_inventory_mappings or {}).get(catalog["company_guid"], {})
        mapped_stock_names = [value.get("name") for value in existing_maps.get("stock_items", {}).values()
                              if isinstance(value, dict) and value.get("name")]
        if mapped_stock_names:
            catalog["batches"].update(await gateway.batch_masters(mapped_stock_names))
        if catalog["company_guid"] != body.company_guid:
            raise HTTPException(409, "The connected Tally company changed. Sync its inventory again before saving a mapping")
        if body.source_kind == "batches":
            if not body.stock_item_name:
                raise HTTPException(422, "A Tally stock item is required to scope a batch mapping")
            item = next((name for name in catalog["batches"] if name.casefold() == body.stock_item_name.casefold()), None)
            allowed = catalog["batches"].get(item, []) if item else []
        else:
            allowed = {
                "godowns": catalog["godowns"],
                "stock_items": [row["name"] for row in catalog["stock_items"]],
                "units": catalog["units"],
            }[body.source_kind]
        target = next((name for name in allowed if name.casefold() == body.tally_name.casefold()), None)
        if not target:
            raise HTTPException(422, f"'{body.tally_name}' is not in the live Tally {body.source_kind} list. Sync and choose an available value")
        if body.source_kind == "stock_items":
            target_master = next(row for row in catalog["stock_items"] if row["name"] == target)
            if body.tally_unit and target_master["unit"] and body.tally_unit.casefold() != target_master["unit"].casefold():
                raise HTTPException(422, f"Unit '{body.tally_unit}' does not belong to Tally stock item '{target}'")
            body.tally_unit = target_master["unit"] or body.tally_unit
        mappings = dict(client.tally_inventory_mappings or {})
        company_maps = dict(mappings.get(catalog["company_guid"], {}))
        kind_maps = dict(company_maps.get(body.source_kind, {}))
        value = {"name": target, "unit": body.tally_unit} if body.source_kind == "stock_items" else target
        source_key = _inventory_key(body.source_name)
        if body.source_kind == "batches":
            source_key = f"{_inventory_key(body.stock_item_name)}::{source_key}"
        kind_maps[source_key] = value
        company_maps[body.source_kind] = kind_maps
        mappings[catalog["company_guid"]] = company_maps
        client.tally_inventory_mappings = mappings
        client.updated_at = datetime.utcnow()
        await audit_log(db, "client", client.id, "tally_inventory_mapping_saved", client_id=client.id,
            tenant_id=client.tenant_id, actor=user.email,
            details={"company_guid": catalog["company_guid"], "kind": body.source_kind,
                     "source": body.source_name, "target": value})
        await db.commit()
        return {"saved": True, "company_guid": catalog["company_guid"], "source_kind": body.source_kind,
                "source_name": body.source_name, "tally_name": value}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, f"Could not verify the mapping against Tally: {exc}")


def _trading_details(v):
    purchase = (v.voucher_type or "").lower() == "purchase"
    return TradingDetails.model_validate({"invoice_subtype": v.invoice_subtype or "accounting_invoice",
        "stock_items": normalize_stock_items(v.stock_items, v.voucher_type), "delivery_notes": [] if purchase else normalize_delivery_notes(v.delivery_notes),
        "receipt_notes": normalize_receipt_notes(getattr(v, "receipt_notes", None) or (v.delivery_notes if purchase else [])), "party_address": v.party_address,
        "logistics_mode": getattr(v, "logistics_mode", None) or "references_only"})


@router.put("/{voucher_id}/trading-details")
async def update_trading_details(voucher_id: str, body: TradingDetailsUpdate, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    q = select(Voucher).where(Voucher.id == voucher_id)
    if user.role != "super_admin":
        q = q.where(Voucher.tenant_id == user.tenant_id)
    v = (await db.execute(q.with_for_update())).scalar_one_or_none()
    if not v:
        raise HTTPException(404, "Voucher not found")
    if v.status not in ("draft", "pending_approval"):
        raise HTTPException(409, "Invoice details are locked after approval")
    if v.updated_at != body.expected_updated_at:
        raise HTTPException(409, "This voucher changed in another session. Reload before saving")
    if (v.voucher_type or "").lower() not in ("sales", "purchase", "credit note", "debit note"):
        raise HTTPException(422, "Invoice modes apply to sales, purchases and credit/debit notes")
    try:
        validate_note_direction(body, v.voucher_type)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    before = {k: getattr(v, k) for k in ("invoice_subtype", "stock_items", "delivery_notes", "receipt_notes", "logistics_mode", "party_address")}
    before.update(amount=str(v.amount), tax_amount=str(v.tax_amount))
    if body.tax_amount > body.amount:
        raise HTTPException(422, "VAT cannot exceed the invoice total")
    for key, value in body.model_dump(mode="json", exclude={"expected_updated_at", "amount", "tax_amount"}).items():
        setattr(v, key, value)
    v.amount, v.tax_amount = body.amount, body.tax_amount
    v.approved_entries = None
    v.status = "draft"
    v.tally_verified_at = None
    v.tally_verification = None
    v.updated_at = datetime.utcnow()
    await audit_log(db, "voucher", v.id, "trading_details_updated", client_id=v.client_id, tenant_id=v.tenant_id, actor=user.email, details={"before": before, "after": body.model_dump(mode="json")})
    await db.commit()
    return _voucher_to_dict(v)


@router.post("/{voucher_id}/auto-allocate-deliveries")
async def auto_allocate_deliveries(voucher_id: str, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    """Fill linked sales-note quantities from matching, extracted delivery note documents."""
    query = select(Voucher).where(Voucher.id == voucher_id).with_for_update()
    tid = tenant_filter(user)
    if tid:
        query = query.where(Voucher.tenant_id == tid)
    voucher = (await db.execute(query)).scalar_one_or_none()
    if not voucher:
        raise HTTPException(404, "Voucher not found")
    if voucher.status not in ("draft", "pending_approval") or voucher.tally_linked_posting:
        raise HTTPException(409, "Delivery allocations can only be filled on a draft that has not started posting")
    if (voucher.voucher_type or "").lower() not in ("sales", "purchase") or voucher.invoice_subtype != "item_invoice":
        raise HTTPException(422, "Automatic stock-note allocations require a sales or purchase item invoice")
    if not voucher.document_id:
        raise HTTPException(422, "This voucher has no source invoice document to match")

    invoice_query = select(Document).where(Document.id == voucher.document_id,
                                           Document.tenant_id == voucher.tenant_id,
                                           Document.client_id == voucher.client_id)
    invoice_doc = (await db.execute(invoice_query)).scalar_one_or_none()
    if not invoice_doc or not invoice_doc.extracted_data:
        raise HTTPException(422, "The source invoice extraction is unavailable. Re-extract the invoice before matching delivery notes")

    from app.services.delivery_allocation import allocate_delivery_notes
    notes, ready, reason = await allocate_delivery_notes(
        db, invoice_doc, invoice_doc.extracted_data, voucher.stock_items or [],
        purchase=(voucher.voucher_type or "").lower() == "purchase",
        existing_notes=(voucher.receipt_notes or voucher.delivery_notes) if (voucher.voucher_type or "").lower() == "purchase" else voucher.delivery_notes,
    )
    if not ready:
        raise HTTPException(422, reason or "Delivery note quantities could not be matched safely")

    if (voucher.voucher_type or "").lower() == "purchase":
        voucher.receipt_notes = notes
    else:
        voucher.delivery_notes = notes
    voucher.logistics_mode = "linked_notes"
    voucher.review_flags = [flag for flag in (voucher.review_flags or [])
                            if flag.get("code") != "delivery_allocation_review"]
    voucher.status = "draft"
    voucher.approved_entries = None
    voucher.tally_verified_at = None
    voucher.tally_verification = None
    voucher.updated_at = datetime.utcnow()
    await audit_log(db, "voucher", voucher.id, "delivery_allocations_filled_from_documents",
                    client_id=voucher.client_id, actor=user.email, tenant_id=voucher.tenant_id,
                    details={"source_invoice_document_id": invoice_doc.id,
                             "delivery_note_count": len(notes),
                             "allocation_count": sum(len(note.get("allocations") or []) for note in notes)})
    await db.commit()
    return _voucher_to_dict(voucher)


class ReviewedLedger(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    group: str = Field(min_length=1, max_length=100)


class PartyGroupReviewRequest(BaseModel):
    reviewed: bool
    proposal: dict


@router.post('/{voucher_id}/review-party-group')
async def review_voucher_party_group(voucher_id: str, body: PartyGroupReviewRequest,
        db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    if user.role not in ('ca_admin', 'super_admin'):
        raise HTTPException(403, 'A CA admin must review the existing party-group correction')
    if not body.reviewed:
        raise HTTPException(422, 'Review the party name and group correction before applying it')
    query = select(Voucher).where(Voucher.id == voucher_id).with_for_update()
    if user.role != 'super_admin':
        query = query.where(Voucher.tenant_id == user.tenant_id)
    voucher = (await db.execute(query)).scalar_one_or_none()
    if not voucher:
        raise HTTPException(404, 'Voucher not found')
    client = (await db.execute(select(Client).where(Client.id == voucher.client_id,
        Client.tenant_id == voucher.tenant_id))).scalar_one_or_none()
    if not client or not client.tally_company:
        raise HTTPException(409, 'Configure the saved Tally company first')
    from app.services.party_group_review import apply_party_group_fix
    return await apply_party_group_fix(db, client, voucher, body.proposal, user)


class VoucherLedgerSetupRequest(BaseModel):
    reviewed: bool
    company_guid: str
    ledgers: List[ReviewedLedger]


@router.post("/{voucher_id}/setup-ledgers")
async def setup_voucher_ledgers(voucher_id: str, req: VoucherLedgerSetupRequest,
                               db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    if user.role not in ('ca_admin', 'super_admin'):
        raise HTTPException(403, 'Only a CA admin can create company ledgers')
    if not req.reviewed:
        raise HTTPException(422, 'Review and approve the ledger names and groups first')
    query = select(Voucher).where(Voucher.id == voucher_id)
    if user.role != 'super_admin':
        query = query.where(Voucher.tenant_id == user.tenant_id)
    voucher = (await db.execute(query)).scalar_one_or_none()
    if voucher is None:
        raise HTTPException(404, 'Voucher not found')
    if voucher.status not in ('draft', 'pending_approval', 'approved'):
        raise HTTPException(409, 'Ledger setup is available only before posting')
    client = (await db.execute(select(Client).where(Client.id == voucher.client_id,
                                                  Client.tenant_id == voucher.tenant_id))).scalar_one_or_none()
    if client is None or not client.tally_company:
        raise HTTPException(409, 'Configure the saved Tally company first')
    from app.services.voucher_ledger_setup import create_reviewed_ledgers
    return await create_reviewed_ledgers(db, client, voucher, [item.model_dump() for item in req.ledgers],
                                        req.company_guid, user.email)


@router.get("/{voucher_id}/logistics-plan")
async def logistics_plan(voucher_id: str, check_tally: bool = Query(False), db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    query = select(Voucher).where(Voucher.id == voucher_id)
    if user.role != "super_admin":
        query = query.where(Voucher.tenant_id == user.tenant_id)
    v = (await db.execute(query)).scalar_one_or_none()
    if not v:
        raise HTTPException(404, "Voucher not found")
    try:
        details = _trading_details(v)
        validate_note_direction(details, v.voucher_type)
        plan = linked_note_plan(v.id, details)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    readiness = None
    inventory_catalog = None
    company_mappings = {}
    auto_matches = {}
    if check_tally and plan:
        from app.services.linked_tally import TallyGateway, details_for, resolve_inventory_mappings
        client = (await db.execute(select(Client).where(Client.id == v.client_id, Client.tenant_id == v.tenant_id))).scalar_one_or_none()
        if not client or not client.tally_company:
            raise HTTPException(409, "Configure the saved Tally company first")
        try:
            details_for(v)
            gateway = TallyGateway(client, client.tally_company, min(n.date for n in details.delivery_notes + details.receipt_notes), v.voucher_date)
            inventory_catalog = await gateway.inventory_masters({row.name for row in details.stock_items})
            company_mappings = (client.tally_inventory_mappings or {}).get(inventory_catalog["company_guid"], {})
            resolved_details, company_mappings, auto_matches = resolve_inventory_mappings(details.model_copy(deep=True), inventory_catalog, company_mappings)
            missing_batch_items = {row.name for row in resolved_details.stock_items} - set(inventory_catalog['batches'])
            if missing_batch_items:
                inventory_catalog["batches"].update(await gateway.batch_masters(missing_batch_items))
            resolved_details, company_mappings, auto_matches_again = resolve_inventory_mappings(resolved_details, inventory_catalog, company_mappings)
            for kind, values in auto_matches_again.items(): auto_matches.setdefault(kind, {}).update(values)
            plan = linked_note_plan(v.id, resolved_details)
            readiness = await gateway.readiness(plan, inventory_catalog, availability=not bool(v.tally_linked_posting))
            from app.services.company_setup import accounting_issues
            accounting = await accounting_issues(db, client, v, party_preflight=True)
            readiness['automatic_setup'] = [row for row in accounting if row.get('automatic')]
            readiness["issues"].extend(row for row in accounting if not row.get('automatic'))
            readiness["ready"] = not readiness["issues"]
            readiness["reason"] = "; ".join(row["message"] for row in readiness["issues"])
            guid = inventory_catalog["company_guid"]
            if v.tally_linked_posting and (guid != v.tally_linked_posting["company_guid"] or client.tally_company != v.tally_linked_posting["company"]):
                raise ValueError("The Tally company identity differs from the original posting. Restore the original connection before recovery")

        except Exception as exc:
            readiness = {"ready": False, "reason": str(exc)}
    if inventory_catalog:
        from app.services.linked_tally import inventory_reviews
        inventory_catalog["reviews"] = inventory_reviews(normalize_stock_items(v.stock_items, v.voucher_type),
            v.receipt_notes if (v.voucher_type or "").lower() == "purchase" else v.delivery_notes,
            inventory_catalog, company_mappings)
    return {"voucher_id": v.id, "expected_updated_at": v.updated_at.isoformat(), "mode": details.logistics_mode,
            "notes": plan, "posting_enabled": bool(plan), "posting_state": v.tally_linked_posting,
            "blocking_reason": None, "tally_readiness": readiness,
            "tally_inventory": {**inventory_catalog, "mappings": company_mappings, "auto_matched": auto_matches} if inventory_catalog else None,
            "requirements": "Tally tracking numbers must be enabled; stock items, units and godowns must match. Approval is required. Every note and invoice is read back and stock continuity is checked." if plan else None}


class UpdateNarrationRequest(BaseModel):
    narration: str


@router.post("/{voucher_id}/update-entries")
async def update_voucher_entries(
    voucher_id: str,
    req: UpdateEntriesRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    result = await db.execute(select(Voucher).filter(Voucher.id == voucher_id).with_for_update())
    v = result.scalar_one_or_none()
    if not v:
        raise HTTPException(404, "Voucher not found")
    tid = tenant_filter(user)
    if tid and v.tenant_id != tid:
        raise HTTPException(404, "Voucher not found")
    if v.status not in ("draft", "pending_approval"):
        raise HTTPException(400, "This voucher cannot be edited in its current status")

    entries_data = [e.model_dump() for e in req.entries]
    if v.updated_at != req.expected_updated_at:
        raise HTTPException(409, "This voucher changed in another session. Reload before saving")
    v.ledger_entries = entries_data
    v.approved_entries = None
    v.status = "draft"
    v.tally_verified_at = None
    v.tally_verification = None
    v.updated_at = datetime.utcnow()
    await audit_log(db, "voucher", v.id, "entries_updated", client_id=v.client_id,
                    details={"entries_count": len(entries_data)})
    await db.commit()
    await db.refresh(v)
    return _voucher_to_dict(v)


@router.put("/{voucher_id}/narration")
async def update_voucher_narration(
    voucher_id: str,
    req: UpdateNarrationRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    tid = tenant_filter(user)
    v = (await db.execute(select(Voucher).where(Voucher.id == voucher_id).with_for_update())).scalar_one_or_none()
    if not v or (tid and v.tenant_id != tid):
        raise HTTPException(404, "Voucher not found")
    if v.status not in ("draft", "pending_approval"):
        raise HTTPException(400, "This voucher cannot be edited in its current status")
    old = v.narration or ""
    v.narration = req.narration.strip()
    v.tally_verified_at = None
    v.tally_verification = None
    v.updated_at = datetime.utcnow()
    await audit_log(db, "voucher", v.id, "narration_updated", client_id=v.client_id,
                    actor=user.email, details={"previous": old, "current": v.narration})
    await db.commit()
    await db.refresh(v)
    return _voucher_to_dict(v)


@router.post("/{voucher_id}/post-to-tally")
async def post_voucher_to_tally(
    voucher_id: str,
    tally_company: str = Query(...),
    tally_host: str = Query("localhost"),
    tally_port: int = Query(9000),
    repost: bool = Query(False),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    retry_as_new: bool = False,
):
    return await dispatch_voucher(voucher_id, tally_company, tally_host, tally_port, repost,
                                  db, current_user, retry_as_new)


async def dispatch_voucher(voucher_id, tally_company, tally_host, tally_port, repost,
                           db, current_user, retry_as_new=False, *, queued_attempt=None):
    result = await db.execute(select(Voucher).filter(Voucher.id == voucher_id))
    v = result.scalar_one_or_none()
    if not v:
        raise HTTPException(404, "Voucher not found")
    tid = tenant_filter(current_user)
    if tid and v.tenant_id != tid:
        raise HTTPException(404, "Voucher not found")
    client_query = select(Client).filter(Client.id == v.client_id)
    if tid:
        client_query = client_query.filter(Client.tenant_id == tid)
    client_lock = (await db.execute(client_query)).scalar_one_or_none()
    if not client_lock:
        raise HTTPException(404, "Client not found")
    from app.services.posting_controls import admit
    if queued_attempt is not None and (
        v.status != "queued_for_tally" or (client_lock.connector_id, v.updated_at) != queued_attempt
    ):
        raise HTTPException(409, "Queued posting changed while reconnecting.")
    try:
        await admit(db, v, client_lock, current_user.id, recovery=repost)
    except HTTPException as exc:
        if queued_attempt is None:
            await audit_log(db, "voucher", v.id, "tally_post_blocked", client_id=v.client_id,
                            actor=current_user.email, tenant_id=v.tenant_id,
                            details={"code": exc.status_code, "recovery": repost, "retry_as_new": retry_as_new})
            await db.commit()
        raise
    if client_lock.parent_client_id:
        from app.services.tally_workspaces import check_shared_source
        if v.document_id:
            shared_doc = (await db.execute(select(Document).where(Document.id == v.document_id,
                Document.tenant_id == v.tenant_id, Document.client_id == v.client_id))).scalar_one_or_none()
            if not shared_doc:
                raise HTTPException(409, "Shared source is unavailable")
            await check_shared_source(db, shared_doc)
        root = (await db.execute(select(Client).where(Client.id == client_lock.parent_client_id,
            Client.tenant_id == client_lock.tenant_id))).scalar_one_or_none()
        if not root or not root.is_active or (root.period_locked_until and v.voucher_date <= root.period_locked_until):
            raise HTTPException(409, "The shared company is archived or its accounting period is locked.")
    if client_lock and client_lock.period_locked_until and v.voucher_date <= client_lock.period_locked_until:
        raise HTTPException(400, f"The period up to {client_lock.period_locked_until} is locked. This voucher cannot be posted.")
    if not client_lock.tally_company or tally_company.strip() != client_lock.tally_company.strip():
        raise HTTPException(409, "Use the Tally company saved on this client connection. Refresh the client Tally configuration before posting.")
    previous_status = v.status
    approved_revision=getattr(v,'updated_at',None)
    recovering_interrupted_attempt = False
    if retry_as_new:
        if v.tally_post_attempt_id and datetime.utcnow() - v.updated_at < POSTING_STALE_AFTER:
            raise HTTPException(409, "Wait for the prior attempt to settle before authorising a new write.")
        if not v.bill_ref or not str(v.bill_ref).strip():
            raise HTTPException(409, "An uncertain posting without a business reference needs manual reconciliation.")
        if previous_status != "verification_failed" or repost:
            raise HTTPException(409, "A new posting retry is available only for an unverified voucher. Refresh and review its current status.")
        if getattr(v, "tally_linked_posting", None):
            raise HTTPException(409, "Linked stock postings require their dedicated recovery flow.")
        # A new write is permitted only after both the saved Clearbook identity
        # and the exact business reference have been checked against live Tally.
        entries = _normalize_entries(v.approved_entries or v.ledger_entries or [])
        if not entries:
            raise HTTPException(422, "The approved voucher has no ledger entries to post.")
        verification = await _verify_tally_voucher(
            client_lock, client_lock.tally_company, str(v.id), v.voucher_date,
            entries=entries, narration=v.narration or "", bill_ref=v.bill_ref,
            dispatch_details=getattr(v, "dispatch_details", None),
            reference_invoice=v.reference_invoice, stock_items=v.stock_items,
            invoice_subtype=v.invoice_subtype, voucher_type=v.voucher_type,
            tally_master_id=v.tally_voucher_id,
            delivery_notes=None if (v.voucher_type or "").lower() == "purchase" else v.delivery_notes,
            receipt_notes=getattr(v, "receipt_notes", None) or
                (v.delivery_notes if (v.voucher_type or "").lower() == "purchase" else []),
        )
        if verification.get("verified"):
            raise HTTPException(409, "The existing Tally voucher was found and verified. Refresh this page; do not create another.")
        if verification.get("reason") != "No exported Tally voucher with the Clearbook remote ID":
            failed_checks = [name for name, passed in (verification.get("checks") or {}).items() if not passed]
            if failed_checks:
                raise HTTPException(409, "A Tally voucher matching this Clearbook posting was found, but these checks failed: "
                                    + ", ".join(failed_checks)
                                    + ". No new entry was sent. Reconcile the existing Tally voucher; do not retry as new.")
            readback_reason = str(verification.get("reason") or "No specific read-back result was returned.").strip()[:300]
            raise HTTPException(409, f"Could not prove the earlier posting is absent from Tally. Read-back result: {readback_reason} No new entry was sent; reconcile the existing voucher first.")
        from app.services.native_duplicates import find_native_duplicates
        from app.services.accounting_pipeline import verify_company_identity
        company_node = await verify_company_identity(client_lock, v.voucher_date)
        matches = await find_native_duplicates(client_lock, v, company_node, for_recovery=True)
        if matches:
            raise HTTPException(409, "Tally contains a voucher with this reference. Review and reconcile it before retrying.")
        await audit_log(db, "voucher", v.id, "tally_retry_as_new_authorized",
                        client_id=v.client_id, actor=current_user.email, tenant_id=v.tenant_id,
                        details={"reason": "No existing Clearbook identity or exact Tally reference found"})
    if previous_status == "posting_to_tally":
        stale_before = datetime.utcnow() - POSTING_STALE_AFTER
        if not repost or not v.tally_post_started_at or v.tally_post_started_at > stale_before:
            raise HTTPException(409, "A Tally posting attempt is already in progress. Wait five minutes before using recovery.")
        recovering_interrupted_attempt = True
    elif repost:
        if previous_status not in ("synced_to_tally", "posted_to_tally", "verification_failed"):
            raise HTTPException(400, f"Only a voucher with an existing or uncertain Tally posting can be recovered. Status: '{previous_status}'")
        if previous_status in ("synced_to_tally", "posted_to_tally") and not v.tally_voucher_id:
            raise HTTPException(400, "The Tally voucher identity is missing. Resolve this posting manually before retrying.")
        recovering_interrupted_attempt = True
    elif not retry_as_new and previous_status not in ("approved", "queued_for_tally"):
        raise HTTPException(400, f"Voucher must be approved before posting. Status: '{previous_status}'")

    if getattr(v, 'purchase_jobs', None) and not repost and not v.tally_linked_posting:
        from app.services.stock_sequence import purchase_wait_message
        waiting = await purchase_wait_message(db, v)
        if waiting:
            raise HTTPException(409, waiting)

    if not repost and not retry_as_new:
        from app.services.invoice_party_setup import ensure_invoice_party
        from app.services.voucher_ledger_setup import ensure_approved_invoice_ledgers
        from app.services.posting_controls import intent
        with intent("prepare", v.id, current_user.id, approved_revision):
            party_issue = await ensure_invoice_party(db, client_lock, v, allow_create=True, actor=current_user.email)
            if party_issue:
                raise HTTPException(409, party_issue["message"])
            await ensure_approved_invoice_ledgers(db, client_lock, v, allow_create=True, actor=current_user.email)

    attempt_id = str(uuid.uuid4())
    claim_query = update(Voucher).where(
        Voucher.id == voucher_id,
        Voucher.tenant_id == v.tenant_id,
        Voucher.status == previous_status,
    )
    if approved_revision is not None:
        claim_query=claim_query.where(Voucher.updated_at==approved_revision)
    if previous_status == "posting_to_tally":
        claim_query = claim_query.where(Voucher.tally_post_started_at <= stale_before)
    claim = await db.execute(
        claim_query.values(status="posting_to_tally", tally_post_started_at=datetime.utcnow(),
                           **({"tally_voucher_id": None, "tally_sync_at": None,
                               "tally_verified_at": None, "tally_verification": None} if retry_as_new else {}),
                           tally_post_attempt_id=attempt_id, updated_at=datetime.utcnow())
        .execution_options(synchronize_session=False)
    )
    if claim.rowcount != 1:
        await db.rollback()
        raise HTTPException(409, "Another posting attempt changed this voucher. Refresh it before retrying.")
    await audit_log(db, "voucher", v.id, "tally_post_claimed", client_id=v.client_id,
                    actor=current_user.email, tenant_id=v.tenant_id,
                    details={"attempt_id": attempt_id, "authority": v.posting_authority, "recovery": recovering_interrupted_attempt,
                             "previous_status": previous_status})
    await db.commit()

    tally_client_obj = client_lock
    source_document = (await db.execute(select(Document).where(Document.id == v.document_id))).scalar_one_or_none() if v.document_id else None
    from app.services.posting_controls import intent
    with intent("voucher", v.id, current_user.id, attempt_id):
        tally_result = await _post_to_tally_sync(v, tally_company, tally_host, tally_port,
                                            client_obj=tally_client_obj,
                                            party_data=source_document.extracted_data if source_document else None,
                                            attempt_id=attempt_id, recovery=recovering_interrupted_attempt)
    # Fence finalisation as well as claiming; a stale worker cannot overwrite a newer attempt.
    owned = (await db.execute(select(Voucher).where(Voucher.id == v.id).with_for_update().execution_options(populate_existing=True))).scalar_one()
    if owned.tally_post_attempt_id != attempt_id or owned.status != "posting_to_tally":
        await db.rollback()
        raise HTTPException(409, "Posting ownership changed. Refresh the voucher to see its current result")
    v = owned
    if tally_result.get("offline"):
        if repost or recovering_interrupted_attempt or retry_as_new:
            v.status = "verification_failed"
            v.tally_post_started_at = None
            v.tally_verification = {"verified": False, "reason": "Tally was offline before recovery could be sent.", "attempt_id": attempt_id}
            v.updated_at = datetime.utcnow()
            await audit_log(db, "voucher", v.id, "tally_recovery_deferred", client_id=v.client_id,
                            actor=current_user.email, tenant_id=v.tenant_id,
                            details={"attempt_id": attempt_id, "error": str(tally_result.get("error", ""))[:500]})
            await db.commit()
            raise HTTPException(503, "Tally is offline. This voucher remains in recovery; retry the existing posting when Tally is online.")
        return await _queue_for_tally(db, v, tally_result)
    if tally_result.get("success"):
        v.tally_company = tally_company
        v.tally_sync_at = datetime.utcnow()
        v.updated_at = datetime.utcnow()
        try:
            if tally_result.get("reconciled_existing") or v.logistics_mode == "linked_notes":
                verification = tally_result.get("verification") or {}
            else:
                verification = await _verify_tally_voucher(
                    tally_client_obj, tally_company, str(v.id), v.voucher_date,
                    entries=v.approved_entries or v.ledger_entries or [], narration=v.narration or "",
                    voucher_number=v.voucher_number, bill_ref=v.bill_ref, stock_items=v.stock_items,
                    dispatch_details=getattr(v, "dispatch_details", None),
                    delivery_notes=None if (v.voucher_type or "").lower() == "purchase" else v.delivery_notes,
                    receipt_notes=normalize_receipt_notes(getattr(v, "receipt_notes", None) or
                        (v.delivery_notes if (v.voucher_type or "").lower() == "purchase" else [])),
                    invoice_subtype=v.invoice_subtype, reference_invoice=v.reference_invoice,
                    tally_master_id=tally_result.get("tally_voucher_id"), voucher_type=v.voucher_type)
        except Exception as exc:
            verification = {"verified": False, "reason": type(exc).__name__}
        verification = {**verification, "attempt_id": attempt_id}
        v.tally_voucher_id = verification.get("tally_master_id") or tally_result.get("tally_voucher_id") or v.tally_voucher_id
        verified = verification.get("verified") is True
        tally_result.update(success=verified, verified=verified, recovery_required=not verified,
                            tally_voucher_id=v.tally_voucher_id, verification=verification)
        v.tally_verified_at = datetime.utcnow() if verified else None
        v.tally_verification = verification
        v.status = "synced_to_tally" if verified else "verification_failed"
        v.tally_post_started_at = None
        tally_result["status"] = v.status
        await audit_log(db, "voucher", v.id, "tally_verified" if verified else "tally_verify_failed",
                        client_id=v.client_id,
                        tenant_id=v.tenant_id, actor=current_user.email, details={"attempt_id": attempt_id, "tally_voucher_id": v.tally_voucher_id, "verified": verified,
                                 "failed_checks": [k for k, ok in (verification.get("checks") or {}).items() if not ok]})
        if verified:
            # Queue statement refreshes in the same transaction as the
            # verified posting. The durable worker performs Clearbook-only
            # matching; it never changes Tally bank dates or creates posted
            # accounting entries.
            try:
                from app.models.bank_reconciliation import BankReconciliation
                from app.services.accounting import bank_leg
                from app.services.accounting_jobs import enqueue
                open_recs = (await db.execute(select(BankReconciliation).where(
                    BankReconciliation.client_id == v.client_id,
                    BankReconciliation.tenant_id == v.tenant_id,
                    BankReconciliation.status == "in_progress",
                ))).scalars().all()
                async with db.begin_nested():
                    for rec in open_recs:
                        if not bank_leg(v, rec.bank_account):
                            continue
                        await enqueue(db, tenant_id=v.tenant_id, client_id=v.client_id,
                            actor_id=current_user.id, action="bank_match", target_id=rec.id,
                            request_key=f"bank-match:{v.id}:{rec.id}:{v.tally_verified_at.strftime('%Y%m%d%H%M%S%f')}")
            except Exception:
                logger.exception("Could not queue reconciliation refresh after verified posting voucher=%s", v.id)
        await db.commit()
    elif tally_result.get("ambiguous") or recovering_interrupted_attempt or retry_as_new:
        v.status = "verification_failed"
        v.tally_verified_at = None
        v.tally_post_started_at = None
        v.tally_verification = {"verified": False, "reason": "Tally write response was ambiguous; reconcile before retrying.",
                                "attempt_id": attempt_id, "error": str(tally_result.get("error", ""))[:500],
                                "checks": (tally_result.get("verification") or {}).get("checks") or {}}
        v.updated_at = datetime.utcnow()
        tally_result["status"] = v.status
        tally_result["recovery_required"] = True
        await audit_log(db, "voucher", v.id, "tally_post_ambiguous", client_id=v.client_id,
                        actor=current_user.email, tenant_id=v.tenant_id,
                        details=v.tally_verification)
        await db.commit()
    else:
        # An explicit Tally rejection is a known result, unlike a transport timeout.
        v.status = previous_status if previous_status in ("synced_to_tally", "posted_to_tally", "verification_failed") else "approved"
        v.tally_post_started_at = None
        v.updated_at = datetime.utcnow()
        tally_result["status"] = v.status
        await audit_log(db, "voucher", v.id, "tally_write_deferred" if tally_result.get("busy") else "tally_post_rejected", client_id=v.client_id,
                        actor=current_user.email, tenant_id=v.tenant_id,
                        details={"attempt_id": attempt_id, "error": str(tally_result.get("error", ""))[:500]})
        await db.commit()

    return tally_result


# -- Duplicate detection (called from documents endpoint) --------------------

async def check_duplicate_invoice(db: AsyncSession, client_id: str, invoice_number: str,*,party_name=None,voucher_type=None,tenant_id=None) -> Optional[str]:
    """
    Returns the existing voucher_id if a voucher with the same invoice number
    already exists for this client, otherwise None.
    """
    if not invoice_number:
        return None
    source_ref=select(Document.id).where(Document.id==Voucher.document_id,Document.client_id==client_id,
        func.lower(func.coalesce(Document.extracted_data['document_number'].as_string(),
            Document.extracted_data['invoice_number'].as_string(),''))==invoice_number.strip().casefold()).exists()
    match=source_ref
    if voucher_type not in ('Payment','Receipt','Contra','Journal'):
        match=or_(match,func.lower(Voucher.bill_ref)==invoice_number.strip().casefold())
    q = (
        select(Voucher)
        .filter(
            Voucher.client_id == client_id,
            match,
            Voucher.status.notin_(["rejected", "cancelled_in_tally"]),
        )
        .limit(1)
    )
    if party_name: q=q.where(func.lower(Voucher.party_name)==party_name.strip().casefold())
    if voucher_type: q=q.where(Voucher.voucher_type==voucher_type)
    if tenant_id: q=q.where(Voucher.tenant_id==tenant_id)
    result = await db.execute(q)
    existing = result.scalar_one_or_none()
    return existing.id if existing else None


# -- Auto ledger entry generator ---------------------------------------------

def _auto_ledger_entries(voucher_type: str, party_name: str | None, amount: float) -> list:
    # Journal and Contra: return empty â€” user must supply lines manually
    if voucher_type.lower() in ("journal", "contra"):
        return []
    party = (party_name or "Party Account").strip()
    vtype = (voucher_type or "payment").lower()
    if vtype == "payment":
        return [{"ledger_name": party, "is_debit": True, "amount": amount},
                {"ledger_name": "Cash", "is_debit": False, "amount": amount}]
    elif vtype == "receipt":
        return [{"ledger_name": "Cash", "is_debit": True, "amount": amount},
                {"ledger_name": party, "is_debit": False, "amount": amount}]
    elif vtype == "contra":
        return [{"ledger_name": "Cash", "is_debit": True, "amount": amount},
                {"ledger_name": "Bank Account", "is_debit": False, "amount": amount}]
    elif vtype == "purchase":
        return [{"ledger_name": "Purchase Account", "is_debit": True, "amount": amount},
                {"ledger_name": party, "is_debit": False, "amount": amount}]
    elif vtype == "sales":
        return [{"ledger_name": party, "is_debit": True, "amount": amount},
                {"ledger_name": "Sales Account", "is_debit": False, "amount": amount}]
    elif vtype == "credit note":
        return [{"ledger_name": "Sales Return", "is_debit": True, "amount": amount},
                {"ledger_name": party, "is_debit": False, "amount": amount}]
    elif vtype == "debit note":
        return [{"ledger_name": party, "is_debit": True, "amount": amount},
                {"ledger_name": "Purchase Account", "is_debit": False, "amount": amount}]
    else:
        return [{"ledger_name": party, "is_debit": True, "amount": amount},
                {"ledger_name": "Cash", "is_debit": False, "amount": amount}]


# -- Tally posting -----------------------------------------------------------

def _normalize_entries(raw_entries) -> list:
    if not raw_entries:
        return []
    if isinstance(raw_entries, str):
        try:
            raw_entries = json.loads(raw_entries)
        except Exception:
            return []
    if not isinstance(raw_entries, list):
        return []
    normalized = []
    for entry in raw_entries:
        if isinstance(entry, dict):
            normalized.append(dict(entry))
        elif isinstance(entry, str):
            try:
                parsed = json.loads(entry)
                if isinstance(parsed, dict):
                    normalized.append(parsed)
            except Exception:
                pass
    return normalized


async def _post_to_tally_sync(v: Voucher, company: str, host: str, port: int,
                              tally_edu_mode: bool = False, client_obj=None,
                              party_data: dict | None = None, attempt_id=None, recovery=False) -> dict:
    from app.services.linked_tally import company_post_lock, LinkedPostingError
    if getattr(v, "logistics_mode", None) == "linked_notes" and not attempt_id:
        return {"success": False, "error": "A persisted posting claim is required before sending linked stock notes"}
    try:
        async with company_post_lock(client_obj or v, company):
            from app.services.accounting_pipeline import verify_company_identity
            from app.services.native_duplicates import find_native_duplicates
            bound = await verify_company_identity(client_obj, v.voucher_date)
            if not recovery and not v.tally_linked_posting:
                matches = await find_native_duplicates(client_obj, v, bound)
                if matches:
                    return {"success": False, "ambiguous": True,
                            "error": "A matching voucher already exists. Reconcile before posting."}
            return await _post_to_tally_sync_unlocked(v, company, host, port, tally_edu_mode, client_obj, party_data, attempt_id, recovery)
    except ConnectionError:
        return {"success": False, "offline": True, "error": "Company verification unavailable."}
    except (LinkedPostingError, HTTPException) as exc:
        return {"success": False, "ambiguous": recovery, "error": str(exc)}
    except Exception as exc:
        return {"success": False, "ambiguous": True, "error": type(exc).__name__}


async def _post_to_tally_sync_unlocked(v: Voucher, company: str, host: str, port: int,
                              tally_edu_mode=False, client_obj=None, party_data=None, attempt_id=None, recovery=False) -> dict:
    from app.services.posting_controls import PostingBusy
    write_started = False
    try:
        if getattr(v,'accounting_context',None):
            from app.core.database import AsyncSessionLocal
            from app.services.extended_accounting import validate_context,validate_available_application
            async with AsyncSessionLocal() as context_db:
                source=await context_db.get(Document,v.document_id)
                if source is None:raise HTTPException(409,'Extended accounting source is unavailable')
                validate_context(source,client_obj,v)
                if not recovery:await validate_available_application(context_db,source,client_obj,v)
        if not recovery and (v.voucher_type or '').lower() in ('receipt','payment') and client_obj is not None:
            from app.core.database import AsyncSessionLocal
            from app.services.bill_ledger import validate_settlement
            async with AsyncSessionLocal() as settlement_db:
                await validate_settlement(settlement_db,client_obj,v)
        if (v.voucher_type or "").lower() in ("sales", "purchase"):
            from app.models.party import Party
            from app.core.database import AsyncSessionLocal
            async with AsyncSessionLocal() as master_db:
                party = (await master_db.execute(select(Party).where(Party.client_id == v.client_id, Party.name_key == " ".join((v.party_name or "").casefold().split()), Party.sync_status == "verified", Party.synced_company == company))).scalar_one_or_none()
                from app.services.company_setup import accounting_issues
                issues = await accounting_issues(master_db, client_obj, v)
                if issues:
                    return {"success": False, "error": "; ".join(row["message"] for row in issues), "issues": issues}
        from app.api.v1.tally import _build_voucher_xml, _extract_voucher_number, _ensure_ledgers_via_tunnel, _dispatch_payload
        from app.core.tally_routing import route_tally_xml

        entries = _normalize_entries(v.approved_entries or v.ledger_entries or [])
        if not entries:
            return {"success": False, "error": "No ledger entries on this voucher."}

        # An uncertain earlier import may already exist under Tally's native ID.
        # Reconcile before master preparation or any voucher write. Never guess an
        # alteration target or recreate a voucher after an inconclusive read.
        if recovery and getattr(v, "logistics_mode", None) != "linked_notes":
            verification = await _verify_tally_voucher(
                client_obj, company, str(v.id), v.voucher_date, entries=entries,
                narration=v.narration or "", bill_ref=v.bill_ref,
                dispatch_details=getattr(v, "dispatch_details", None),
                reference_invoice=v.reference_invoice, stock_items=v.stock_items,
                invoice_subtype=v.invoice_subtype, voucher_type=v.voucher_type,
                tally_master_id=v.tally_voucher_id,
                delivery_notes=None if v.voucher_type.lower() == "purchase" else v.delivery_notes,
                receipt_notes=normalize_receipt_notes(getattr(v, "receipt_notes", None) or
                    (v.delivery_notes if v.voucher_type.lower() == "purchase" else [])))
            if verification.get("verified"):
                return {"success": True, "tally_voucher_id": verification["tally_master_id"],
                        "verification": verification, "reconciled_existing": True}
            failed = ", ".join(name.replace("_", " ") for name, passed in (verification.get("checks") or {}).items() if not passed)
            return {"success": False, "error": "This entry is in Tally, but these details differ from the approved entry: "
                        f"{failed}. Nothing was written." if failed else
                        "Existing posting could not be reconciled; nothing was written to Tally.",
                    "verification": verification}

        stock_items = _normalize_entries(v.stock_items) if getattr(v, "stock_items", None) else []
        if stock_items and v.voucher_type in ('Credit Note','Debit Note') and not recovery:
            from app.services.return_stock import prepare_return_stock
            from app.core.database import AsyncSessionLocal
            async with AsyncSessionLocal() as return_db:
                source=await return_db.get(Document,v.document_id)
                if source is None:raise HTTPException(409,'The original return source is unavailable')
                fresh=await prepare_return_stock(return_db,source,stock_items,v.voucher_type)
                if fresh!=normalize_stock_items(stock_items,v.voucher_type):
                    raise HTTPException(409,'The return allocation changed after approval')
        invoice_subtype = getattr(v, "invoice_subtype", None) or "accounting_invoice"
        voucher_date = v.voucher_date

        if stock_items and client_obj is not None and getattr(v, "logistics_mode", None) != "linked_notes":
            from app.services.linked_tally import TallyGateway, resolve_inventory_mappings
            from app.services.company_setup import refresh_company
            from app.core.database import AsyncSessionLocal
            async with AsyncSessionLocal() as setup_db:
                saved_client = (await setup_db.execute(select(Client).where(Client.id == client_obj.id))).scalar_one()
                catalog = await refresh_company(setup_db, saved_client)
            details = TradingDetails.model_validate({"invoice_subtype": "item_invoice",
                "stock_items": normalize_stock_items(stock_items, v.voucher_type)})
            details, _, _ = resolve_inventory_mappings(details, catalog,
                (client_obj.tally_inventory_mappings or {}).get(catalog["company_guid"], {}))
            stock_items = [row.model_dump(mode="json") for row in details.stock_items]
            from app.services.linked_tally import verify_direct_stock
            await verify_direct_stock(client_obj, v, details, catalog)

        # Party line carries the bill reference: sales/purchase invoices open a New Ref;
        # credit/debit notes settle the invoice they reverse (Agst Ref).
        _vt0 = (v.voucher_type or "").lower()
        _bill_target = None
        if _vt0 in ("sales", "purchase"):
            _bill_target = v.bill_ref
        elif _vt0 in ("credit note", "debit note"):
            _bill_target = getattr(v, "reference_invoice", None)
        if _bill_target and v.party_name:
            for _e in entries:
                if str(_e.get("ledger_name", "")).strip().lower() == v.party_name.strip().lower() and not _e.get("bill_ref"):
                    _e["bill_ref"] = _bill_target

        cost_centres = {str(e.get("cost_centre") or "").strip() for e in entries + stock_items} - {""}
        if cost_centres:
            from app.services.linked_tally import TallyGateway
            gateway = TallyGateway(client_obj, company, voucher_date, voucher_date)
            for centre in sorted(cost_centres):
                await gateway.object("CostCentre", centre, ["Name"])

        if getattr(v, "logistics_mode", None) == "linked_notes":
            if client_obj is None:
                return {"success": False, "error": "Use the saved client Tally connection for linked notes"}
            await _ensure_ledgers_via_tunnel(company, client_obj, entries, v.voucher_type, party_data=party_data, party_name=v.party_name)
            from app.services.linked_tally import post_linked
            return await post_linked(v, company, client_obj, attempt_id)

        # Route by voucher type when line_items present (Payment/Receipt/Journal/Contra)
        _vt = (v.voucher_type or "").lower()
        if v.line_items and not v.approved_entries and _vt in ("payment", "receipt"):
            xml = _make_payment_xml(v, company, voucher_date)
        elif v.line_items and not v.approved_entries and _vt == "journal":
            xml = _make_journal_xml(v, company, voucher_date)
        elif v.line_items and not v.approved_entries and _vt == "contra":
            xml = _make_contra_xml(v, company, voucher_date)
        else:
            xml = _build_voucher_xml(
                company=company, voucher_type=v.voucher_type, date=voucher_date,
                narration=v.narration or "", entries=entries,
                stock_items=stock_items, invoice_subtype=invoice_subtype,
                reference=v.bill_ref or "", master_id="",
                dispatch=_dispatch_payload(
                    None if _vt == "purchase" else getattr(v, "delivery_notes", None), getattr(v, "dispatch_details", None),
                    normalize_receipt_notes(getattr(v, "receipt_notes", None) or (getattr(v, "delivery_notes", None) if _vt == "purchase" else []))),
            )
        pass
        _effective_client = client_obj if client_obj else type('C', (), {'tally_host': host, 'tally_port': port, 'tenant_id': None, 'id': v.client_id, 'name': company, 'tally_direct_mode': False})()
        await _ensure_ledgers_via_tunnel(company, _effective_client, entries, v.voucher_type or "payment", party_data=party_data, party_name=v.party_name)
        if stock_items:
            from app.services.linked_tally import TallyGateway, inventory_key
            gateway = TallyGateway(_effective_client, company, voucher_date, voucher_date)
            # Return-note posting must validate against the Tally batch masters
            # for these exact stock items. Calling inventory_masters() without
            # names leaves its batch catalog empty, even when Tally has the batch.
            catalog = await gateway.inventory_masters({
                str(item.get("name") or "").strip() for item in stock_items
                if str(item.get("name") or "").strip()
            })
            masters = {inventory_key(row["name"]): row for row in catalog["stock_items"]}
            errors = []
            for item in stock_items:
                master = masters.get(inventory_key(item["name"]))
                if not master: errors.append(f"Match or create {item['name']} in company Tally Setup")
                elif inventory_key(master["unit"]) != inventory_key(item["per"]):
                    errors.append(f"Resolve the unit for {item['name']} in company Tally Setup")
            if errors: raise ValueError("; ".join(errors))
            if (v.voucher_type or '').lower() in ('credit note','debit note'):
                from app.services.linked_tally import inventory_key
                for item in stock_items:
                    if inventory_key(item.get('godown')) not in {inventory_key(g) for g in catalog['godowns']}:
                        raise ValueError('Choose a verified warehouse for every return item')
                    master = masters[inventory_key(item['name'])]
                    item_batches = next((batches for item_name, batches in catalog.get('batches', {}).items()
                                         if inventory_key(item_name) == inventory_key(item['name'])), [])
                    if not item.get('batch'):
                        raise ValueError(f"Choose a Tally batch for return item {item['name']}")
                    if master['batchwise'] and inventory_key(item['batch']) not in {inventory_key(b) for b in item_batches}:
                        raise ValueError(f"Tally did not return batch '{item['batch']}' for {item['name']}; refresh inventory and check the item's batch setup")
                if (v.voucher_type or '').lower() == 'debit note':
                    issues = await gateway.availability_issues([{'number':v.bill_ref or str(v.id),
                        'voucher_type':'Delivery Note','details':{'date':v.voucher_date.isoformat()},'items':stock_items}])
                    if issues: raise ValueError('; '.join(issue['message'] for issue in issues))
            if (v.voucher_type or "").lower() in ("sales", "debit note"):
                balances = await gateway.stock(stock_items)
                for item in stock_items:
                    if Decimal(balances[item["name"]]) < Decimal(str(item["quantity"])):
                        errors.append(f"Insufficient stock for {item['name']}; import reviewed opening inventory or earlier receipts")
            if errors: raise ValueError("; ".join(errors))

        if client_obj is None:
            class _TallyClient:
                def __init__(self, h, p, cid):
                    self.tally_host = h
                    self.tally_port = p
                    self.tenant_id = None
                    self.id = cid
                    self.name = company
                    self.tally_direct_mode = False
            client_obj = _TallyClient(host, port, v.client_id)

        xml = _retag_voucher(xml, str(v.id), False)
        proof = await _verify_tally_voucher(client_obj, company, str(v.id), v.voucher_date,
                                              entries=entries, voucher_type=v.voucher_type)
        if proof.get("reason") != "No exported Tally voucher with the Clearbook remote ID":
            return {"success": False, "ambiguous": True,
                    "error": "The remote identity already exists or absence could not be verified."}
        write_started = True
        response_text = await route_tally_xml(client_obj, xml)

        from app.services.linked_tally import xml_root
        root = xml_root(response_text)
        counts = [n.text.strip() if n.text else "" for n in root.iter("CREATED")]
        if counts != ["1"] or any((n.text or "").strip() != "0"
                                  for tag in ("ALTERED", "DELETED", "IGNORED", "CANCELLED")
                                  for n in root.iter(tag)):
            return {"success": False, "ambiguous": True,
                    "error": "Tally did not confirm a single creation. Reconcile the existing attempt."}
        native = root.findtext(".//LASTVCHID") or root.findtext(".//MASTERID") or ""
        return {"success": True, "tally_voucher_id": native.strip()}

    except PostingBusy as exc:
        return {"success": False, "busy": True, "error": str(exc)}
    except HTTPException as exc:
        return {"success": False, "error": str(exc.detail)}
    except ConnectionError as e:
        if write_started and not getattr(e, "write_not_sent", False):
            return {"success": False, "ambiguous": True, "error": str(e)}
        return {"success": False, "offline": True, "error": str(e)}
    except Exception as e:
        if write_started:
            return {"success": False, "ambiguous": True, "error": str(e)}
        return {"success": False, "error": str(e)}


QUEUED_MESSAGE_STATUS = "queued_for_tally"
QUEUED_MESSAGE = (
    "Tally PC is offline. The voucher is saved and will post to Tally automatically "
    "when the PC is back and Tally is open."
)


async def _queue_for_tally(db, v: Voucher, tally_result: dict) -> dict:
    """Park a voucher that could not reach Tally; it posts when the PC is back."""
    v.status = QUEUED_MESSAGE_STATUS
    v.tally_post_started_at = None
    v.queued_at = datetime.utcnow()
    v.queue_alert_sent_at = None
    v.updated_at = datetime.utcnow()
    await audit_log(db, "voucher", v.id, "queued_for_tally", client_id=v.client_id,
                    tenant_id=v.tenant_id, details={"attempt_id": v.tally_post_attempt_id, "reason": "offline before dispatch"})
    await db.commit()
    return {"success": False, "queued": True, "message": QUEUED_MESSAGE, "error": tally_result.get("error", "")}



async def _verify_tally_voucher(client_obj, company: str, voucher_id: str, voucher_date,
                                entries=None, narration: str = "", voucher_number: str | None = None,
                                bill_ref: str | None = None, reference_invoice: str | None = None,
                                stock_items=None, delivery_notes=None, invoice_subtype=None, receipt_notes=None,
                                tally_master_id=None, voucher_type=None, validation_only=False, dispatch_details=None) -> dict:
    """Read back a posted voucher and compare identity, date, narration, ledgers, values and bill refs."""
    if not voucher_id or client_obj is None or voucher_date is None:
        return {"verified": False, "reason": "Missing Tally connection or voucher identity"}
    try:
        from app.core.tally_routing import route_tally_xml
        from app.api.v1.tally import _xml_escape
        from app.services.linked_tally import xml_root
        from decimal import Decimal
        import calendar as _cal
        from datetime import date as _date

        # Window covers the posting date (EDU mode posts the previous month's last day).
        first_this = voucher_date.replace(day=1)
        prev_last = first_this.replace(day=1).fromordinal(first_this.toordinal() - 1)
        window_from = prev_last.replace(day=1)
        window_to = _date(voucher_date.year, voucher_date.month,
                          _cal.monthrange(voucher_date.year, voucher_date.month)[1])

        xml = f"""<ENVELOPE>
  <HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>CBVoucherReadback</ID></HEADER>
  <BODY><DESC>
      <STATICVARIABLES>
        <SVCURRENTCOMPANY>{_xml_escape(company)}</SVCURRENTCOMPANY>
        <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
        <SVFROMDATE>{window_from.strftime("%Y%m%d")}</SVFROMDATE>
        <SVTODATE>{window_to.strftime("%Y%m%d")}</SVTODATE>
      </STATICVARIABLES>
      <TDL><TDLMESSAGE><COLLECTION NAME="CBVoucherReadback"><TYPE>Voucher</TYPE>
      <FETCH>*,AllLedgerEntries.*,LedgerEntries.*,AllInventoryEntries.*,AllInventoryEntries.AccountingAllocations.*,AllInventoryEntries.BatchAllocations.*,InvoiceDelNotes.*</FETCH>
      </COLLECTION></TDLMESSAGE></TDL>
  </DESC></BODY>
</ENVELOPE>"""
        # An entry that was just sent is on its own date. Read that day first, and the whole window only when it is not there.
        root = None
        if tally_master_id and not validation_only:
            day = voucher_date.strftime("%Y%m%d")
            narrow = xml.replace(f"<SVFROMDATE>{window_from:%Y%m%d}<", f"<SVFROMDATE>{day}<").replace(
                f"<SVTODATE>{window_to:%Y%m%d}<", f"<SVTODATE>{day}<").replace("      </COLLECTION></TDLMESSAGE>",
                '      <FILTER>CBReadbackDay</FILTER></COLLECTION><SYSTEM TYPE="Formulae" NAME="CBReadbackDay">'
                '$Date &gt;= ##SVFromDate AND $Date &lt;= ##SVToDate</SYSTEM></TDLMESSAGE>')
            found = xml_root(await route_tally_xml(client_obj, narrow))
            if any(voucher_id in (n.get("REMOTEID"), n.findtext("REMOTEID"), n.findtext("GUID"))
                   or (n.findtext("MASTERID") or "").strip() == str(tally_master_id) for n in found.iter("VOUCHER")):
                root = found
        if root is None:
            root = xml_root(await route_tally_xml(client_obj, xml))
        if len([n for n in root.iter() if n.tag.rsplit("}",1)[-1].upper() == "COLLECTION"]) != 1:
            return {"verified": False, "reason": "No collection to verify the remote ID"}
        candidates = [node for collection in root.iter() if collection.tag.rsplit("}", 1)[-1].upper() == "COLLECTION"
                      for node in collection if node.tag.rsplit("}", 1)[-1].upper() == "VOUCHER"]
        def local_child_text(parent, name):
            found = next((child for child in parent
                          if child.tag.rsplit("}", 1)[-1].upper() == name.upper()), None)
            return (found.text or "").strip() if found is not None else ""
        matches = [item for item in candidates if
                     item.attrib.get("REMOTEID", "") == voucher_id or
                     local_child_text(item, "REMOTEID") == voucher_id or
                     local_child_text(item, "GUID") == voucher_id]
        identity_source = "clearbook_id"
        if not matches and tally_master_id and str(tally_master_id).isdigit():
            # Legacy imports may have lost REMOTEID. LASTVCHID is a master ID,
            # not a voucher number. Only use it within the verified company GUID.
            company_guid = (getattr(client_obj, "tally_setup", None) or {}).get("company_guid")
            if company_guid:
                matches = [item for item in candidates
                           if local_child_text(item, "MASTERID") == str(tally_master_id)
                           and local_child_text(item, "GUID").startswith(company_guid + "-")]
                identity_source = "tally_master_id_and_company_guid"
        if not matches:
            if any(not (n.get("REMOTEID") or local_child_text(n, "GUID") or local_child_text(n, "REMOTEID")
                        or local_child_text(n, "MASTERID")) for n in candidates):
                return {"verified": False, "reason": "Incomplete remote ID evidence in voucher collection"}
            return {"verified": False, "reason": "No exported Tally voucher with the Clearbook remote ID"}
        if len(matches) != 1:
            return {"verified": False, "reason": "Multiple Tally vouchers match the saved posting identity"}
        node = matches[0]
        def child_text(parent, name):
            found = next((child for child in parent
                          if child.tag.rsplit("}", 1)[-1].upper() == name.upper()), None)
            return (found.text or "").strip() if found is not None else ""
        checks = {"voucher_identity": True}
        if voucher_type:
            checks["voucher_type"] = child_text(node, "VOUCHERTYPENAME").casefold() == voucher_type.casefold()
        tally_date = child_text(node, "DATE")
        checks["date"] = tally_date == voucher_date.strftime("%Y%m%d")
        # The invoice builder adds dispatch and note details to the narration. Compare what was sent.
        from app.api.v1.tally import _apply_dispatch, _dispatch_payload
        sent, _ = _apply_dispatch(narration, _dispatch_payload(delivery_notes, dispatch_details, receipt_notes=receipt_notes))
        allowed = {" ".join(sent.split())}
        if (voucher_type or "").casefold() not in ("sales", "purchase", "credit note", "debit note"):
            allowed.add(" ".join(narration.split()))
        checks["narration"] = " ".join(child_text(node, "NARRATION").split()) in allowed
        expected: dict[str, float] = {}
        expected_signed: dict[str, float] = {}
        for entry in entries or []:
            name = str(entry.get("ledger_name") or "").strip().casefold()
            if name:
                expected[name] = expected.get(name, 0.0) + abs(float(entry.get("amount") or 0))
                expected_signed[name] = expected_signed.get(name, 0.0) + float(entry.get("amount") or 0) * (-1 if entry.get("is_debit") else 1)
        actual: dict[str, float] = {}
        actual_signed: dict[str, float] = {}
        actual_refs = set()
        # Native exports may include original rows AND their combined projection.
        # Select one financial representation; require any second view to agree.
        from collections import Counter
        direct = node.findall("LEDGERENTRIES.LIST")
        projection = node.findall("ALLLEDGERENTRIES.LIST")
        allocations = node.findall("ALLINVENTORYENTRIES.LIST/ACCOUNTINGALLOCATIONS.LIST")
        populated = lambda row: bool(child_text(row, "LEDGERNAME") or child_text(row, "AMOUNT"))
        if any(populated(row) for row in direct):
            financial_rows = direct + allocations
        else:
            names = {child_text(row, "LEDGERNAME").casefold() for row in projection if populated(row)}
            financial_rows = projection + [row for row in allocations
                                          if child_text(row, "LEDGERNAME").casefold() not in names]

        def financial_signature(rows):
            totals, bills = {}, Counter()
            for row in rows:
                ledger, amount = child_text(row, "LEDGERNAME").casefold(), child_text(row, "AMOUNT")
                if not ledger and not amount:
                    continue
                if not ledger or not amount:
                    raise ValueError("Incomplete native ledger row")
                totals[ledger] = totals.get(ledger, Decimal(0)) + Decimal(amount.replace(",", ""))
                for bill in row.findall("BILLALLOCATIONS.LIST"):
                    ref, kind, value = (child_text(bill, key) for key in ("NAME", "BILLTYPE", "AMOUNT"))
                    if any((ref, kind, value)):
                        bills[(ref.casefold(), kind.casefold(), Decimal(value.replace(",", "")))] += 1
            return totals, bills

        financial_signature(financial_rows)  # Reject partially populated rows.
        checks["ledger_export_views_agree"] = (
            financial_signature(financial_rows) == financial_signature(projection)
            if any(populated(row) for row in direct) and any(populated(row) for row in projection) else True)
        for entry in financial_rows:
            if populated(entry):
                ledger = child_text(entry, "LEDGERNAME").casefold()
                amount_text = child_text(entry, "AMOUNT")
                if ledger and amount_text:
                    actual[ledger] = actual.get(ledger, 0.0) + abs(float(amount_text.replace(",", "")))
                    actual_signed[ledger] = actual_signed.get(ledger, 0.0) + float(amount_text.replace(",", ""))
            for bill in entry.findall("BILLALLOCATIONS.LIST"):
                ref = child_text(bill, "NAME")
                if ref:
                    actual_refs.add(ref.casefold())
        checks["ledger_amounts"] = actual.keys() == expected.keys() and all(abs(actual.get(name, -1) - amount) <= 0.01 for name, amount in expected.items())
        checks["active_posting"] = all(child_text(node, k).casefold() not in ("yes","true","1")
                                       for k in ("ISCANCELLED","ISOPTIONAL","ISDELETED"))
        if validation_only:
            # A benchmark must not silently accept rounding, split or duplicate lines.
            checks["exact_journal_lines"] = Counter(
                (child_text(row,"LEDGERNAME"),Decimal(child_text(row,"AMOUNT").replace(",","")))
                for row in financial_rows if populated(row)
            ) == Counter((e["ledger_name"].strip(),Decimal(str(e["amount"]))*(-1 if e["is_debit"] else 1))
                         for e in entries or [])
        checks["debit_credit_direction"] = all(abs(actual_signed.get(name, 0) - amount) <= 0.01 for name, amount in expected_signed.items())
        bill_allocation_types = {"sales", "purchase", "credit note", "debit note", "payment", "receipt"}
        journal_allocations=(voucher_type or '').casefold()=='journal' and any(e.get('bill_type') for e in entries or [])
        expects_bill_allocations = (voucher_type or "").casefold() in bill_allocation_types or journal_allocations
        expected_refs = ({str(entry.get("bill_ref")).strip().casefold() for entry in entries or [] if entry.get("bill_ref")}
                         if expects_bill_allocations else set())
        expected_bill = (reference_invoice or bill_ref) if expects_bill_allocations and not journal_allocations else None
        if expected_bill:
            expected_refs.add(str(expected_bill).strip().casefold())
        checks["bill_references"] = expected_refs.issubset(actual_refs)
        allocated=[e for e in entries or [] if e.get('bill_ref')]
        if allocated and expects_bill_allocations:
            from collections import defaultdict
            wanted=defaultdict(Decimal);found=defaultdict(Decimal)
            for e in allocated:
                key=(e['ledger_name'].strip().casefold(),e['bill_ref'].strip().casefold())
                wanted[key]+=Decimal(str(e['amount']))*(-1 if e.get('is_debit') else 1)
            for row in financial_rows:
                ledger=child_text(row,'LEDGERNAME').strip().casefold()
                for bill in row.findall('BILLALLOCATIONS.LIST'):
                    name=child_text(bill,'NAME').strip().casefold();value=child_text(bill,'AMOUNT')
                    if not name and not value:continue  # Native empty-list placeholder.
                    if not name or not value:raise ValueError('Incomplete native bill allocation')
                    key=(ledger,name)
                    found[key]+=Decimal(value.replace(',',''))
            checks['bill_allocation_amounts']=wanted==found
        if invoice_subtype:
            # Match the XML builder: only invoice-capable voucher types use
            # invoice mode. Document extraction also saves accounting_invoice
            # on payments/receipts, which must remain accounting vouchers.
            mode_type = (voucher_type or child_text(node, "VOUCHERTYPENAME")).casefold()
            expects_invoice = invoice_subtype != "as_voucher" and mode_type in (
                "sales", "purchase", "credit note", "debit note")
            checks["invoice_mode"] = (child_text(node, "ISINVOICE").lower() == "yes") == expects_invoice
        if stock_items:
            from app.services.trading_details import verify_stock_readback
            checks["stock_quantities_rates_units_allocations"] = verify_stock_readback(node, stock_items, voucher_type=voucher_type)
        if delivery_notes or receipt_notes:
            from app.services.trading_details import verify_dispatch_readback
            checks["delivery_receipt_references_and_transport"] = verify_dispatch_readback(node, delivery_notes, receipt_notes)
        return {"verified": all(checks.values()), "checks": checks,
                "identity_source": identity_source, "tally_master_id": child_text(node, "MASTERID"),
                "tally_voucher_number": child_text(node, "VOUCHERNUMBER")}
    except Exception as exc:
        return {"verified": False, "reason": f"Tally read-back failed: {type(exc).__name__}"}


# -- Serializer --------------------------------------------------------------

def _voucher_to_dict(v: Voucher) -> dict:
    display_status = "posted_to_tally" if v.status == "synced_to_tally" else v.status
    return {
        "id": v.id,
        "client_id": v.client_id,
        "document_id": v.document_id,
        "replaces_voucher_id": v.replaces_voucher_id,
        "voucher_type": v.voucher_type,
        "voucher_number": getattr(v, "voucher_number", None),
        "date": v.voucher_date.isoformat() if v.voucher_date else None,
        "voucher_date": v.voucher_date.isoformat() if v.voucher_date else None,
        "party_name": v.party_name,
        "narration": v.narration,
        "declared_side": v.declared_side,
        "reference_number": v.bill_ref,
        "total_amount": float(v.amount) if v.amount else 0,
        "amount": float(v.amount) if v.amount else 0,
        "tax_amount": float(v.tax_amount) if v.tax_amount else 0,
        "currency": getattr(v, "currency", "AED"),
        "accounting_context": getattr(v,"accounting_context",None),
        "invoice_subtype": getattr(v, "invoice_subtype", None) or "accounting_invoice",
        "stock_items": getattr(v, "stock_items", None) or [],
        "dispatch_details": getattr(v, "dispatch_details", None),
        "delivery_notes": getattr(v, "delivery_notes", None) or [],
        "receipt_notes": getattr(v, "receipt_notes", None) or [],
        "logistics_mode": getattr(v, "logistics_mode", None) or "references_only",
        "tally_linked_posting": getattr(v, "tally_linked_posting", None),
        "reference_invoice": getattr(v, "reference_invoice", None),
        "party_address": getattr(v, "party_address", None),
        "ai_suggested_data": {"entries": v.ledger_entries or [], "voucher_type": v.voucher_type, "narration": v.narration},
        "ledger_entries": v.ledger_entries or [],
        "approved_entries": getattr(v, "approved_entries", None),
        "status": display_status,
        "raw_status": v.status,
        "approved_by": getattr(v, "approved_by", None),
        "approved_at": v.approved_at.isoformat() if getattr(v, "approved_at", None) else None,
        "rejection_reason": getattr(v, "rejection_reason", None),
        "tally_voucher_id": getattr(v, "tally_voucher_id", None),
        "review_flags": getattr(v, "review_flags", None) or [],
        "tally_company": getattr(v, "tally_company", None),
        "tally_sync_at": v.tally_sync_at.isoformat() if getattr(v, "tally_sync_at", None) else None,
        "tally_post_started_at": v.tally_post_started_at.isoformat() if getattr(v, "tally_post_started_at", None) else None,
        "tally_post_attempt_id": getattr(v, "tally_post_attempt_id", None),
        "tally_verified_at": v.tally_verified_at.isoformat() if getattr(v, "tally_verified_at", None) else None,
        "tally_verification": v.tally_verification,
        "created_at": v.created_at.isoformat() if v.created_at else None,
        "updated_at": v.updated_at.isoformat() if v.updated_at else None,
    }


@router.post("/{voucher_id}/submit")
async def submit_voucher(
    voucher_id: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Submit a draft voucher for approval."""
    result = await db.execute(select(Voucher).filter(Voucher.id == voucher_id).with_for_update())
    voucher = result.scalar_one_or_none()
    tid = tenant_filter(user)
    if not voucher or (tid and voucher.tenant_id != tid):
        raise HTTPException(404, "Voucher not found")
    if voucher.status != "draft":
        raise HTTPException(400, f"Cannot submit voucher with status '{voucher.status}'")
    # A multi-delivery sales item invoice represents physical stock movements.
    # Do not let it enter approval until the source delivery notes have been
    # matched and their quantities reconcile to the invoice.
    if (voucher.voucher_type or "").lower() == "sales" and voucher.invoice_subtype == "item_invoice" and voucher.document_id:
        source = (await db.execute(select(Document).where(
            Document.id == voucher.document_id,
            Document.tenant_id == voucher.tenant_id,
            Document.client_id == voucher.client_id,
        ))).scalar_one_or_none()
        extracted = (source.extracted_data or {}) if source else {}
        headers = extracted.get("delivery_notes") or []
        if len(headers) > 1:
            notes = voucher.delivery_notes or []
            complete = (voucher.logistics_mode == "linked_notes" and notes and
                        all(note.get("allocations") for note in notes))
            if not complete:
                expected = [str(note.get("delivery_note_no") or note.get("number") or "").strip()
                            for note in headers if isinstance(note, dict)]
                expected = [number for number in expected if number]
                detail = "Upload or link the delivery note documents before approval"
                if expected:
                    detail += ": " + ", ".join(expected)
                detail += ". Clearbook will read and allocate the delivered quantities automatically."
                raise HTTPException(409, detail)
    if voucher.document_id and voucher.voucher_type in ("Receipt", "Payment"):
        source = (await db.execute(select(Document).where(
            Document.id == voucher.document_id,
            Document.tenant_id == voucher.tenant_id,
            Document.client_id == voucher.client_id,
        ))).scalar_one_or_none()
        if source:
            from app.services.settlement_narration import corrected_draft_narration
            narration = corrected_draft_narration(voucher, {
                **(source.extracted_data or {}), **(source.corrections or {})})
            if narration:
                previous = voucher.narration
                voucher.narration = narration
                await audit_log(db, "voucher", voucher.id, "narration_generated",
                                client_id=voucher.client_id, tenant_id=voucher.tenant_id,
                                actor=user.email,
                                details={"previous": previous, "current": narration,
                                         "reason": "settlement_counterparty"})
    voucher.status = "pending_approval"
    voucher.updated_at = datetime.utcnow()
    await db.commit()
    await db.refresh(voucher)
    return _voucher_to_dict(voucher)


# â”€â”€ Outstanding (bill-by-bill) â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

class SettleRequest(BaseModel):
    settled_ref: str
    settled_date: Optional[str] = None


def _outstanding_dict(v: Voucher, outstanding: Optional[float] = None):
    return {
        "id": v.id,
        "voucher_type": v.voucher_type,
        "voucher_number": v.voucher_number,
        "voucher_date": v.voucher_date.isoformat() if v.voucher_date else None,
        "party_name": v.party_name,
        "amount": float(v.amount or 0),
        "outstanding": round(float(v.amount or 0) if outstanding is None else outstanding, 2),
        "tax_amount": float(v.tax_amount or 0),
        "narration": v.narration,
        "reference_number": v.bill_ref,
        "status": v.status,
        "is_settled": (float(v.amount or 0) if outstanding is None else outstanding) <= 0.005,
        "settled_ref": v.settled_ref,
        "settled_date": v.settled_date.isoformat() if v.settled_date else None,
    }


@router.get("/outstanding/{client_id}")
async def get_outstanding(
    client_id: str,
    include_settled: bool = False,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    from app.services.bill_ledger import bill_rows
    from app.api.v1.company_setup import scoped_client
    client = await scoped_client(client_id, db, user)
    rows = await bill_rows(db,client,date.today())
    return [{"id":r["voucher_id"],"voucher_type":"Sales" if r["side"]=="ar" else "Purchase",
        "voucher_number":r["reference"],"voucher_date":str(r["invoice_date"]),"party_name":r["party"],
        "amount":float(r["amount"]),"outstanding":float(r["outstanding"]),"tax_amount":0,
        "reference_number":r["reference"],"status":"verified", "source":r["source"],
        "is_settled":abs(r["outstanding"])<=Decimal("0.005"),"narration":"Verified bill ledger",
        "settled_ref":None,"settled_date":None} for r in rows if include_settled or abs(r["outstanding"])>Decimal("0.005")]


@router.post("/{voucher_id}/settle")
async def settle_voucher(
    voucher_id: str,
    req: SettleRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Mark a voucher as settled (payment received/made)."""
    result = await db.execute(select(Voucher).filter(Voucher.id == voucher_id))
    voucher = result.scalar_one_or_none()
    if not voucher:
        raise HTTPException(404, "Voucher not found")
    tid = tenant_filter(user)
    if tid and voucher.tenant_id != tid:
        raise HTTPException(403, "Access denied")
    ref = (voucher.bill_ref or voucher.voucher_number or "").strip().casefold()
    if not ref:
        raise HTTPException(400, "This invoice has no bill reference and cannot be marked settled safely.")
    result = await db.execute(select(Voucher).where(
        Voucher.client_id == voucher.client_id,
        Voucher.tenant_id == voucher.tenant_id,
        Voucher.tally_verified_at.is_not(None),
        Voucher.status.in_(["synced_to_tally", "posted_to_tally"]),
    ))
    allocated = 0.0
    for settlement in result.scalars().all():
        vtype = (settlement.voucher_type or "").strip().lower()
        if vtype not in {"receipt", "payment", "credit note", "credit_note"}:
            continue
        if (settlement.party_name or "").strip().casefold() != (voucher.party_name or "").strip().casefold():
            continue
        entries = settlement.approved_entries or settlement.ledger_entries or []
        for entry in entries:
            entry_ref = str(entry.get("bill_ref") or "").strip().casefold()
            is_party_line = str(entry.get("ledger_name") or "").strip().casefold() == (voucher.party_name or "").strip().casefold()
            if entry_ref == ref or (vtype in {"credit note", "credit_note"} and not entry_ref and is_party_line and (settlement.reference_invoice or "").strip().casefold() == ref):
                allocated += float(entry.get("amount") or 0)
    if allocated + 0.01 < float(voucher.amount or 0):
        raise HTTPException(409, f"Verified bill allocations cover {allocated:.2f} of {float(voucher.amount or 0):.2f}. Post and verify the remaining amount before marking this invoice settled.")
    voucher.is_settled = True
    voucher.settled_ref = req.settled_ref
    voucher.settled_date = (
        date.fromisoformat(req.settled_date) if req.settled_date
        else datetime.utcnow().date()
    )
    voucher.updated_at = datetime.utcnow()
    await db.commit()
    return _outstanding_dict(voucher, 0.0)


# â”€â”€ Tally XML builders for Payment / Receipt / Journal / Contra â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def _tally_date(d) -> str:
    from datetime import date as _d
    if isinstance(d, _d):
        return d.strftime("%Y%m%d")
    return str(d).replace("-", "") if d else ""


def _make_payment_xml(v, company: str, voucher_date=None) -> str:
    items = v.line_items or []
    lines_xml = ""
    for item in items:
        ledger = item.get("ledger", "")
        amount = float(item.get("amount", 0))
        typ = item.get("type", "debit")
        is_positive = "Yes" if typ == "debit" else "No"
        tally_amount = -amount if typ == "debit" else amount
        bill_xml = ""
        if v.bill_ref and item.get("is_party"):
            bill_xml = f"""
              <BILLALLOCATIONS.LIST>
                <NAME>{v.bill_ref}</NAME>
                <BILLTYPE>Agst Ref</BILLTYPE>
                <AMOUNT>{tally_amount:.2f}</AMOUNT>
              </BILLALLOCATIONS.LIST>"""
        lines_xml += f"""
            <ALLLEDGERENTRIES.LIST>
              <LEDGERNAME>{ledger}</LEDGERNAME>
              <ISDEEMEDPOSITIVE>{is_positive}</ISDEEMEDPOSITIVE>
              <AMOUNT>{tally_amount:.2f}</AMOUNT>{bill_xml}
            </ALLLEDGERENTRIES.LIST>"""
    vtype = v.voucher_type
    return f"""<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>
  <BODY><IMPORTDATA>
    <REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME>
      <STATICVARIABLES><SVCURRENTCOMPANY>{company}</SVCURRENTCOMPANY></STATICVARIABLES>
    </REQUESTDESC>
    <REQUESTDATA><TALLYMESSAGE xmlns:UDF="TallyUDF">
      <VOUCHER VCHTYPE="{vtype}" ACTION="Create" OBJVIEW="Accounting Voucher View">
        <DATE>{_tally_date(voucher_date or v.voucher_date)}</DATE>
        <VOUCHERTYPENAME>{vtype}</VOUCHERTYPENAME>
        <VOUCHERNUMBER>{v.voucher_number or ""}</VOUCHERNUMBER>
        <NARRATION>{v.narration or ""}</NARRATION>
        {lines_xml}
      </VOUCHER>
    </TALLYMESSAGE></REQUESTDATA>
  </IMPORTDATA></BODY></ENVELOPE>"""


def _make_journal_xml(v, company: str, voucher_date=None) -> str:
    items = v.line_items or []
    lines_xml = ""
    for item in items:
        ledger = item.get("ledger", "")
        amount = float(item.get("amount", 0))
        typ = item.get("type", "debit")
        is_positive = "Yes" if typ == "debit" else "No"
        tally_amount = -amount if typ == "debit" else amount
        lines_xml += f"""
            <ALLLEDGERENTRIES.LIST>
              <LEDGERNAME>{ledger}</LEDGERNAME>
              <ISDEEMEDPOSITIVE>{is_positive}</ISDEEMEDPOSITIVE>
              <AMOUNT>{tally_amount:.2f}</AMOUNT>
            </ALLLEDGERENTRIES.LIST>"""
    return f"""<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>
  <BODY><IMPORTDATA>
    <REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME>
      <STATICVARIABLES><SVCURRENTCOMPANY>{company}</SVCURRENTCOMPANY></STATICVARIABLES>
    </REQUESTDESC>
    <REQUESTDATA><TALLYMESSAGE xmlns:UDF="TallyUDF">
      <VOUCHER VCHTYPE="Journal" ACTION="Create" OBJVIEW="Accounting Voucher View">
        <DATE>{_tally_date(voucher_date or v.voucher_date)}</DATE>
        <VOUCHERTYPENAME>Journal</VOUCHERTYPENAME>
        <VOUCHERNUMBER>{v.voucher_number or ""}</VOUCHERNUMBER>
        <NARRATION>{v.narration or ""}</NARRATION>
        {lines_xml}
      </VOUCHER>
    </TALLYMESSAGE></REQUESTDATA>
  </IMPORTDATA></BODY></ENVELOPE>"""


def _make_contra_xml(v, company: str, voucher_date=None) -> str:
    items = v.line_items or []
    lines_xml = ""
    for item in items:
        ledger = item.get("ledger", "")
        amount = float(item.get("amount", 0))
        typ = item.get("type", "debit")
        is_positive = "Yes" if typ == "debit" else "No"
        tally_amount = -amount if typ == "debit" else amount
        lines_xml += f"""
            <ALLLEDGERENTRIES.LIST>
              <LEDGERNAME>{ledger}</LEDGERNAME>
              <ISDEEMEDPOSITIVE>{is_positive}</ISDEEMEDPOSITIVE>
              <AMOUNT>{tally_amount:.2f}</AMOUNT>
            </ALLLEDGERENTRIES.LIST>"""
    return f"""<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>
  <BODY><IMPORTDATA>
    <REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME>
      <STATICVARIABLES><SVCURRENTCOMPANY>{company}</SVCURRENTCOMPANY></STATICVARIABLES>
    </REQUESTDESC>
    <REQUESTDATA><TALLYMESSAGE xmlns:UDF="TallyUDF">
      <VOUCHER VCHTYPE="Contra" ACTION="Create" OBJVIEW="Accounting Voucher View">
        <DATE>{_tally_date(voucher_date or v.voucher_date)}</DATE>
        <VOUCHERTYPENAME>Contra</VOUCHERTYPENAME>
        <VOUCHERNUMBER>{v.voucher_number or ""}</VOUCHERNUMBER>
        <NARRATION>{v.narration or ""}</NARRATION>
        {lines_xml}
      </VOUCHER>
    </TALLYMESSAGE></REQUESTDATA>
  </IMPORTDATA></BODY></ENVELOPE>"""


# â”€â”€ Manual voucher create â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

class LineItemReq(BaseModel):
    ledger: str
    type: str
    amount: float
    is_party: bool = False

class ManualVoucherReq(BaseModel):
    voucher_type: str
    voucher_number: str
    voucher_date: str
    narration: str = ""
    line_items: list[LineItemReq]
    bill_ref: str = ""
    bill_party: str = ""
    template_name: str = ""


@router.post("/manual/{client_id}")
async def create_manual_voucher(
    client_id: str,
    req: ManualVoucherReq,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_user)
):
    from datetime import date
    result = await db.execute(
        select(Client).where(Client.id == client_id, Client.tenant_id == current_user.tenant_id)
    )
    client = result.scalar_one_or_none()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    debits = sum(i.amount for i in req.line_items if i.type == "debit")
    credits_ = sum(i.amount for i in req.line_items if i.type == "credit")
    if abs(debits - credits_) > 0.01:
        raise HTTPException(status_code=400,
            detail=f"Does not balance: Dr {debits:.2f} Cr {credits_:.2f}")
    vdate = date.fromisoformat(req.voucher_date)
    v = Voucher(
        tenant_id=current_user.tenant_id,
        client_id=client_id,
        voucher_type=req.voucher_type,
        voucher_number=req.voucher_number,
        voucher_date=vdate,
        narration=req.narration,
        amount=debits,
        tax_amount=0,
        status="draft",
        created_by=current_user.email,
        party_name=req.bill_party or next((i.ledger for i in req.line_items if i.is_party), None),
        ledger_entries=[{"ledger_name": i.ledger, "amount": i.amount, "is_debit": i.type == "debit", "bill_ref": req.bill_ref if i.is_party else None} for i in req.line_items],
        line_items=[i.dict() for i in req.line_items],
        bill_ref=req.bill_ref or None,
        bill_party=req.bill_party or None,
        template_name=req.template_name or None,
        is_recurring=bool(req.template_name),
    )
    db.add(v)
    await db.commit()
    await db.refresh(v)
    return _outstanding_dict(v)


@router.get("/templates/{client_id}")
async def list_voucher_templates(
    client_id: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_user)
):
    result = await db.execute(
        select(Voucher).where(
            Voucher.tenant_id == current_user.tenant_id,
            Voucher.client_id == client_id,
            Voucher.is_recurring == True
        ).order_by(Voucher.created_at.desc())
    )
    templates = result.scalars().all()
    return [_outstanding_dict(t) for t in templates]


@router.post("/from-template/{voucher_id}")
async def create_from_template(
    voucher_id: str,
    new_date: str,
    new_ref: str = "",
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_user)
):
    from datetime import date
    result = await db.execute(
        select(Voucher).where(
            Voucher.id == voucher_id,
            Voucher.tenant_id == current_user.tenant_id,
            Voucher.is_recurring == True
        )
    )
    tpl = result.scalar_one_or_none()
    if not tpl:
        raise HTTPException(status_code=404, detail="Template not found")
    v = Voucher(
        tenant_id=current_user.tenant_id,
        client_id=tpl.client_id,
        voucher_type=tpl.voucher_type,
        voucher_number=new_ref or tpl.voucher_number,
        voucher_date=date.fromisoformat(new_date),
        narration=tpl.narration,
        amount=tpl.amount,
        tax_amount=0,
        status="draft",
        created_by=current_user.email,
        party_name=tpl.party_name,
        ledger_entries=tpl.approved_entries or tpl.ledger_entries or [{"ledger_name": i.get("ledger"), "amount": i.get("amount"), "is_debit": i.get("type") == "debit"} for i in tpl.line_items or []],
        line_items=tpl.line_items,
        bill_ref=None,
        bill_party=None,
        is_recurring=False,
    )
    db.add(v)
    await db.commit()
    await db.refresh(v)
    return _outstanding_dict(v)


async def _check_bank_statement_match(db, v):
    """Clearance is a reconciliation outcome, never a prerequisite to a valid payment.

    The bank reconciliation service independently validates verified postings,
    statement matches and evidenced outstanding items before period sign-off.
    """
    return None


DeliveryNoteItem = DeliveryNote

class DeliveryNotesRequest(BaseModel):
    expected_updated_at: datetime
    delivery_notes: list[DeliveryNoteItem] = Field(max_length=100)


@router.put("/{voucher_id}/delivery-notes")
async def set_delivery_notes(voucher_id: str, req: DeliveryNotesRequest, db: AsyncSession = Depends(get_db),
                             user: User = Depends(get_current_user)):
    """Edit sales note references before approval; posted vouchers cannot be edited."""
    result = await db.execute(select(Voucher).filter(Voucher.id == voucher_id).with_for_update())
    v = result.scalar_one_or_none()
    if not v:
        raise HTTPException(404, "Voucher not found")
    tid = tenant_filter(user)
    if tid and v.tenant_id != tid:
        raise HTTPException(404, "Voucher not found")
    if v.status not in ("draft", "pending_approval"):
        raise HTTPException(409, "Delivery details are locked after approval. Revise the voucher through the controlled correction workflow.")
    if v.updated_at != req.expected_updated_at:
        raise HTTPException(409, "This voucher changed in another session. Reload before saving")
    if (v.voucher_type or "").lower() != "sales":
        raise HTTPException(422, "Use purchase receipt details for purchases; delivery notes apply to sales")
    previous_count = len(v.delivery_notes or [])
    try:
        details = _trading_details(v).model_dump(mode="json")
        details["delivery_notes"] = [d.model_dump(mode="json") for d in req.delivery_notes]
        v.delivery_notes = TradingDetails.model_validate(details).model_dump(mode="json")["delivery_notes"]
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    v.status = "draft"
    v.approved_entries = None
    v.tally_verified_at = None
    v.tally_verification = None
    v.updated_at = datetime.utcnow()
    await audit_log(db, "voucher", v.id, "delivery_notes_updated", client_id=v.client_id,
                    actor=user.email, tenant_id=v.tenant_id,
                    details={"previous_count": previous_count, "current_count": len(v.delivery_notes)})
    await db.commit()
    return {"success": True, "count": len(v.delivery_notes)}


async def _check_credit_note_reference(db, v):
    """A credit/debit note must reverse an invoice of the same client, and cannot exceed
    what is still open on that invoice."""
    from sqlalchemy import func
    vt = (v.voucher_type or "").lower()
    if vt not in ("credit note", "debit note"):
        return None
    ref = (getattr(v, "reference_invoice", None) or "").strip()
    if not ref:
        return "A credit note needs the original invoice number before it can be approved."
    if getattr(v,'document_id',None):
        source = (await db.execute(select(Document).where(Document.id==v.document_id,
            Document.client_id==v.client_id,Document.tenant_id==v.tenant_id))).scalar_one_or_none()
        from app.services.return_review import price_only
        if source and (source.extracted_data or {}).get('invoice_subtype')=='item_invoice' and not v.stock_items and not price_only(source):
            return 'This source is a physical return. Restore its stock lines before approval.'
        if source and v.stock_items:
            from app.services.return_stock import prepare_return_stock
            try:
                proved=await prepare_return_stock(db,source,normalize_stock_items(v.stock_items,v.voucher_type),v.voucher_type)
                current=[StockLine.model_validate(row).model_dump(mode='json') for row in normalize_stock_items(v.stock_items,v.voucher_type)]
                if proved != current:
                    return 'Return stock locations differ from the supporting note. Review the source movement.'
            except (ValueError,HTTPException) as exc:
                return str(getattr(exc,'detail',exc))
    orig_type = "sales" if vt == "credit note" else "purchase"
    orig = (await db.execute(select(Voucher).where(
        Voucher.tenant_id == getattr(v,'tenant_id',None),
        Voucher.client_id == v.client_id,
        func.lower(Voucher.bill_ref) == ref.casefold(),
        func.lower(Voucher.voucher_type) == orig_type,
        func.lower(Voucher.party_name)==str(v.party_name or '').strip().casefold(),
        Voucher.status.in_(['posted_to_tally','synced_to_tally']),Voucher.tally_verified_at.is_not(None),
    ))).scalars().first()
    if not orig:
        return f"Original {orig_type} invoice {ref} was not found for this client."
    if (orig.party_name or "").strip().casefold() != (v.party_name or "").strip().casefold():
        return "The referenced invoice belongs to a different party. Correct the credit/debit note party or invoice reference."
    prior = (await db.execute(select(func.coalesce(func.sum(Voucher.amount), 0)).where(
        Voucher.tenant_id == getattr(v,'tenant_id',None),
        Voucher.client_id == v.client_id,
        func.lower(Voucher.reference_invoice) == ref.casefold(),
        func.lower(Voucher.party_name)==str(v.party_name or '').strip().casefold(),
        func.lower(Voucher.voucher_type) == vt,
        Voucher.id != v.id,
        Voucher.status.notin_(['rejected','voided','cancelled_in_tally']),
    ))).scalar() or 0
    left = float(orig.amount or 0) - float(prior)
    if float(v.amount or 0) > left + 0.005:
        return (f"This note is {float(v.amount):,.2f} but only {left:,.2f} is still open on invoice {ref}.")
    if getattr(v,'stock_items',None):
        from app.services.return_stock import item_key,unit_key
        original_qty={}
        for row in normalize_stock_items(orig.stock_items,orig.voucher_type):
            key=(item_key(row['name']),unit_key(row['per']))
            original_qty[key]=original_qty.get(key,Decimal(0))+Decimal(str(row['quantity']))
        requested={}
        others=(await db.execute(select(Voucher).where(Voucher.tenant_id==v.tenant_id,
            Voucher.client_id==v.client_id,func.lower(Voucher.reference_invoice)==ref.casefold(),Voucher.voucher_type==v.voucher_type,
            func.lower(Voucher.party_name)==str(v.party_name or '').strip().casefold(),
            Voucher.id!=v.id,Voucher.status.notin_(['rejected','voided','cancelled_in_tally'])))).scalars().all()
        for note in [*others,v]:
            for row in normalize_stock_items(note.stock_items,note.voucher_type):
                key=(item_key(row['name']),unit_key(row['per']))
                requested[key]=requested.get(key,Decimal(0))+Decimal(str(row['quantity']))
        if any(qty>original_qty.get(key,Decimal(0)) for key,qty in requested.items()):
            return 'Return quantities, including other notes, exceed the original invoice quantity.'
    return None


class ReferenceInvoiceRequest(BaseModel):
    reference_invoice: str


@router.put("/{voucher_id}/reference-invoice")
async def set_reference_invoice(voucher_id: str, req: ReferenceInvoiceRequest, db: AsyncSession = Depends(get_db),
                                user: User = Depends(get_current_user)):
    """Set the invoice a credit or debit note reverses."""
    result = await db.execute(select(Voucher).filter(Voucher.id == voucher_id))
    v = result.scalar_one_or_none()
    if not v:
        raise HTTPException(404, "Voucher not found")
    tid = tenant_filter(user)
    if tid and v.tenant_id != tid:
        raise HTTPException(404, "Voucher not found")
    if v.status not in ("draft", "pending_approval"):
        raise HTTPException(409, "Invoice references are locked after approval. Revise the voucher through the controlled correction workflow.")
    previous_ref = v.reference_invoice
    v.reference_invoice = req.reference_invoice.strip()
    v.tally_verified_at = None
    v.tally_verification = None
    v.updated_at = datetime.utcnow()
    await audit_log(db, "voucher", v.id, "reference_invoice_updated", client_id=v.client_id,
                    actor=user.email, tenant_id=v.tenant_id,
                    details={"previous": previous_ref, "current": v.reference_invoice})
    await db.commit()
    return {"success": True, "reference_invoice": v.reference_invoice}


DELETABLE_STATUSES = ("draft", "pending_approval", "approved", "rejected")


@router.delete("/{voucher_id}")
async def delete_draft_voucher(voucher_id: str, db: AsyncSession = Depends(get_db),
                               user=Depends(get_current_user)):
    """Delete a voucher that has not reached Tally. Recorded in the audit log.
    Posted vouchers are refused: cancel and repost them instead."""
    tid = tenant_filter(user)
    result = await db.execute(select(Voucher).filter(Voucher.id == voucher_id).with_for_update())
    v = result.scalar_one_or_none()
    if not v or (tid and v.tenant_id != tid):
        raise HTTPException(404, "Voucher not found")
    if v.status not in DELETABLE_STATUSES:
        raise HTTPException(400, f"A voucher with status '{v.status}' has reached Tally. Cancel and repost it instead of deleting.")
    if v.tally_linked_posting:
        raise HTTPException(409, "This invoice has a linked posting history. Verify cancellation of all created notes and the invoice before replacing it")
    actor = getattr(user, "email", None) or getattr(user, "username", None) or "unknown"
    await audit_log(db, "voucher", v.id, "deleted_draft", client_id=v.client_id, actor=actor,
                    tenant_id=v.tenant_id,
                    details={"status": v.status, "voucher_type": v.voucher_type, "reference": v.bill_ref or ""})
    # Preserve the source-linked record and its audit history; use a logical
    # cancellation instead of physically deleting accounting evidence.
    previous_status = v.status
    v.status = "rejected"
    v.rejection_reason = VOIDED_BEFORE_TALLY_REASON
    v.updated_at = datetime.utcnow()
    await audit_log(db, "voucher", v.id, "voided_before_posting", client_id=v.client_id, actor=actor,
                    tenant_id=v.tenant_id, details={"previous_status": previous_status,
                                                    "voucher_type": v.voucher_type,
                                                    "reference": v.bill_ref or ""})
    await db.commit()
    return {"deleted": voucher_id, "status": v.status, "retained": True}


@router.get("/{voucher_id}/pdf")
async def download_voucher_pdf(
    voucher_id: str,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Generate a printable PDF for a voucher."""
    from fastapi.responses import StreamingResponse
    from io import BytesIO
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, HRFlowable
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import mm

    tid = tenant_filter(user)
    v = (await db.execute(select(Voucher).filter(Voucher.id == voucher_id))).scalar_one_or_none()
    if not v or (tid and v.tenant_id != tid):
        raise HTTPException(404, "Voucher not found")

    client = (await db.execute(select(Client).filter(Client.id == v.client_id))).scalar_one_or_none()
    client_name = client.name if client else "—"
    client_trn = getattr(client, "trn", None) or ""

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4,
                            leftMargin=20*mm, rightMargin=20*mm,
                            topMargin=20*mm, bottomMargin=20*mm)
    styles = getSampleStyleSheet()
    bold = ParagraphStyle("bold", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=10)
    normal = ParagraphStyle("normal", parent=styles["Normal"], fontSize=9)
    small = ParagraphStyle("small", parent=styles["Normal"], fontSize=8, textColor=colors.grey)
    title_style = ParagraphStyle("title", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=14)

    story = []

    # Header
    story.append(Paragraph(client_name, title_style))
    if client_trn:
        story.append(Paragraph(f"TRN: {client_trn}", small))
    story.append(Spacer(1, 4*mm))
    story.append(HRFlowable(width="100%", thickness=1, color=colors.HexColor("#5266eb")))
    story.append(Spacer(1, 4*mm))

    # Voucher type heading
    vtype_label = (v.voucher_type or "Voucher").replace("_", " ").title()
    story.append(Paragraph(vtype_label, bold))
    story.append(Spacer(1, 2*mm))

    # Meta info table
    meta_rows = [
        ["Voucher No:", v.voucher_number or "—", "Date:", str(v.voucher_date)],
        ["Party:", v.party_name or "—", "Currency:", v.currency or "AED"],
        ["Status:", v.status.replace("_", " ").title(), "Amount:", f"{v.currency or 'AED'} {float(v.amount or 0):,.2f}"],
    ]
    if v.narration:
        meta_rows.append(["Narration:", Paragraph(v.narration, normal), "", ""])

    meta_table = Table(meta_rows, colWidths=[35*mm, 65*mm, 25*mm, 45*mm])
    meta_table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    story.append(meta_table)
    story.append(Spacer(1, 5*mm))

    # Ledger entries
    entries = _normalize_entries(v.approved_entries or v.ledger_entries or [])
    if entries:
        story.append(Paragraph("Ledger Entries", bold))
        story.append(Spacer(1, 2*mm))
        header = [
            Paragraph("Ledger", bold),
            Paragraph("Dr / Cr", bold),
            Paragraph("Amount (AED)", bold),
        ]
        rows = [header]
        for e in entries:
            rows.append([
                Paragraph(str(e.get("ledger_name") or "—"), normal),
                "Dr" if e.get("is_debit") else "Cr",
                f"{float(e.get('amount') or 0):,.2f}",
            ])
        tbl = Table(rows, colWidths=[100*mm, 20*mm, 50*mm])
        tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#5266eb")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f9fafb")]),
            ("ALIGN", (1, 0), (-1, -1), "CENTER"),
            ("ALIGN", (2, 0), (-1, -1), "RIGHT"),
            ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#e0e0e0")),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
        ]))
        story.append(tbl)
        story.append(Spacer(1, 4*mm))

    # Approval info
    if v.approved_by:
        story.append(HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#e0e0e0")))
        story.append(Spacer(1, 2*mm))
        approved_at = v.approved_at.strftime("%d %b %Y %H:%M") if v.approved_at else "—"
        story.append(Paragraph(f"Approved by: <b>{v.approved_by}</b> on {approved_at}", normal))

    story.append(Spacer(1, 6*mm))
    story.append(Paragraph(f"Generated by Clearbook · {v.id}", small))

    doc.build(story)
    buf.seek(0)

    filename = f"voucher_{v.voucher_number or v.id[:8]}.pdf"
    return StreamingResponse(
        buf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/{voucher_id}/mark-cancelled-in-tally")
async def mark_cancelled_in_tally(
    voucher_id: str,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Use after cancelling the voucher in Tally. The document can then be posted again."""
    tid = tenant_filter(user)
    v = (await db.execute(select(Voucher).filter(Voucher.id == voucher_id).with_for_update())).scalar_one_or_none()
    if not v or (tid and v.tenant_id != tid):
        raise HTTPException(404, "Voucher not found")
    linked = bool(v.tally_linked_posting)
    if v.status not in (("synced_to_tally", "posted_to_tally", "verification_failed", "approved") if linked else ("synced_to_tally", "posted_to_tally")):
        raise HTTPException(400, "Only a voucher posted to Tally can be marked cancelled in Tally")
    if linked:
        from app.services.linked_tally import verify_cancellation
        from app.models.tally_stock_note import TallyStockNote
        client = (await db.execute(select(Client).where(Client.id == v.client_id, Client.tenant_id == v.tenant_id))).scalar_one_or_none()
        if not client or client.tally_company != v.tally_linked_posting["company"]:
            raise HTTPException(409, "Use the original Tally company to verify linked-record cancellation")
        try:
            from app.services.linked_tally import company_post_lock
            async with company_post_lock(client, client.tally_company):
                await verify_cancellation(v, client)
        except ValueError as exc:
            raise HTTPException(409, str(exc))
        except Exception:
            raise HTTPException(503, "Cancellation could not be verified. Keep the existing records and retry when Tally is available")
        await db.execute(update(TallyStockNote).where(TallyStockNote.voucher_id == v.id).values(state="cancelled", updated_at=datetime.utcnow()))
        state = dict(v.tally_linked_posting)
        state.update(cancelled_at=datetime.utcnow().isoformat(), verified=False)
        v.tally_linked_posting = state
    old_status = v.status
    v.status = "cancelled_in_tally"
    v.tally_verified_at = None
    if v.document_id:
        doc = (await db.execute(select(Document).filter(Document.id == v.document_id))).scalar_one_or_none()
        if doc and doc.status == "voucher_created":
            doc.status = "extracted"
    await audit_log(db, "voucher", v.id, "cancelled_in_tally", client_id=v.client_id,
                    actor=getattr(user, "email", None),
                    details={"previous_status": old_status, "reference": v.bill_ref or ""})
    await db.commit()
    return {"id": v.id, "status": v.status}


@router.post("/{voucher_id}/replacement")
async def create_cancelled_voucher_replacement(
    voucher_id: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Create an auditable new draft after the original was cancelled in Tally."""
    tid = tenant_filter(user)
    old = (await db.execute(select(Voucher).where(Voucher.id == voucher_id))).scalar_one_or_none()
    if not old or (tid and old.tenant_id != tid):
        raise HTTPException(404, "Voucher not found")
    if old.status != "cancelled_in_tally":
        raise HTTPException(400, "Cancel the original voucher in Tally and mark it cancelled before creating its replacement")
    existing = (await db.execute(select(Voucher.id).where(Voucher.replaces_voucher_id == old.id))).scalar_one_or_none()
    if existing:
        raise HTTPException(409, f"A replacement already exists: {existing}")
    replacement = Voucher(
        id=str(uuid.uuid4()), tenant_id=old.tenant_id, client_id=old.client_id,
        document_id=old.document_id, replaces_voucher_id=old.id,
        voucher_type=old.voucher_type, declared_side=old.declared_side,
        voucher_date=old.voucher_date, party_name=old.party_name, narration=old.narration,
        amount=old.amount, tax_amount=old.tax_amount, currency=old.currency,
        ledger_entries=old.approved_entries or old.ledger_entries,
        approved_entries=None, created_by=user.email,
        bill_ref=old.bill_ref, bill_party=old.bill_party,
        invoice_subtype=old.invoice_subtype, stock_items=old.stock_items,
        dispatch_details=old.dispatch_details, delivery_notes=old.delivery_notes,
        receipt_notes=old.receipt_notes, logistics_mode=old.logistics_mode,
        reference_invoice=old.reference_invoice, party_address=old.party_address,
        status="draft",
    )
    db.add(replacement)
    await audit_log(db, "voucher", replacement.id, "replacement_created", client_id=old.client_id,
                    actor=user.email, details={"replaces_voucher_id": old.id})
    await db.commit()
    await db.refresh(replacement)
    return _voucher_to_dict(replacement)
