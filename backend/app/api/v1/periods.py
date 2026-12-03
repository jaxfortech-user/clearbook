from datetime import datetime, timezone
from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.deps import get_current_user
from app.core.database import get_db
from app.models.client_period import (
    ChecklistPhase,
    ChecklistStatus,
    ClientPeriod,
    PeriodChecklistItem,
    PeriodStatus,
    VATReturn,
    VATReturnStatus,
)
from app.models.client import Client
from app.models.voucher import Voucher
from app.models.bank_reconciliation import BankReconciliation, BankTransaction
from app.models.user import User
from app.services.audit_service import log as audit_log

router = APIRouter()

# ── 25-step checklist template ────────────────────────────────────────────────
PERIOD_CHECKLIST: list[dict] = [
    # Phase 1 — Open the month
    {
        "step": 1, "key": "open_period", "phase": ChecklistPhase.OPEN_MONTH,
        "title": "Open the accounting period",
        "description": "Create the period in the system and set status to OPEN.",
        "default_status": ChecklistStatus.COMPLETE,   # auto-completed on creation
    },
    {
        "step": 2, "key": "request_documents", "phase": ChecklistPhase.OPEN_MONTH,
        "title": "Request documents from client",
        "description": "Send document request checklist to client (invoices, bank statements, payroll).",
        "default_status": ChecklistStatus.PENDING,
    },
    {
        "step": 3, "key": "track_arrivals", "phase": ChecklistPhase.OPEN_MONTH,
        "title": "Track document arrivals",
        "description": "Mark off each document as received; chase missing items.",
        "default_status": ChecklistStatus.PENDING,
    },
    # Phase 2 — Transaction entry
    {
        "step": 4, "key": "post_sales", "phase": ChecklistPhase.TRANSACTION_ENTRY,
        "title": "Post sales invoices",
        "description": "Enter all sales/revenue transactions for the period.",
        "default_status": ChecklistStatus.PENDING,
    },
    {
        "step": 5, "key": "post_purchases", "phase": ChecklistPhase.TRANSACTION_ENTRY,
        "title": "Post purchase invoices",
        "description": "Enter all supplier/expense invoices for the period.",
        "default_status": ChecklistStatus.PENDING,
    },
    {
        "step": 6, "key": "post_salary", "phase": ChecklistPhase.TRANSACTION_ENTRY,
        "title": "Post salary journal",
        "description": "Enter payroll journal (1 Dr Salary Expense + Cr Basic + Cr WPS).",
        "default_status": ChecklistStatus.PENDING,
    },
    {
        "step": 7, "key": "post_petty_cash", "phase": ChecklistPhase.TRANSACTION_ENTRY,
        "title": "Post petty cash vouchers",
        "description": "Enter petty cash expenses with multi-line Dr split and Cr Cash.",
        "default_status": ChecklistStatus.PENDING,
    },
    {
        "step": 8, "key": "post_bank_payments", "phase": ChecklistPhase.TRANSACTION_ENTRY,
        "title": "Post bank payments",
        "description": "Enter all payments made from bank account.",
        "default_status": ChecklistStatus.PENDING,
    },
    {
        "step": 9, "key": "post_bank_receipts", "phase": ChecklistPhase.TRANSACTION_ENTRY,
        "title": "Post bank receipts",
        "description": "Enter all amounts received into bank account.",
        "default_status": ChecklistStatus.PENDING,
    },
    # Phase 3 — Reconciliation
    {
        "step": 10, "key": "download_bank_statement", "phase": ChecklistPhase.RECONCILIATION,
        "title": "Download bank statement",
        "description": "Obtain official bank statement for the period.",
        "default_status": ChecklistStatus.PENDING,
    },
    {
        "step": 11, "key": "match_bank_lines", "phase": ChecklistPhase.RECONCILIATION,
        "title": "Match bank statement lines",
        "description": "Reconcile each bank line against posted transactions.",
        "default_status": ChecklistStatus.PENDING,
    },
    {
        "step": 12, "key": "post_missing_entries", "phase": ChecklistPhase.RECONCILIATION,
        "title": "Post missing entries",
        "description": "Enter any transactions found on statement but not yet posted.",
        "default_status": ChecklistStatus.PENDING,
    },
    {
        "step": 13, "key": "confirm_closing_balance", "phase": ChecklistPhase.RECONCILIATION,
        "title": "Confirm closing balance",
        "description": "Verify ledger closing balance matches bank statement.",
        "default_status": ChecklistStatus.PENDING,
    },
    # Phase 4 — Month-end adjustments
    {
        "step": 14, "key": "post_depreciation", "phase": ChecklistPhase.MONTH_END_ADJUSTMENTS,
        "title": "Post depreciation journal",
        "description": "Run and post monthly depreciation for all fixed assets.",
        "default_status": ChecklistStatus.PENDING,
    },
    {
        "step": 15, "key": "post_accruals", "phase": ChecklistPhase.MONTH_END_ADJUSTMENTS,
        "title": "Post accruals",
        "description": "Raise accrual journals for expenses incurred but not yet invoiced.",
        "default_status": ChecklistStatus.PENDING,
    },
    {
        "step": 16, "key": "post_prepayments", "phase": ChecklistPhase.MONTH_END_ADJUSTMENTS,
        "title": "Post prepayments",
        "description": "Amortise any prepaid expenses for the period.",
        "default_status": ChecklistStatus.NOT_APPLICABLE,  # optional
    },
    {
        "step": 17, "key": "correction_journals", "phase": ChecklistPhase.MONTH_END_ADJUSTMENTS,
        "title": "Correction journals",
        "description": "Post any reclassification or correction entries identified during review.",
        "default_status": ChecklistStatus.NOT_APPLICABLE,  # optional
    },
    # Phase 5 — Close and verify
    {
        "step": 18, "key": "trial_balance", "phase": ChecklistPhase.CLOSE_AND_VERIFY,
        "title": "Review trial balance",
        "description": "Print/export trial balance and verify all accounts look reasonable.",
        "default_status": ChecklistStatus.PENDING,
    },
    {
        "step": 19, "key": "ar_ap_check", "phase": ChecklistPhase.CLOSE_AND_VERIFY,
        "title": "AR / AP ageing check",
        "description": "Review AR and AP ageing reports; flag overdue items to client.",
        "default_status": ChecklistStatus.PENDING,
    },
    {
        "step": 20, "key": "vat_computation", "phase": ChecklistPhase.CLOSE_AND_VERIFY,
        "title": "VAT computation",
        "description": "Calculate output and input VAT; verify net VAT payable.",
        "default_status": ChecklistStatus.PENDING,
    },
    {
        "step": 21, "key": "ca_signoff", "phase": ChecklistPhase.CLOSE_AND_VERIFY,
        "title": "CA sign-off",
        "description": "Chartered Accountant reviews and approves the period. Triggers CLOSED status.",
        "default_status": ChecklistStatus.PENDING,
    },
    # Phase 6 — Filing (VAT periods only)
    {
        "step": 22, "key": "generate_vat_workings", "phase": ChecklistPhase.FILING,
        "title": "Generate VAT return workings",
        "description": "Produce VAT 201 workings document with all 14 FTA boxes populated.",
        "default_status": ChecklistStatus.PENDING,
    },
    {
        "step": 23, "key": "ca_vat_approval", "phase": ChecklistPhase.FILING,
        "title": "CA approval of VAT return",
        "description": "CA reviews and approves the VAT 201 figures before submission.",
        "default_status": ChecklistStatus.PENDING,
    },
    {
        "step": 24, "key": "emaratax_submission", "phase": ChecklistPhase.FILING,
        "title": "EmaraTax submission",
        "description": "CA manually submits VAT 201 on EmaraTax portal.",
        "default_status": ChecklistStatus.PENDING,
    },
    {
        "step": 25, "key": "upload_ack", "phase": ChecklistPhase.FILING,
        "title": "Upload acknowledgement",
        "description": "Upload EmaraTax ACK receipt and store reference number. Triggers FILED status.",
        "default_status": ChecklistStatus.PENDING,
    },
    {
        "step": 26, "key": "cash_reconciliation", "phase": ChecklistPhase.RECONCILIATION,
        "title": "Reconcile cash balance",
        "description": "Count and reconcile petty cash to the cash ledger; retain the count sheet and explain differences.",
        "default_status": ChecklistStatus.PENDING,
    },
    {
        "step": 27, "key": "stock_reconciliation", "phase": ChecklistPhase.CLOSE_AND_VERIFY,
        "title": "Reconcile inventory and stock value",
        "description": "Reconcile physical stock count and valuation to the Tally inventory records; investigate negative stock and adjustments.",
        "default_status": ChecklistStatus.PENDING,
    },
]

