from datetime import datetime, timezone
from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, ConfigDict
from typing import Literal
from datetime import date
from decimal import Decimal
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
    """Evidence gates, with optional UAT comparisons rather than mandatory answers."""
    from app.services.accounting import POSTED_STATUSES
    from app.services.financial_reports import snapshot, balance_sheet
    from app.services.bank_reconciliation import reconciliation_bridge
    vouchers = (await db.execute(select(Voucher).where(Voucher.client_id == period.client_id,
        Voucher.tenant_id == period.tenant_id, Voucher.voucher_date >= period.period_start,
        Voucher.voucher_date <= period.period_end))).scalars().all()
    ignored = {"rejected", "cancelled", "voided"}
    unposted = [v for v in vouchers if v.status not in (*POSTED_STATUSES, *ignored, "verification_failed")]
    unverified = [v for v in vouchers if v.status == "verification_failed" or (v.status in POSTED_STATUSES and not v.tally_verified_at)]
    verified = [v for v in vouchers if v.status in POSTED_STATUSES and v.tally_verified_at]
    actual = {key: 0.0 for key in EXPECTED_FIGURE_KEYS}
    for v in verified:
        kind = (v.voucher_type or "").lower()
        if kind == "sales": actual["sales"] += float(v.amount)
        if kind == "purchase": actual["purchases"] += float(v.amount)
        for entry in v.approved_entries or v.ledger_entries or []:
            name = str(entry.get("ledger_name") or "").casefold()
            amount = float(entry.get("amount") or 0) * (1 if entry.get("is_debit") else -1)
            if name.startswith("input vat"): actual["input_vat"] += amount
            if name.startswith("output vat"): actual["output_vat"] -= amount
    actual["net_vat"] = actual["output_vat"] - actual["input_vat"]
    client = (await db.execute(select(Client).where(Client.id == period.client_id,
        Client.tenant_id == period.tenant_id))).scalar_one()
    available, error, financial = False, "", None
    try:
        from app.core.tally_routing import dashboard_tally_read
        async with dashboard_tally_read(client):
            financial = await snapshot(client, period.period_end)
        statements = balance_sheet(financial)
        if not statements["balanced"]: raise ValueError("Live financial balances do not reconcile")
        from app.services.accounting import verified_ledger_balances
        local=await verified_ledger_balances(db,client,period.period_end)
        live={r["name"]:r["balance"] for r in financial["ledgers"] if r["category"]!="stock"}
        differences=[name for name in set(local)|set(live) if abs(local.get(name,Decimal(0))-live.get(name,Decimal(0)))>Decimal("0.01")]
        if differences:raise ValueError("Clearbook and Tally ledger balances differ: "+", ".join(sorted(differences)[:10]))
        actual["stock_value"] = float(financial["stock"])
        available = True
    except Exception as exc:
        error = str(exc)
    recs = (await db.execute(select(BankReconciliation).where(
        BankReconciliation.client_id == period.client_id, BankReconciliation.tenant_id == period.tenant_id,
        BankReconciliation.status != "archived", BankReconciliation.period_start <= period.period_end,
        BankReconciliation.period_end >= period.period_start))).scalars().all()
    by_account = {}
    for rec in recs:
        by_account.setdefault(rec.bank_account.casefold(), []).append(rec)
    bank_checks = []
    for rows in by_account.values():
        ordered = sorted(rows, key=lambda r:r.period_start)
        overlap = any(a.period_end >= b.period_start for a,b in zip(ordered,ordered[1:]))
        from datetime import timedelta
        cursor = period.period_start
        for record in ordered:
            if record.period_start <= cursor <= record.period_end: cursor = record.period_end + timedelta(days=1)
        covered = cursor > period.period_end
        continuous = all(a.statement_balance == b.opening_balance for a,b in zip(ordered,ordered[1:]))
        for rec in ordered:
            bridge = await reconciliation_bridge(db, rec)
            bank_checks.append({"id": rec.id, "complete": rec.status == "completed" and not overlap and covered and continuous
                and bridge.get("balanced",False) and bridge.get("all_reviewed",False), "bridge": bridge})
        actual["bank_closing"] += float(ordered[-1].statement_balance or 0)
    required = {"post_salary","match_bank_lines","confirm_closing_balance","trial_balance","ar_ap_check",
        "vat_computation","post_depreciation","post_accruals","correction_journals","cash_reconciliation","stock_reconciliation"}
    items = {i.item_key:i for i in period.checklist_items}
    incomplete = sorted(key for key in required if key not in items or items[key].status not in
        (ChecklistStatus.COMPLETE, ChecklistStatus.NOT_APPLICABLE) or (items[key].status == ChecklistStatus.NOT_APPLICABLE and not items[key].notes))
    from app.services.accounting import bank_leg
    required_banks = {r["name"].casefold() for r in (financial or {}).get("ledgers",[]) if r.get("bank_account")
        and (r["balance"] or any(bank_leg(v,r["name"]) for v in verified))}
    missing_banks = sorted(required_banks-set(by_account))
    has_bank = bool(required_banks)
    bank_na = all(items.get(key) and items[key].status == ChecklistStatus.NOT_APPLICABLE and items[key].notes
        for key in ("match_bank_lines","confirm_closing_balance"))
    bank_complete = (bool(bank_checks) and not missing_banks and all(r["complete"] for r in bank_checks)) or (not has_bank and not recs and bank_na)
    expected = period.expected_figures or {}
    for key in expected:
        if key.startswith("stock_qty:") and financial:
            _, identity = key.split(":",1)
            name,unit = identity.rsplit("|",1)
            actual[key] = sum(r["qty"] for r in financial["stock_rows"] if
                r["item_name"].casefold() == name.casefold() and r["unit"].casefold() == unit.casefold())
    comparisons = {key:{"expected":value,"actual":round(actual.get(key,0),2),
        "variance":round(actual.get(key,0)-value,2),"matches":abs(actual.get(key,0)-value)<=.01}
        for key,value in expected.items()}
    ready = available and bank_complete and not unposted and not unverified and not incomplete and all(r["matches"] for r in comparisons.values())
    blockers=[]
    if not available:blockers.append("Live accounting verification: "+error)
    if unposted:blockers.append(f"{len(unposted)} transactions still need posting")
    if unverified:blockers.append(f"{len(unverified)} transactions need Tally read-back verification")
    if incomplete:blockers.append("Review checklist steps: "+", ".join(key.replace("_"," ") for key in incomplete))
    if not bank_complete:blockers.append("Complete bank statement coverage and review the book-to-statement reconciliation" + (": "+", ".join(missing_banks) if missing_banks else ""))
    if not all(r["matches"] for r in comparisons.values()):blockers.append("The optional test figures differ from actual accounting results")
    return {"blocking_issues":blockers,"period_id":str(period.id),"actual":actual,"expected":expected,"comparisons":comparisons,
        "complete":True,"comparison_mode":"optional_uat" if expected else "accounting_evidence",
        "ready_for_signoff":ready,"live_tally":{"available":available,"error":error,"checked_at":datetime.now(timezone.utc).isoformat()},
        "unposted_voucher_count":len(unposted),"unverified_posting_count":len(unverified),"incomplete_close_items":incomplete,
        "bank_reconciliation":{"statements":len(recs),"complete":bank_complete,"accounts":bank_checks,"missing_accounts":missing_banks},
        "source":"Verified Tally balances, verified Clearbook postings and reviewed bank reconciling evidence"}


class VATLedgerMapping(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ledger_name: str = Field(min_length=1, max_length=255)
    box: Literal[0,1,2,3,4,5,6,7,9,10]
    field: Literal["amount", "vat"]
    voucher_id: str | None = Field(default=None, max_length=36)
    normal_balance: Literal["debit", "credit"] | None = None
    emirate: Literal["Abu Dhabi","Dubai","Sharjah","Ajman","Umm Al Quwain","Ras Al Khaimah","Fujairah"] | None = None

class VATConfiguration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    return_start: date
    return_end: date
    input_ledger: str = Field(min_length=1, max_length=255)
    output_ledger: str = Field(min_length=1, max_length=255)
    mappings: list[VATLedgerMapping] = Field(min_length=1, max_length=500)
    review_note: str = Field(min_length=10, max_length=2000)

class VATConfigurationDraft(BaseModel):
    """Unsigned per-period settings and review choices, saved before preparation."""
    model_config = ConfigDict(extra="forbid")
    return_start: date
    return_end: date
    input_ledger: str = Field(default="", max_length=255)
    output_ledger: str = Field(default="", max_length=255)
    mappings: list[VATLedgerMapping] = Field(default_factory=list, max_length=500)
    review_note: str = Field(default="", max_length=2000)
    emirate: Literal["", "Abu Dhabi","Dubai","Sharjah","Ajman","Umm Al Quwain","Ras Al Khaimah","Fujairah"] = ""
    recommendation_boxes: dict[str, int] = Field(default_factory=dict)
    manual_boxes: dict[str, str] = Field(default_factory=dict)
    manual_fields: dict[str, Literal["amount", "vat"]] = Field(default_factory=dict)

class VATReturnUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    configuration: VATConfiguration | None = None
    box1_amount: Optional[Decimal] = Field(default=None,max_digits=15,decimal_places=2)
    box1_vat: Optional[Decimal] = Field(default=None,max_digits=15,decimal_places=2)
    box2_amount: Optional[Decimal] = Field(default=None,max_digits=15,decimal_places=2)
    box2_vat: Optional[Decimal] = Field(default=None,max_digits=15,decimal_places=2)
    box3_amount: Optional[Decimal] = Field(default=None,max_digits=15,decimal_places=2)
    box3_vat: Optional[Decimal] = Field(default=None,max_digits=15,decimal_places=2)
    box4_amount: Optional[Decimal] = Field(default=None,max_digits=15,decimal_places=2)
    box5_amount: Optional[Decimal] = Field(default=None,max_digits=15,decimal_places=2)
    box6_amount: Optional[Decimal] = Field(default=None,max_digits=15,decimal_places=2)
    box6_vat: Optional[Decimal] = Field(default=None,max_digits=15,decimal_places=2)
    box7_amount: Optional[Decimal] = Field(default=None,max_digits=15,decimal_places=2)
    box7_vat: Optional[Decimal] = Field(default=None,max_digits=15,decimal_places=2)
    box9_amount: Optional[Decimal] = Field(default=None,max_digits=15,decimal_places=2)
    box9_vat: Optional[Decimal] = Field(default=None,max_digits=15,decimal_places=2)
    box10_amount: Optional[Decimal] = Field(default=None,max_digits=15,decimal_places=2)
    box10_vat: Optional[Decimal] = Field(default=None,max_digits=15,decimal_places=2)
    box11_amount: Optional[Decimal] = Field(default=None,max_digits=15,decimal_places=2)
    box11_vat: Optional[Decimal] = Field(default=None,max_digits=15,decimal_places=2)
    box12_amount: Optional[Decimal] = Field(default=None,max_digits=15,decimal_places=2)
    box12_vat: Optional[Decimal] = Field(default=None,max_digits=15,decimal_places=2)


class ACKUpload(BaseModel):
    emaratax_ref: str = Field(min_length=1,max_length=100)
    ack_file_path: Optional[str] = None
    ack_document_id: str = Field(min_length=1, max_length=36)


def _filing_progress(period, keys, complete, actor_id):
    for item in getattr(period,"checklist_items",[]):
        if item.item_key in keys:
            item.status=ChecklistStatus.COMPLETE if complete else ChecklistStatus.PENDING
            item.completed_by=str(actor_id) if complete else None
            item.completed_at=datetime.now(timezone.utc) if complete else None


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
        "close_evidence": p.close_evidence or {},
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
        .where(ClientPeriod.id == str(period_id), *([ClientPeriod.tenant_id == str(tenant_id)] if tenant_id is not None else []))
        .with_for_update()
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
    client_query=select(Client).where(Client.id==str(body.client_id))
    if current_user.role!="super_admin":client_query=client_query.where(Client.tenant_id==tenant_id)
    client = (await db.execute(client_query)).scalar_one_or_none()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    tenant_id=client.tenant_id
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
        *([ClientPeriod.tenant_id == str(current_user.tenant_id)] if current_user.role != "super_admin" else [])
    ).options(selectinload(ClientPeriod.checklist_items))

    if client_id:
        q = q.where(ClientPeriod.client_id == str(client_id))
    else:
        from app.services.company_lifecycle import live
        q = q.where(live(ClientPeriod.client_id))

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