NON_VAT_STEPS = {t["key"] for t in PERIOD_CHECKLIST if t["phase"] == ChecklistPhase.FILING}


# ── Pydantic schemas ──────────────────────────────────────────────────────────

class PeriodCreate(BaseModel):
    client_id: UUID
    period_start: str        # YYYY-MM-DD
    period_end: str
    label: Optional[str] = None
    is_vat_period: bool = False
    vat_quarter_end: Optional[str] = None
    assigned_to: Optional[str] = None


class ChecklistUpdate(BaseModel):
    status: ChecklistStatus
    notes: Optional[str] = None


class ExpectedFiguresUpdate(BaseModel):
    figures: dict[str, float]


EXPECTED_FIGURE_KEYS = {"sales", "purchases", "output_vat", "input_vat", "net_vat", "bank_closing", "stock_value"}


async def _period_comparison(period: ClientPeriod, db: AsyncSession) -> dict:
    """Reconcile period evidence and require a successful live Tally check for sign-off."""
    all_period_vouchers = (await db.execute(select(Voucher).where(
        Voucher.client_id == str(period.client_id),
        Voucher.tenant_id == str(period.tenant_id),
        Voucher.voucher_date >= period.period_start,
        Voucher.voucher_date <= period.period_end,
    ))).scalars().all()
    unposted = [v for v in all_period_vouchers if v.status in {
        "draft", "pending", "pending_approval", "approved", "queued_for_tally", "posting_to_tally",
    }]
    unverified = [v for v in all_period_vouchers if v.status in {
        "synced_to_tally", "posted_to_tally", "verification_failed",
    } and (not v.tally_verified_at or v.status == "verification_failed")]
    result = await db.execute(select(Voucher).where(
        Voucher.client_id == str(period.client_id),
        Voucher.tenant_id == str(period.tenant_id),
        Voucher.voucher_date >= period.period_start,
        Voucher.voucher_date <= period.period_end,
        Voucher.status.in_(["synced_to_tally", "posted_to_tally"]),
        Voucher.tally_verified_at.is_not(None),
    ))
    vouchers = result.scalars().all()
    actual = {key: 0.0 for key in EXPECTED_FIGURE_KEYS}
    for voucher in vouchers:
        vtype = (voucher.voucher_type or "").strip().lower()
        side = voucher.declared_side or ""
        if vtype in {"sales", "sales_invoice"} or side == "our_sales_invoice":
            actual["sales"] += float(voucher.amount or 0)
        if vtype in {"purchase", "purchase_invoice", "purchase invoice"} or side == "supplier_invoice":
            actual["purchases"] += float(voucher.amount or 0)
        if side in {"our_sales_invoice", "supplier_invoice", "our_credit_note", "supplier_credit_note", "bank_charges_voucher"}:
            for entry in voucher.approved_entries or voucher.ledger_entries or []:
                ledger = (entry.get("ledger_name") or "").lower()
                amount = float(entry.get("amount") or 0)
                is_debit = bool(entry.get("is_debit", False))
                if "output vat" in ledger:
                    actual["output_vat"] += -amount if is_debit else amount
                elif "input vat" in ledger:
                    actual["input_vat"] += amount if is_debit else -amount
    actual["net_vat"] = actual["output_vat"] - actual["input_vat"]
    from app.services.stock_valuation import calculate_stock
    stock = calculate_stock(vouchers)
    actual["stock_value"] = round(sum(item["value"] for item in stock.values()), 2)
    recs = (await db.execute(select(BankReconciliation).where(
        BankReconciliation.client_id == str(period.client_id),
        BankReconciliation.tenant_id == str(period.tenant_id),
        BankReconciliation.status != "archived",
        BankReconciliation.period_start <= period.period_end,
        BankReconciliation.period_end >= period.period_start,
    ))).scalars().all()
    bank_transaction_rows = []
    verified_matched_vouchers: set[str] = set()
    if recs:
        bank_transaction_rows = (await db.execute(select(BankTransaction).where(
            BankTransaction.reconciliation_id.in_([row.id for row in recs]),
        ))).scalars().all()
        actual["bank_closing"] = sum(float(row.statement_balance or row.closing_balance or 0) for row in recs)
        matched_ids = {row.suggested_voucher_id for row in bank_transaction_rows if row.is_matched and row.suggested_voucher_id}
        if matched_ids:
            verified_matched_vouchers = set((await db.execute(select(Voucher.id).where(
                Voucher.id.in_(matched_ids),
                Voucher.tally_verified_at.is_not(None),
                Voucher.status.in_(["synced_to_tally", "posted_to_tally"]),
            ))).scalars().all())
    expected = period.expected_figures or {}
    dynamic_expected = {key: value for key, value in expected.items() if key.startswith("stock_qty:")}
    actual.update({key: round(stock.get(key.removeprefix("stock_qty:").casefold(), {}).get("qty", 0), 3) for key in dynamic_expected})
    comparisons = {
        key: {"expected": round(float(expected[key]), 2), "actual": round(value, 2),
              "variance": round(value - float(expected[key]), 2),
              "matches": abs(value - float(expected[key])) <= 0.01}
        for key, value in actual.items() if key in expected
    }
    complete = EXPECTED_FIGURE_KEYS.issubset(expected.keys()) and all("|" in key for key in dynamic_expected)
    bank_reconciled = (
        bool(recs) and bool(bank_transaction_rows)
        and all(row.is_matched and row.suggested_voucher_id in verified_matched_vouchers for row in bank_transaction_rows)
    )
    required_close_keys = {
        "post_salary", "match_bank_lines", "confirm_closing_balance", "trial_balance",
        "ar_ap_check", "vat_computation", "post_depreciation", "post_accruals",
        "correction_journals", "cash_reconciliation", "stock_reconciliation",
    }
    checklist_rows = (await db.execute(select(PeriodChecklistItem).where(
        PeriodChecklistItem.period_id == str(period.id),
        PeriodChecklistItem.tenant_id == str(period.tenant_id),
        PeriodChecklistItem.item_key.in_(required_close_keys),
    ))).scalars().all()
    checklist_status = {row.item_key: row.status for row in checklist_rows}
    incomplete_close_items = sorted(
        key for key in required_close_keys
        if checklist_status.get(key) not in (ChecklistStatus.COMPLETE, ChecklistStatus.NOT_APPLICABLE)
    )
    client = (await db.execute(select(Client).where(Client.id == str(period.client_id)))).scalar_one_or_none()
    tally_live = False
    tally_error = "Tally company or connector is not configured."
    if client and client.tally_company and (client.connector_id or client.tally_host):
        try:
            from app.api.v1.reports import _parse_trial_balance, _trial_balance_xml
            from app.core.tally_routing import route_tally_xml
            raw = await route_tally_xml(
                client,
                _trial_balance_xml(client.tally_company, period.period_start.isoformat(), period.period_end.isoformat()),
            )
            live_report = _parse_trial_balance(raw, f"{period.period_start} – {period.period_end}")
            if live_report and live_report.get("groups"):
                totals = live_report.get("totals", {})
                tally_live = abs(float(totals.get("debit", 0)) - float(totals.get("credit", 0))) <= 0.01
                tally_error = "" if tally_live else "The live Tally trial balance is out of balance."
            else:
                tally_error = "Tally did not return a usable trial balance."
        except Exception:
            tally_error = "Live Tally data is unavailable. Reconnect Tally and retry sign-off."

    ready = (
        complete and bank_reconciled and all(row["matches"] for row in comparisons.values())
        and tally_live and not unposted and not unverified and not incomplete_close_items
    )
    return {"period_id": str(period.id), "actual": {k: round(v, 2) for k, v in actual.items()},
            "expected": expected, "comparisons": comparisons, "complete": complete,
            "ready_for_signoff": ready,
            "live_tally": {"available": tally_live, "checked_at": datetime.now(timezone.utc).isoformat(), "error": tally_error},
            "unposted_voucher_count": len(unposted),
            "unverified_posting_count": len(unverified),
            "incomplete_close_items": incomplete_close_items,
            "bank_reconciliation": {"statements": len(recs), "lines": len(bank_transaction_rows),
                                   "matched_lines": sum(1 for row in bank_transaction_rows if row.is_matched),
                                   "complete": bank_reconciled},
            "source": "Live Tally connectivity check plus Clearbook voucher and reconciliation records"}