@router.patch("/{period_id}/vat-period")
async def mark_period_as_vat(
    period_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_user),
):
    """Convert an existing open accounting period into a VAT filing period."""
    period = await _get_period(period_id, current_user.tenant_id, db)
    if current_user.role not in ("ca_admin", "ca_staff", "super_admin"):
        raise HTTPException(status_code=403, detail="CA team access required to configure a VAT period.")
    if period.status != PeriodStatus.OPEN:
        raise HTTPException(status_code=409, detail="Only an open accounting period can be set up for VAT.")
    if period.is_vat_period:
        return _serialize_period(period)

    period.is_vat_period = True
    existing_keys = {item.item_key for item in period.checklist_items}
    for template in PERIOD_CHECKLIST:
        if template["key"] not in NON_VAT_STEPS or template["key"] in existing_keys:
            continue
        db.add(PeriodChecklistItem(
            period_id=period.id,
            tenant_id=period.tenant_id,
            step_number=template["step"],
            item_key=template["key"],
            phase=template["phase"],
            title=template["title"],
            description=template["description"],
            status=template["default_status"],
        ))
    await audit_log(db, "period", str(period.id), "period_marked_vat", client_id=str(period.client_id),
                    actor=current_user.email, tenant_id=str(period.tenant_id),
                    details={"period_start": str(period.period_start), "period_end": str(period.period_end)})
    await db.commit()
    period = await _get_period(period.id, current_user.tenant_id, db)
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
    import math
    if any(isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) for value in body.figures.values()):
        raise HTTPException(status_code=400, detail="Expected figures must be numeric")
    previous_figures = period.expected_figures or {}
    period.expected_figures = {key: round(float(value), 2) for key, value in body.figures.items()}
    await audit_log(db, "period", str(period.id), "expected_figures_updated", client_id=str(period.client_id),
                    actor=current_user.email, tenant_id=str(period.tenant_id),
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

    if period.status in (PeriodStatus.CLOSED, PeriodStatus.FILED):
        raise HTTPException(status_code=409, detail="Signed period evidence is locked. Use a controlled correction period.")
    if item_key in NON_VAT_STEPS:
        raise HTTPException(409,"Filing steps are updated by VAT preparation, CA approval and the filing acknowledgement. Use the VAT workpaper panel")
    if body.status == ChecklistStatus.NOT_APPLICABLE and not (body.notes or "").strip():
        raise HTTPException(422, "Explain why this step does not apply")
    if item_key == "ca_signoff" and body.status == ChecklistStatus.NOT_APPLICABLE:
        raise HTTPException(422, "CA sign-off cannot be marked not applicable")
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
                    tenant_id=str(period.tenant_id),
                    details={"period_id": str(period.id), "item_key": item_key,
                             "status": body.status.value, "notes": body.notes})

    # Auto-advance: ca_signoff → CLOSED
    if item_key == "ca_signoff" and body.status == ChecklistStatus.COMPLETE:
        comparison = await _period_comparison(period, db)
        if not comparison["ready_for_signoff"]:
            raise HTTPException(status_code=409, detail={
                "message": "Sign-off is blocked. Resolve the listed close exceptions and retry.",
                "comparison": comparison,
                "blocking_issues": comparison.get("blocking_issues",[]),
            })
        period.close_evidence = comparison
        period.status = PeriodStatus.CLOSED
        period.closed_at = datetime.now(timezone.utc)
        period.reviewed_by = str(current_user.id)
        client = (await db.execute(select(Client).where(Client.id == str(period.client_id)))).scalar_one_or_none()
        if client and (client.period_locked_until is None or client.period_locked_until < period.period_end):
            client.period_locked_until = period.period_end
        await audit_log(db, "period", str(period.id), "period_signed_off", client_id=str(period.client_id),
                        actor=current_user.email, tenant_id=str(period.tenant_id),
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


@router.put("/{period_id}/vat/configuration")
async def save_vat_configuration_draft(
    period_id: UUID,
    body: VATConfigurationDraft,
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_user),
):
    """Persist in-progress VAT settings and review selections without preparing or approving a return."""
    period = await _get_period(period_id, current_user.tenant_id, db)
    if current_user.role not in ("ca_admin", "ca_staff", "super_admin"):
        raise HTTPException(status_code=403, detail="CA team access required")
    if current_user.role == "ca_staff" and str(period.assigned_to) != str(current_user.id):
        raise HTTPException(status_code=403, detail="Only the assigned preparer or a CA admin may edit this VAT workpaper.")
    if not period.is_vat_period:
        raise HTTPException(status_code=400, detail="Not a VAT period")
    if period.status == PeriodStatus.FILED or (period.vat_return and period.vat_return.status == VATReturnStatus.SUBMITTED):
        raise HTTPException(status_code=409, detail="A filed VAT return is locked.")
    if body.return_start > body.return_end:
        raise HTTPException(status_code=422, detail="Return start must be on or before return end")

    vat = period.vat_return
    if not vat:
        vat = VATReturn(period_id=period.id, tenant_id=period.tenant_id)
        db.add(vat)
        await db.flush()
    evidence_data = dict(vat.evidence or {})
    draft = body.model_dump(mode="json")
    evidence_data["draft_configuration"] = draft
    prepared_configuration = evidence_data.get("configuration")
    if prepared_configuration:
        prepared_core = {key: prepared_configuration.get(key) for key in (
            "return_start", "return_end", "input_ledger", "output_ledger", "review_note")}
        prepared_core["mappings"] = [
            {key: value for key, value in row.items() if value is not None}
            for row in prepared_configuration.get("mappings", [])
        ]
        current_core = {key: draft[key] for key in (
            "return_start", "return_end", "input_ledger", "output_ledger", "review_note")}
        current_core["mappings"] = [
            {key: value for key, value in row.items() if value is not None}
            for row in draft["mappings"]
        ]
        evidence_data["configuration_changed_since_prepare"] = current_core != prepared_core
    vat.evidence = evidence_data

    client = (await db.execute(select(Client).where(
        Client.id == period.client_id, Client.tenant_id == period.tenant_id
    ))).scalar_one_or_none()
    if client:
        setup = dict(client.tally_setup or {})
        saved = dict(setup.get("vat_configuration") or {})
        guid = setup.get("company_guid")
        if guid:
            saved.update({
                "company_guid": guid,
                "input_ledger": body.input_ledger,
                "output_ledger": body.output_ledger,
                "mappings": [row.model_dump(exclude_none=True) for row in body.mappings if not row.voucher_id],
            })
            setup["vat_configuration"] = saved
            client.tally_setup = setup

    await audit_log(db, "vat_return", str(vat.id), "vat_workpaper_draft_saved",
        client_id=str(period.client_id), actor=current_user.email, tenant_id=str(period.tenant_id),
        details={"period_id": str(period.id), "mapping_count": len(body.mappings)})
    await db.commit()
    await db.refresh(vat)
    return {"saved": True, "draft_configuration": draft, "saved_at": datetime.now(timezone.utc).isoformat()}