class VATReturnUpdate(BaseModel):
    box1_amount: Optional[float] = None
    box1_vat: Optional[float] = None
    box2_amount: Optional[float] = None
    box2_vat: Optional[float] = None
    box3_amount: Optional[float] = None
    box3_vat: Optional[float] = None
    box4_amount: Optional[float] = None
    box5_amount: Optional[float] = None
    box6_amount: Optional[float] = None
    box6_vat: Optional[float] = None
    box7_amount: Optional[float] = None
    box7_vat: Optional[float] = None
    box9_amount: Optional[float] = None
    box9_vat: Optional[float] = None
    box10_amount: Optional[float] = None
    box10_vat: Optional[float] = None
    box11_amount: Optional[float] = None
    box11_vat: Optional[float] = None
    box12_amount: Optional[float] = None
    box12_vat: Optional[float] = None


class ACKUpload(BaseModel):
    emaratax_ref: str
    ack_file_path: Optional[str] = None


# ── Helpers ───────────────────────────────────────────────────────────────────

def _serialize_period(p: ClientPeriod) -> dict:
    return {
        "id": str(p.id),
        "client_id": str(p.client_id),
        "period_start": str(p.period_start),
        "period_end": str(p.period_end),
        "label": p.label,
        "is_vat_period": p.is_vat_period,
        "vat_quarter_end": str(p.vat_quarter_end) if p.vat_quarter_end else None,
        "status": p.status.value,
        "assigned_to": p.assigned_to,
        "reviewed_by": p.reviewed_by,
        "opened_at": p.opened_at.isoformat() if p.opened_at else None,
        "closed_at": p.closed_at.isoformat() if p.closed_at else None,
        "filed_at": p.filed_at.isoformat() if p.filed_at else None,
        "checklist": [_serialize_item(i) for i in p.checklist_items],
    }


def _serialize_item(i: PeriodChecklistItem) -> dict:
    return {
        "id": str(i.id),
        "step_number": i.step_number,
        "item_key": i.item_key,
        "phase": i.phase.value,
        "title": i.title,
        "description": i.description,
        "status": i.status.value,
        "completed_by": i.completed_by,
        "completed_at": i.completed_at.isoformat() if i.completed_at else None,
        "notes": i.notes,
    }


async def _get_period(
    period_id: UUID,
    tenant_id: UUID,
    db: AsyncSession,
) -> ClientPeriod:
    result = await db.execute(
        select(ClientPeriod)
        .options(
            selectinload(ClientPeriod.checklist_items),
            selectinload(ClientPeriod.vat_return),
        )
        .where(ClientPeriod.id == str(period_id), ClientPeriod.tenant_id == str(tenant_id))
    )
    period = result.scalar_one_or_none()
    if not period:
        raise HTTPException(status_code=404, detail="Period not found")
    return period


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.post("/", status_code=status.HTTP_201_CREATED)
async def create_period(
    body: PeriodCreate,
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_user),
):
    """Create a new accounting period and auto-generate the checklist."""
    from datetime import date as date_type
    tenant_id = str(current_user.tenant_id)
    client = (await db.execute(select(Client).where(
        Client.id == str(body.client_id), Client.tenant_id == tenant_id,
    ))).scalar_one_or_none()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    try:
        period_start = date_type.fromisoformat(body.period_start)
        period_end = date_type.fromisoformat(body.period_end)
        vat_quarter_end = date_type.fromisoformat(body.vat_quarter_end) if body.vat_quarter_end else None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Period dates must use YYYY-MM-DD format.") from exc
    if period_start > period_end:
        raise HTTPException(status_code=422, detail="Period start must be on or before period end.")
    assigned_to = body.assigned_to or str(current_user.id)
    assignee = (await db.execute(select(User).where(
        User.id == assigned_to,
        User.tenant_id == tenant_id,
        User.is_active.is_(True),
        User.role.in_(["ca_admin", "ca_staff"]),
    ))).scalar_one_or_none()
    if not assignee:
        raise HTTPException(status_code=400, detail="Assign the period to an active preparer in this CA firm.")

    period = ClientPeriod(
        tenant_id=tenant_id,
        client_id=str(body.client_id),
        period_start=period_start,
        period_end=period_end,
        label=body.label,
        is_vat_period=body.is_vat_period,
        vat_quarter_end=vat_quarter_end,
        assigned_to=assigned_to,
    )
    db.add(period)
    await db.flush()  # get period.id

    # Generate checklist items
    for tmpl in PERIOD_CHECKLIST:
        if not body.is_vat_period and tmpl["key"] in NON_VAT_STEPS:
            continue
        item = PeriodChecklistItem(
            period_id=period.id,
            tenant_id=tenant_id,
            step_number=tmpl["step"],
            item_key=tmpl["key"],
            phase=tmpl["phase"],
            title=tmpl["title"],
            description=tmpl["description"],
            status=tmpl["default_status"],
        )
        # Auto-complete step 1 (open_period) with system user
        if tmpl["key"] == "open_period":
            item.completed_by = str(current_user.id)
            item.completed_at = datetime.now(timezone.utc)
        db.add(item)

    await audit_log(db, "period", str(period.id), "period_opened", client_id=str(period.client_id),
                    actor=current_user.email, tenant_id=tenant_id,
                    details={"period_start": str(period.period_start), "period_end": str(period.period_end),
                             "assigned_to": assigned_to})
    await db.commit()
    await db.refresh(period)

    # Reload with relationships
    period = await _get_period(period.id, tenant_id, db)
    return _serialize_period(period)