@router.post("/{period_id}/vat/analyze")
async def analyze_vat_from_tally(
    period_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_user),
):
    """Read live Tally vouchers and reuse company-reviewed VAT rules.

    This is a read-only preview. It never assigns uncertain tax treatments or
    prepares/approves a return by itself.
    """
    period = await _get_period(period_id, current_user.tenant_id, db)
    if current_user.role not in ("ca_admin", "ca_staff", "super_admin"):
        raise HTTPException(status_code=403, detail="CA team access required")
    if not period.is_vat_period:
        raise HTTPException(status_code=400, detail="Not a VAT period")
    if current_user.role == "ca_staff" and str(period.assigned_to) != str(current_user.id):
        raise HTTPException(status_code=403, detail="Only the assigned preparer or a CA admin may prepare this VAT return.")

    client = (await db.execute(select(Client).where(
        Client.id == period.client_id, Client.tenant_id == period.tenant_id
    ))).scalar_one_or_none()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    try:
        from app.services.tally_report_data import tally_report_vouchers, tally_control_movements
        from app.services.linked_tally import TallyGateway, txt
        from app.core.tally_routing import dashboard_tally_read
        async with dashboard_tally_read(client):
            live = await tally_report_vouchers(client, period.period_start, period.period_end)
            identity = await TallyGateway(client, client.tally_company, period.period_start, period.period_end).object(
                "Company", client.tally_company, ["Name", "GUID"]
            )
        guid = txt(identity, "GUID")
        saved = (client.tally_setup or {}).get("vat_configuration") or {}
        saved_rules = saved.get("mappings", []) if saved.get("company_guid") == guid else []
    except Exception as exc:
        raise HTTPException(status_code=409, detail=f"Could not read the verified Tally company: {exc}")

    saved_by_name = {}
    for row in saved_rules:
        saved_by_name.setdefault(str(row.get("ledger_name", "")).strip().casefold(), []).append(row)
    ledger_stats = {}
    for voucher in live:
        party_key = str(voucher.get("party") or "").strip().casefold()
        for entry in voucher["entries"]:
            name = str(entry.get("ledger_name") or "").strip()
            if not name:
                continue
            key = name.casefold()
            stat = ledger_stats.setdefault(key, {"ledger_name": name, "entries": 0, "voucher_types": set(), "party_ledger": False, "evidence": []})
            stat["entries"] += 1
            stat["voucher_types"].add(str(voucher.get("type") or ""))
            if key == party_key:
                stat["party_ledger"] = True
            if len(stat["evidence"]) < 8:
                stat["evidence"].append({
                    "voucher_id": str(voucher.get("id") or ""),
                    "voucher_type": str(voucher.get("type") or ""),
                    "voucher_date": str(voucher.get("date") or ""),
                    "reference": str(voucher.get("number") or voucher.get("reference") or ""),
                    "party": str(voucher.get("party") or ""),
                    "narration": str(voucher.get("narration") or "")[:180],
                    "ledger_amount": float(entry.get("signed", entry.get("amount", 0))),
                })

    input_ledger, output_ledger = saved.get("input_ledger"), saved.get("output_ledger")
    recommendations = []
    chart = []
    chart_error = None
    try:
        from app.services.financial_reports import cash_flow_ledger_chart
        chart = await cash_flow_ledger_chart(client)
        categories = {row["name"].strip().casefold(): row["category"] for row in chart}
        for key, stat in ledger_stats.items():
            if key in saved_by_name or stat["party_ledger"]:
                continue
            category = categories.get(key)
            name = stat["ledger_name"].casefold()
            if category == "income":
                if "tourist" in name and "refund" in name:
                    box = 2
                elif "reverse charge" in name or "reverse-charge" in name:
                    box = 3
                elif "zero" in name or "export" in name:
                    box = 4
                elif "exempt" in name:
                    box = 5
                else:
                    box = 1
                recommendations.append({"ledger_name": stat["ledger_name"], "box": box, "field": "amount",
                    "reason": "Tally income ledger; confirm standard-rated, zero-rated, or exempt treatment.", "needs_review": True})
            elif category in ("purchases", "expenses"):
                if "reverse charge" in name or "reverse-charge" in name:
                    box = 10
                elif "import adjustment" in name:
                    box = 7
                elif "import" in name:
                    box = 6
                else:
                    box = 9
                recommendations.append({"ledger_name": stat["ledger_name"], "box": box, "field": "amount",
                    "reason": "Tally purchase/expense ledger; confirm input VAT treatment.", "needs_review": True})
            elif category == "tax" and "vat" in name:
                if "reverse charge" in name or "reverse-charge" in name:
                    box = 10
                elif "import adjustment" in name:
                    box = 7
                elif "import" in name:
                    box = 6
                elif "input" in name or "recoverable" in name:
                    box = 9
                elif "output" in name or "payable" in name:
                    box = 1
                else:
                    continue
                recommendations.append({"ledger_name": stat["ledger_name"], "box": box, "field": "vat",
                    "reason": "VAT control ledger; confirm input/output and return box.", "needs_review": True})
    except Exception as exc:
        chart_error = str(exc)

    tax_ledgers = [row["name"] for row in chart if row.get("category") == "tax"
        and "vat" in row["name"].casefold()]
    configured = (client.tally_setup or {}).get("vat_control_ledgers") or []
    if not input_ledger:
        matches = [name for name in configured if "input" in name.casefold() or "recoverable" in name.casefold()]
        if not matches:
            matches = [name for name in tax_ledgers if "input" in name.casefold() or "recoverable" in name.casefold()]
        input_ledger = matches[0] if len(matches) == 1 else None
    if not output_ledger:
        matches = [name for name in configured if "output" in name.casefold() or "payable" in name.casefold()]
        if not matches:
            matches = [name for name in tax_ledgers if "output" in name.casefold() or "payable" in name.casefold()]
        output_ledger = matches[0] if len(matches) == 1 else None

    # Auto-classify only when every occurrence is paired with a single,
    # matching VAT control line and a single candidate base ledger.
    observed, supported = {}, {}
    mixed_control_names, mixed_candidate_names = set(), set()
    category_by_name = {row["name"].strip().casefold(): row["category"] for row in chart}
    uncertain_terms = ("reverse charge", "reverse-charge", "import", "zero-rated", "zero rated", "exempt")
    for voucher in live:
        signed_by_name, candidates = {}, {}
        for entry in voucher["entries"]:
            key = str(entry.get("ledger_name") or "").strip().casefold()
            if not key:
                continue
            signed_by_name[key] = signed_by_name.get(key, Decimal(0)) + Decimal(str(entry.get("signed", 0)))
            category = category_by_name.get(key)
            if category in ("income", "purchases", "expenses"):
                candidates[key] = category
        input_tax = signed_by_name.get(str(input_ledger or "").strip().casefold(), Decimal(0))
        output_tax = signed_by_name.get(str(output_ledger or "").strip().casefold(), Decimal(0))
        tax_role = "input" if input_tax and not output_tax else "output" if output_tax and not input_tax else None
        if input_tax and output_tax:
            mixed_control_names.update((str(input_ledger).strip().casefold(), str(output_ledger).strip().casefold()))
            mixed_candidate_names.update(candidates)
        for key, category in candidates.items():
            role = "output" if category == "income" else "input"
            observed[key] = observed.get(key, 0) + 1
            if tax_role == role and len(candidates) == 1 and not any(term in key for term in uncertain_terms):
                supported[key] = supported.get(key, 0) + 1

    auto_classifications = []
    for key, count in supported.items():
        if count != observed.get(key) or key in saved_by_name or key in mixed_candidate_names:
            continue
        category = category_by_name.get(key)
        auto_classifications.append({"ledger_name": ledger_stats[key]["ledger_name"],
            "box": 1 if category == "income" else 9, "field": "amount",
            "reason": "Every period voucher for this ledger pairs it with the matching VAT control ledger.",
            "requires_emirate": category == "income", "evidence": ledger_stats[key]["evidence"][:8]})
    cash_bank_names = {row["name"].strip().casefold() for row in chart
        if row.get("parent", "").strip().casefold() in {"cash-in-hand", "bank accounts", "bank od a/c", "bank occ a/c"}}
    for key, stat in ledger_stats.items():
        if key in cash_bank_names and key not in saved_by_name:
            auto_classifications.append({"ledger_name": stat["ledger_name"], "box": 0, "field": "amount",
                "reason": "Cash or bank settlement ledger; excluded from VAT boxes automatically.", "evidence": stat["evidence"][:8]})
    for name, box in ((input_ledger, 9), (output_ledger, 1)):
        if name and str(name).strip().casefold() not in saved_by_name and str(name).strip().casefold() not in mixed_control_names:
            auto_classifications.append({"ledger_name": name, "box": box, "field": "vat",
                "reason": "Matched to the company’s configured input/output VAT control ledger.",
                "requires_emirate": box == 1, "evidence": ledger_stats.get(str(name).strip().casefold(), {}).get("evidence", [])[:8]})
    auto_names = {row["ledger_name"].strip().casefold() for row in auto_classifications}

    for row in recommendations:
        key = row["ledger_name"].strip().casefold()
        row["evidence"] = ledger_stats.get(key, {}).get("evidence", [])[:8]
        if key in mixed_control_names or key in mixed_candidate_names:
            row["reason"] = "Appears with both input and output VAT on a voucher; review as a possible reverse-charge or source-specific treatment."
            row["requires_source_review"] = True
    recommendations = [row for row in recommendations if row["ledger_name"].strip().casefold() not in auto_names]
    recommended_names = {row["ledger_name"].casefold() for row in recommendations}
    suggestions, unresolved = [], []
    for key, stat in sorted(ledger_stats.items(), key=lambda item: item[1]["ledger_name"].casefold()):
        rules = saved_by_name.get(key)
        if rules:
            suggestions.append({"ledger_name": stat["ledger_name"], "entries": stat["entries"],
                "suggested_rules": rules, "reason": "Previously approved for this Tally company", "needs_review": False})
        elif stat["party_ledger"]:
            suggestions.append({"ledger_name": stat["ledger_name"], "entries": stat["entries"],
                "suggested_rules": [{"ledger_name": stat["ledger_name"], "box": 0, "field": "amount"}],
                "reason": "Voucher party ledger; excluded from VAT boxes automatically", "needs_review": False})
        elif key not in auto_names:
            if key not in recommended_names:
                unresolved.append({"ledger_name": stat["ledger_name"], "entries": stat["entries"],
                    "voucher_types": sorted(stat["voucher_types"])})
    controls = {"input_movement": None, "output_movement": None}
    control_error = chart_error
    try:
        if input_ledger and output_ledger:
            movements = tally_control_movements(live, input_ledger, output_ledger)
            controls["input_movement"] = float(movements["input"])
            controls["output_movement"] = float(movements["output"])
        control_error = None
    except Exception as exc:
        control_error = str(exc)

    return {"from": str(period.period_start), "to": str(period.period_end), "company_guid": guid,
        "voucher_count": len(live), "suggestions": suggestions, "unresolved": unresolved,
        "recommendations": recommendations, "auto_classifications": auto_classifications,
        "auto_classified_count": len(auto_classifications), "input_ledger": input_ledger, "output_ledger": output_ledger,
        "control_movements": controls, "control_ledgers": {"input": input_ledger, "output": output_ledger},
        "control_error": control_error, "classification_error": chart_error,
        "saved_configuration": bool(saved_rules),
        "note": "Suggestions are a preview only. Confirm tax box treatment and Box 1 emirate before preparing the draft."}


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
    if period.status == PeriodStatus.FILED:
        raise HTTPException(status_code=409, detail="A filed return is locked.")

    if not period.is_vat_period:
        raise HTTPException(status_code=400, detail="Not a VAT period")
    changed_fields = body.model_dump(exclude_none=True, exclude={"configuration"})
    if any(key.startswith(("box11_", "box12_")) for key in changed_fields):
        raise HTTPException(422, "Boxes 11 and 12 are calculated totals, not editable input boxes")
    if not changed_fields and not body.configuration:
        raise HTTPException(status_code=422, detail="Enter a reviewed VAT mapping or workpaper value")
    if current_user.role == "ca_staff" and str(period.assigned_to) != str(current_user.id):
        raise HTTPException(status_code=403, detail="Only the assigned preparer or a CA admin may edit this VAT workpaper.")

    vat = period.vat_return
    if not vat:
        vat = VATReturn(period_id=period.id, tenant_id=period.tenant_id)
        db.add(vat)
        await db.flush()

    if vat.status == VATReturnStatus.SUBMITTED:
        raise HTTPException(status_code=409, detail="A submitted VAT return cannot be edited. Use the FTA amendment process and open a controlled adjustment period.")

    if body.configuration:
        from app.services.vat_workpaper import evidence
        try:
            checked = await evidence(db, period, body.configuration.model_dump(mode="json"))
        except Exception as exc:
            raise HTTPException(409, f"VAT reconciliation needs attention: {exc}")
        vat.evidence = checked
        vat.evidence = {**(vat.evidence or {}), "draft_configuration": {
            **(vat.evidence or {}).get("draft_configuration", {}),
            **body.configuration.model_dump(mode="json"),
        }, "configuration_changed_since_prepare": False}
        for field, val in checked["boxes"].items():
            if hasattr(vat, field): setattr(vat, field, Decimal(val))
    else:
        # A manual edit invalidates all previous evidence and requires re-preparation.
        vat.evidence = {}
        for field, val in changed_fields.items():
            setattr(vat, field, Decimal(str(val)))
    vat.recalculate()
    vat.status = VATReturnStatus.DRAFT
    vat.prepared_by = str(current_user.id)
    vat.prepared_at = datetime.now(timezone.utc)
    vat.approved_by = None
    vat.approved_at = None
    _filing_progress(period,{"generate_vat_workings"},bool(vat.evidence),current_user.id)
    _filing_progress(period,{"ca_vat_approval","emaratax_submission","upload_ack"},False,current_user.id)
    await audit_log(db, "vat_return", str(vat.id), "vat_workpaper_updated", client_id=str(period.client_id),
                    actor=current_user.email, tenant_id=str(period.tenant_id),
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
    if not period.is_vat_period:
        raise HTTPException(409, "This is not a configured VAT return period")
    if not (vat.evidence or {}).get("configuration"):
        raise HTTPException(409, "Prepare the VAT mapping and reconcile its control balances first")
    if (vat.evidence or {}).get("configuration_changed_since_prepare"):
        raise HTTPException(409, "VAT settings changed after preparation. Reconcile the workpaper again before CA approval.")
    from app.services.vat_workpaper import evidence
    try:
        checked = await evidence(db, period, vat.evidence["configuration"], require_closed=True)
    except Exception as exc:
        raise HTTPException(409, f"VAT approval needs attention: {exc}")
    if checked["fingerprint"] != vat.evidence.get("fingerprint") or checked["boxes"] != vat.evidence.get("boxes"):
        raise HTTPException(409, "VAT source records changed. Prepare and review the workpaper again")
    for field, value in checked["boxes"].items():
        if hasattr(vat, field) and Decimal(str(getattr(vat, field) or 0)) != Decimal(value):
            raise HTTPException(409, "VAT workpaper totals changed after reconciliation")
    vat.evidence = checked
    company = (await db.execute(select(Client).where(Client.id == period.client_id,
        Client.tenant_id == period.tenant_id))).scalar_one()
    configuration = checked["configuration"]
    company.tally_setup = {**(company.tally_setup or {}), "vat_configuration": {
        "company_guid": checked["company_guid"], "input_ledger": configuration["input_ledger"],
        "output_ledger": configuration["output_ledger"],
        "mappings": [row for row in configuration["mappings"] if not row.get("voucher_id")],
        "approved_by": str(current_user.id)}}
    vat.recalculate()
    vat.status = VATReturnStatus.APPROVED
    vat.approved_by = str(current_user.id)
    vat.approved_at = datetime.now(timezone.utc)
    _filing_progress(period,{"generate_vat_workings","ca_vat_approval"},True,current_user.id)
    await audit_log(db, "vat_return", str(vat.id), "vat_return_approved", client_id=period.client_id,
        tenant_id=period.tenant_id, actor=current_user.email, details={"fingerprint": checked["fingerprint"],
            "prepared_by":vat.prepared_by,"approved_by":str(current_user.id),
            "self_approved":vat.prepared_by == str(current_user.id),
            "approval_mode":"single_ca" if vat.prepared_by == str(current_user.id) else "independent"})
    await db.commit()
    return _serialize_vat(vat)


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
    from app.services.vat_workpaper import evidence
    try:
        checked = await evidence(db, period, vat.evidence["configuration"], require_closed=True)
    except Exception as exc:
        raise HTTPException(409, f"Filing evidence is no longer current: {exc}")
    if checked["fingerprint"] != vat.evidence.get("fingerprint"):
        raise HTTPException(409, "Transactions changed since VAT approval. Re-prepare and approve the return")
    vat.emaratax_ref = body.emaratax_ref
    from app.models.document import Document
    acknowledgement = (await db.execute(select(Document).where(Document.id == body.ack_document_id,
        Document.client_id == period.client_id, Document.tenant_id == period.tenant_id))).scalar_one_or_none()
    if not acknowledgement:
        raise HTTPException(422, "Upload the filing acknowledgement as evidence for this company")
    vat.ack_file_path = acknowledgement.s3_key
    vat.status = VATReturnStatus.SUBMITTED
    vat.submitted_at = datetime.now(timezone.utc)

    _filing_progress(period,{"emaratax_submission","upload_ack"},True,current_user.id)
    # Retain the acknowledgement step's completion metadata.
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
                    actor=current_user.email, tenant_id=str(period.tenant_id),
                    details={"period_id": str(period.id), "emaratax_ref": body.emaratax_ref})

    await db.commit()
    return {"status": "FILED", "emaratax_ref": body.emaratax_ref}


def _serialize_vat(v: VATReturn) -> dict:
    return {
        "id": str(v.id),
        "period_id": str(v.period_id),
        "status": v.status.value,
        "evidence": v.evidence or {},
        "emirates": {key:value for key,value in (v.evidence or {}).get("boxes",{}).items() if key.startswith("box1_") and key.count("_")==2},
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