@router.get("/")
async def list_periods(
    client_id: Optional[UUID] = None,
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_user),
):
    """List periods for the tenant, optionally filtered by client."""
    q = select(ClientPeriod).where(
        ClientPeriod.tenant_id == str(current_user.tenant_id)
    ).options(selectinload(ClientPeriod.checklist_items))

    if client_id:
        q = q.where(ClientPeriod.client_id == str(client_id))

    q = q.order_by(ClientPeriod.period_start.desc())
    result = await db.execute(q)
    periods = result.scalars().all()
    return [_serialize_period(p) for p in periods]


@router.get("/{period_id}")
async def get_period(
    period_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_user),
):
    period = await _get_period(period_id, current_user.tenant_id, db)

    return _serialize_period(period)


@router.put("/{period_id}/expected-figures")
async def update_expected_figures(
    period_id: UUID,
    body: ExpectedFiguresUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_user),
):
    period = await _get_period(period_id, current_user.tenant_id, db)
    if current_user.role not in ("super_admin", "ca_admin"):
        raise HTTPException(status_code=403, detail="Only a CA admin can set expected close figures")
    if period.status != PeriodStatus.OPEN:
        raise HTTPException(status_code=400, detail="Expected figures cannot be changed after the period is closed")
    unknown = {key for key in body.figures if key not in EXPECTED_FIGURE_KEYS and not key.startswith("stock_qty:")}
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unsupported expected figure keys: {', '.join(sorted(unknown))}")
    if any(not isinstance(value, (int, float)) for value in body.figures.values()):
        raise HTTPException(status_code=400, detail="Expected figures must be numeric")
    previous_figures = period.expected_figures or {}
    period.expected_figures = {key: round(float(value), 2) for key, value in body.figures.items()}
    await audit_log(db, "period", str(period.id), "expected_figures_updated", client_id=str(period.client_id),
                    actor=current_user.email, tenant_id=str(current_user.tenant_id),
                    details={"previous": previous_figures, "current": period.expected_figures})
    await db.commit()
    return await _period_comparison(period, db)


@router.get("/{period_id}/comparison")
async def get_period_comparison(
    period_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_user),
):
    period = await _get_period(period_id, current_user.tenant_id, db)
    return await _period_comparison(period, db)


@router.patch("/{period_id}/checklist/{item_key}")
async def update_checklist_item(
    period_id: UUID,
    item_key: str,
    body: ChecklistUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_user),
):
    """Tick off (or revert) any checklist step by its key."""
    period = await _get_period(period_id, current_user.tenant_id, db)
    if current_user.role not in ("ca_admin", "ca_staff", "super_admin"):
        raise HTTPException(status_code=403, detail="CA team access required to update the close checklist.")

    if period.status in (PeriodStatus.CLOSED, PeriodStatus.FILED) and item_key == "ca_signoff" and body.status != ChecklistStatus.COMPLETE:
        raise HTTPException(status_code=400, detail="A closed period cannot be reopened by changing its sign-off checklist item.")
    if item_key == "ca_signoff" and body.status == ChecklistStatus.COMPLETE:
        if current_user.role not in ("ca_admin", "super_admin"):
            raise HTTPException(status_code=403, detail="Only a CA admin can sign off a period.")
        if not period.assigned_to:
            raise HTTPException(status_code=400, detail="Assign a preparer before CA sign-off.")
        if str(current_user.id) == str(period.assigned_to):
            raise HTTPException(status_code=400, detail="The assigned preparer cannot sign off the same period.")

    item = next((i for i in period.checklist_items if i.item_key == item_key), None)
    if not item:
        raise HTTPException(status_code=404, detail="Checklist item not found")

    item.status = body.status
    if body.notes is not None:
        item.notes = body.notes

    if body.status == ChecklistStatus.COMPLETE:
        item.completed_by = str(current_user.id)
        item.completed_at = datetime.now(timezone.utc)
    else:
        item.completed_by = None
        item.completed_at = None

    await audit_log(db, "period_checklist_item", str(item.id), "checklist_item_updated",
                    client_id=str(period.client_id), actor=current_user.email,
                    tenant_id=str(current_user.tenant_id),
                    details={"period_id": str(period.id), "item_key": item_key,
                             "status": body.status.value, "notes": body.notes})

    # Auto-advance: ca_signoff → CLOSED
    if item_key == "ca_signoff" and body.status == ChecklistStatus.COMPLETE:
        comparison = await _period_comparison(period, db)
        if not comparison["ready_for_signoff"]:
            raise HTTPException(status_code=409, detail={
                "message": "Sign-off is blocked. Resolve the listed close exceptions and retry.",
                "comparison": comparison,
            })
        period.status = PeriodStatus.CLOSED
        period.closed_at = datetime.now(timezone.utc)
        period.reviewed_by = str(current_user.id)
        client = (await db.execute(select(Client).where(Client.id == str(period.client_id)))).scalar_one_or_none()
        if client and (client.period_locked_until is None or client.period_locked_until < period.period_end):
            client.period_locked_until = period.period_end
        await audit_log(db, "period", str(period.id), "period_signed_off", client_id=str(period.client_id),
                        actor=current_user.email, tenant_id=str(current_user.tenant_id),
                        details={"live_tally": comparison.get("live_tally"),
                                 "bank_reconciliation": comparison.get("bank_reconciliation")})

    await db.commit()
    await db.refresh(item)
    return _serialize_item(item)


@router.get("/{period_id}/vat")
async def get_vat_return(
    period_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_user),
):
    """Get the VAT return for a period (creates a draft if none exists)."""
    period = await _get_period(period_id, current_user.tenant_id, db)

    if not period.is_vat_period:
        raise HTTPException(status_code=400, detail="Not a VAT period")

    if not period.vat_return:
        vat = VATReturn(
            period_id=period.id,
            tenant_id=current_user.tenant_id,
        )
        db.add(vat)
        await db.commit()
        await db.refresh(vat)
        return _serialize_vat(vat)

    return _serialize_vat(period.vat_return)


@router.patch("/{period_id}/vat")
async def update_vat_return(
    period_id: UUID,
    body: VATReturnUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_user),
):
    """Update VAT box values and recompute derived boxes 8, 13, 14."""
    period = await _get_period(period_id, current_user.tenant_id, db)

    if current_user.role not in ("ca_admin", "ca_staff", "super_admin"):
        raise HTTPException(status_code=403, detail="CA team access required")
    if period.status != PeriodStatus.OPEN:
        raise HTTPException(status_code=409, detail="VAT workpaper is locked because the accounting period is closed.")

    if not period.is_vat_period:
        raise HTTPException(status_code=400, detail="Not a VAT period")
    changed_fields = body.model_dump(exclude_none=True)
    if not changed_fields:
        raise HTTPException(status_code=422, detail="Enter at least one VAT workpaper value before saving.")
    if current_user.role == "ca_staff" and str(period.assigned_to) != str(current_user.id):
        raise HTTPException(status_code=403, detail="Only the assigned preparer or a CA admin may edit this VAT workpaper.")

    vat = period.vat_return
    if not vat:
        vat = VATReturn(period_id=period.id, tenant_id=current_user.tenant_id)
        db.add(vat)
        await db.flush()

    if vat.status == VATReturnStatus.SUBMITTED:
        raise HTTPException(status_code=409, detail="A submitted VAT return cannot be edited. Use the FTA amendment process and open a controlled adjustment period.")

    for field, val in changed_fields.items():
        setattr(vat, field, val)

    vat.recalculate()
    vat.status = VATReturnStatus.DRAFT
    vat.prepared_by = str(current_user.id)
    vat.prepared_at = datetime.now(timezone.utc)
    vat.approved_by = None
    vat.approved_at = None
    await audit_log(db, "vat_return", str(vat.id), "vat_workpaper_updated", client_id=str(period.client_id),
                    actor=current_user.email, tenant_id=str(current_user.tenant_id),
                    details={"period_id": str(period.id), "fields": sorted(changed_fields.keys())})
    await db.commit()
    await db.refresh(vat)
    return _serialize_vat(vat)


@router.patch("/{period_id}/vat/approve")
async def approve_vat_return(
    period_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_user),
):
    """CA approves the VAT return (step 23)."""
    period = await _get_period(period_id, current_user.tenant_id, db)

    if not period.vat_return:
        raise HTTPException(status_code=404, detail="VAT return not found")

    vat = period.vat_return
    if current_user.role not in ("ca_admin", "super_admin"):
        raise HTTPException(status_code=403, detail="Only a CA admin can approve a VAT return.")
    if vat.status != VATReturnStatus.DRAFT:
        raise HTTPException(status_code=409, detail="Only a draft VAT workpaper can be approved.")
    if not vat.prepared_by:
        raise HTTPException(status_code=409, detail="Prepare and save the VAT workpaper before requesting approval.")
    if vat.prepared_by == str(current_user.id):
        raise HTTPException(status_code=409, detail="The VAT workpaper approver must differ from its preparer.")
    if period.status != PeriodStatus.OPEN:
        raise HTTPException(status_code=409, detail="The VAT return cannot be approved after the period is closed.")
    close_check = await _period_comparison(period, db)
    if not close_check.get("live_tally", {}).get("available"):
        raise HTTPException(status_code=409, detail={
            "message": "VAT approval is blocked because live Tally data is unavailable.",
            "live_tally": close_check.get("live_tally"),
        })
    if close_check.get("unposted_voucher_count") or close_check.get("unverified_posting_count"):
        raise HTTPException(status_code=409, detail={
            "message": "VAT approval is blocked until all period vouchers are posted and read-back verified.",
            "unposted_voucher_count": close_check.get("unposted_voucher_count"),
            "unverified_posting_count": close_check.get("unverified_posting_count"),
        })
    raise HTTPException(status_code=409, detail={
        "message": "VAT approval is blocked until Form 201 box mapping, UAE VAT treatments, and live Tally VAT control-account reconciliation are CA-validated.",
        "blocking_issue": "VAT mapping and control-account reconciliation are not implemented as verified evidence yet.",
    })
@router.post("/{period_id}/ack")
async def upload_ack(
    period_id: UUID,
    body: ACKUpload,
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_user),
):
    """Store EmaraTax ACK and advance period to FILED (step 25)."""
    period = await _get_period(period_id, current_user.tenant_id, db)

    if not period.vat_return:
        raise HTTPException(status_code=404, detail="VAT return not found")

    vat = period.vat_return
    if current_user.role not in ("ca_admin", "super_admin"):
        raise HTTPException(status_code=403, detail="Only a CA admin can record a VAT filing acknowledgement.")
    if vat.status != VATReturnStatus.APPROVED:
        raise HTTPException(status_code=409, detail="Approve the VAT workpaper before recording its FTA acknowledgement.")
    if not body.emaratax_ref.strip():
        raise HTTPException(status_code=422, detail="Enter the EmaraTax submission reference.")
    vat.emaratax_ref = body.emaratax_ref
    vat.ack_file_path = body.ack_file_path
    vat.status = VATReturnStatus.SUBMITTED
    vat.submitted_at = datetime.now(timezone.utc)

    # Tick step 25
    item = next(
        (i for i in period.checklist_items if i.item_key == "upload_ack"), None
    )
    if item:
        item.status = ChecklistStatus.COMPLETE
        item.completed_by = str(current_user.id)
        item.completed_at = datetime.now(timezone.utc)

    # Auto-advance period to FILED
    period.status = PeriodStatus.FILED
    period.filed_at = datetime.now(timezone.utc)

    await audit_log(db, "vat_return", str(vat.id), "vat_return_filed", client_id=str(period.client_id),
                    actor=current_user.email, tenant_id=str(current_user.tenant_id),
                    details={"period_id": str(period.id), "emaratax_ref": body.emaratax_ref})

    await db.commit()
    return {"status": "FILED", "emaratax_ref": body.emaratax_ref}


def _serialize_vat(v: VATReturn) -> dict:
    return {
        "id": str(v.id),
        "period_id": str(v.period_id),
        "status": v.status.value,
        "boxes": {
            "box1": {"amount": float(v.box1_amount or 0), "vat": float(v.box1_vat or 0)},
            "box2": {"amount": float(v.box2_amount or 0), "vat": float(v.box2_vat or 0)},
            "box3": {"amount": float(v.box3_amount or 0), "vat": float(v.box3_vat or 0)},
            "box4": {"amount": float(v.box4_amount or 0)},
            "box5": {"amount": float(v.box5_amount or 0)},
            "box6": {"amount": float(v.box6_amount or 0), "vat": float(v.box6_vat or 0)},
            "box7": {"amount": float(v.box7_amount or 0), "vat": float(v.box7_vat or 0)},
            "box8_total_output_vat": float(v.box8_total_output_vat or 0),
            "box9": {"amount": float(v.box9_amount or 0), "vat": float(v.box9_vat or 0)},
            "box10": {"amount": float(v.box10_amount or 0), "vat": float(v.box10_vat or 0)},
            "box11": {"amount": float(v.box11_amount or 0), "vat": float(v.box11_vat or 0)},
            "box12": {"amount": float(v.box12_amount or 0), "vat": float(v.box12_vat or 0)},
            "box13_total_input_vat": float(v.box13_total_input_vat or 0),
            "box14_net_vat_due": float(v.box14_net_vat_due or 0),
        },
        "emaratax_ref": v.emaratax_ref,
        "ack_file_path": v.ack_file_path,
        "submitted_at": v.submitted_at.isoformat() if v.submitted_at else None,
        "approved_by": v.approved_by,
        "approved_at": v.approved_at.isoformat() if v.approved_at else None,
        "prepared_by": v.prepared_by,
        "prepared_at": v.prepared_at.isoformat() if v.prepared_at else None,
    }
