"""
Bank reconciliation: upload bank statement → AI parse → auto-match vouchers → auto-create drafts.
"""
import asyncio, csv, io, os, re, uuid, tempfile
from datetime import datetime, date
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, text, func
from sqlalchemy.exc import IntegrityError
from pydantic import BaseModel, Field

from app.core.database import get_db
from app.core.deps import get_current_user
from app.models.client import Client
from app.models.bank_reconciliation import BankReconciliation, BankTransaction
from app.models.voucher import Voucher
from app.models.document import Document
from app.services.ai_extraction_service import extract_bank_statement
from app.services.audit_service import log as audit_log
from app.services.bank_workflow import (read_book, coverage, prepare_lines, movement as line_amount,
                                        NO_SOURCE, check_prior_clearances, document_reference)
from app.models.audit_log import AuditLog
from app.services.bank_statements import transaction_key
from collections import Counter
import hashlib

router = APIRouter()

_MATCH_TOLERANCE_DAYS = 7   # match window for date similarity
_MATCH_AMOUNT_DIFF    = 0.01  # tolerance for amount match


# ── Serialiser ────────────────────────────────────────────────────────────────

def _txn_out(t: BankTransaction) -> dict:
    debit  = float(getattr(t, "debit",  None) or 0)
    credit = float(getattr(t, "credit", None) or 0)
    # Fallback for rows inserted before the new columns existed
    if debit == 0 and credit == 0:
        amt = float(t.amount or 0)
        if amt >= 0:
            credit = amt
        else:
            debit = abs(amt)
    return {
        "id": t.id,
        "date": t.transaction_date.isoformat() if t.transaction_date else "",
        "description": t.description or "",
        "reference": t.reference or "",
        "debit":   round(debit,  2),
        "credit":  round(credit, 2),
        "balance": float(getattr(t, "balance", None) or 0),
        "matched": bool(t.is_matched),
        "tally_ref": t.tally_ref,
        "suggested": getattr(t, "suggested_voucher_ref", None),
        "suggested_voucher_id": t.suggested_voucher_id,
        "suggested_voucher": getattr(t, "_suggested_voucher_details", None),
    }


async def _rec_out(rec: BankReconciliation, db: AsyncSession, run=None) -> dict:
    result = await db.execute(
        select(BankTransaction)
        .where(BankTransaction.reconciliation_id == rec.id)
        .order_by(BankTransaction.transaction_date)
    )
    txns = result.scalars().all()
    voucher_ids = {t.suggested_voucher_id for t in txns if t.suggested_voucher_id}
    if voucher_ids:
        voucher_rows = (await db.execute(select(Voucher).where(Voucher.id.in_(voucher_ids),
            Voucher.client_id == rec.client_id, Voucher.tenant_id == rec.tenant_id))).scalars().all()
        voucher_map = {str(v.id): v for v in voucher_rows}
        for txn in txns:
            voucher = voucher_map.get(str(txn.suggested_voucher_id or ""))
            if voucher:
                txn._suggested_voucher_details = {
                    "reference": voucher.voucher_number or voucher.bill_ref or voucher.tally_voucher_id or "",
                    "party": voucher.party_name or "",
                    "date": voucher.voucher_date.isoformat() if voucher.voucher_date else "",
                    "amount": float(voucher.amount or 0),
                    "status": voucher.status,
                    "verified": bool(voucher.tally_verified_at and voucher.status in ("synced_to_tally", "posted_to_tally")),
                    "bill_ref": voucher.bill_ref,
                }
    out_txns = [_txn_out(t) for t in txns]
    matched = sum(1 for t in out_txns if t["matched"])
    total_credits = sum(t["credit"] for t in out_txns)
    total_debits  = sum(t["debit"]  for t in out_txns)
    statement_balance_check = None
    if rec.opening_balance is not None:
        expected_closing = Decimal(str(rec.opening_balance)) + sum(
            (Decimal(str(t["credit"])) - Decimal(str(t["debit"])) for t in out_txns), Decimal("0"))
        closing = Decimal(str(rec.statement_balance or 0))
        statement_balance_check = {"opening": float(rec.opening_balance),
            "net_movement": round(total_credits - total_debits, 2),
            "expected_closing": float(expected_closing), "statement_closing": float(closing),
            "difference": float(expected_closing - closing),
            "balanced": expected_closing == closing}

    # Resolve client name
    client_name = ""
    try:
        cr = await db.execute(select(Client).where(Client.id == rec.client_id))
        c = cr.scalar_one_or_none()
        if c:
            client_name = c.name
    except Exception:
        pass

    from app.services.bank_reconciliation import reconciliation_bridge
    if not run and rec.status == "in_progress":
        saved = (await db.execute(select(AuditLog.details).where(
            AuditLog.tenant_id == rec.tenant_id, AuditLog.client_id == rec.client_id,
            AuditLog.entity_type == "bank_reconciliation", AuditLog.entity_id == rec.id,
            AuditLog.action == "bank_workflow_run"
        ).order_by(AuditLog.created_at.desc()).limit(1))).scalar_one_or_none()
    else:
        saved = None
    final = None
    if rec.status == "completed":
        final = (await db.execute(select(AuditLog.details).where(
            AuditLog.tenant_id == rec.tenant_id, AuditLog.client_id == rec.client_id,
            AuditLog.entity_type == "bank_reconciliation", AuditLog.entity_id == rec.id,
            AuditLog.action == "clearbook_reconciliation_completed"
        ).order_by(AuditLog.created_at.desc()).limit(1))).scalar_one_or_none()
        final = (final or {}).get("brs")
    if final:
        bridge = final["bridge"]
    elif run and run.get("error"):
        bridge = {"available": False, "balanced": False, "error": run["error"], "outstanding": []}
    else:
        bridge = await reconciliation_bridge(db, rec, book_balance=run["closing"] if run else None)

    return {
        "book_reconciliation": bridge,
        "workflow": run or saved,
        "final_brs": final,
        "statement_balance_check": statement_balance_check,
        "id": rec.id,
        "reconciliation_scope": "clearbook_statement_matching",
        "tally_bank_reconciliation_verified": False,
        "client_id": rec.client_id,
        "client_name": client_name,
        "bank_name": getattr(rec, "bank_name", None) or "",
        "filename": getattr(rec, "filename", None) or rec.bank_account or "",
        "source_document_id": getattr(rec, "source_document_id", None),
        "uploaded_at": rec.created_at.isoformat() if rec.created_at else "",
        "status": rec.status,
        "transactions": out_txns,
        "summary": {
            "total": len(out_txns),
            "matched": matched,
            "unmatched": len(out_txns) - matched,
            "total_credits": round(total_credits, 2),
            "total_debits": round(total_debits, 2),
            "opening_balance": float(rec.opening_balance) if rec.opening_balance is not None else None,
            "closing_balance": float(rec.statement_balance or 0),
        },
    }


# ── Auto-match helpers ─────────────────────────────────────────────────────────

async def _auto_match_and_suggest(
    txns: list[BankTransaction],
    client_id: str,
    tenant_id: str,
    db: AsyncSession,
    bank_account: str | None = None,
    actor: str | None = None,
    eligible=None,
):
    """
    For each transaction, look for an existing voucher with matching amount+date.
    Set suggested_voucher_id/ref.  For strong matches also set is_matched=True.
    """
    from app.services.accounting import bank_leg
    if not bank_account:
        return  # No account identity means no safe automatic match.
    # Limit locks to eligible bank vouchers in stable order.
    query = select(Voucher).where(
        Voucher.client_id == client_id,
        Voucher.tenant_id == tenant_id,
        Voucher.status.in_(["synced_to_tally", "posted_to_tally"]),
        Voucher.tally_verified_at.is_not(None),
    )
    if eligible is not None:
        query = query.where(Voucher.id.in_(eligible))
    result = await db.execute(query.order_by(Voucher.id).with_for_update())
    vouchers = result.scalars().all()
    sources = {}
    if eligible is not None:
        document_ids = {v.document_id for v in vouchers if v.id in eligible and v.document_id}
        if document_ids:
            sources = {doc.id: document_reference(doc) for doc in (await db.execute(
                select(Document).where(Document.tenant_id == tenant_id, Document.client_id == client_id,
                                       Document.status != "archived", Document.id.in_(document_ids))
            )).scalars()}
    already_used = {
        str(t.suggested_voucher_id) for t in txns
        if t.is_matched and t.suggested_voucher_id
    }
    already_used.update(str(value) for value in (await db.execute(select(BankTransaction.suggested_voucher_id).join(
        BankReconciliation, BankReconciliation.id == BankTransaction.reconciliation_id
    ).where(BankReconciliation.client_id == client_id, BankReconciliation.tenant_id == tenant_id,
            BankReconciliation.status != "archived", BankReconciliation.bank_account == bank_account, BankTransaction.is_matched == True,
            BankTransaction.suggested_voucher_id.is_not(None)))).scalars().all())

    for txn in txns:
        txn_amount = float(txn.debit or 0) if float(txn.debit or 0) > 0 else float(txn.credit or 0)
        # Direction guard: a bank debit (money out) can only be settled by a
        # Payment voucher, a bank credit (money in) only by a Receipt voucher.
        # Without this, a payment of 2,152.50 wrongly matches a purchase invoice
        # of 2,152.50, so no payment is ever created for it.
        wanted_type = "Payment" if float(txn.debit or 0) > 0 else "Receipt"
        candidates = []
        for v in vouchers:
            if (eligible is not None and v.id not in eligible) or str(v.id) in already_used:
                continue
            movement = bank_leg(v, bank_account)
            if not movement or (movement < 0) != (float(txn.debit or 0) > 0):
                continue
            v_amount = abs(float(movement))
            if v_amount == 0:
                continue
            if abs(v_amount - txn_amount) > _MATCH_AMOUNT_DIFF:
                continue
            if not v.voucher_date or not txn.transaction_date:
                continue
            delta = abs((v.voucher_date - txn.transaction_date).days)
            txn_ref = (txn.reference or "").strip().casefold()
            voucher_refs = [v.voucher_number, v.bill_ref, sources.get(getattr(v, "document_id", None))]
            voucher_refs.extend(re.findall(r"\b[A-Z][A-Z0-9]*(?:-[A-Z0-9]+){1,}\b", v.narration or "", re.I))
            voucher_refs.extend(str(e.get("bill_ref") or "") for e in (v.approved_entries or v.ledger_entries or []))
            # Statements often put the bank's payment/deposit reference in the
            # description while the voucher stores the supplier/customer bill
            # reference separately. Treat a complete reference token in either
            # statement field as exact; never use a partial substring.
            statement_text = " ".join((txn.reference or "", txn.description or "")).casefold()
            exact_reference = any(
                len(str(ref or "").strip()) >= 4
                and (txn_ref == str(ref).strip().casefold()
                     or re.search(rf"(?<![a-z0-9_/-]){re.escape(str(ref).strip().casefold())}(?![a-z0-9_/-])", statement_text))
                for ref in voucher_refs
            )
            if exact_reference or delta <= _MATCH_TOLERANCE_DAYS:
                candidates.append((v, delta, v_amount, exact_reference))
        # Never silently choose between two plausible vouchers, and never reuse a voucher.
        exact_candidates = [candidate for candidate in candidates if candidate[3]]
        best_candidates = exact_candidates if exact_candidates else candidates
        if len(best_candidates) == 1:
            v, delta, v_amount, _ = best_candidates[0]
            txn.suggested_voucher_id = str(v.id)
            txn.suggested_voucher_ref = str(v.voucher_number or v.bill_ref or v.tally_voucher_id or "Verified Tally voucher")
            already_used.add(str(v.id))
            # Only auto-match when there is exactly one plausible voucher in
            # the full date/reference window. An exact reference must not hide
            # a second same-amount candidate that still needs review.
            if (len(candidates) == 1 and best_candidates[0][3]
                    and line_amount(txn) == bank_leg(v, bank_account)
                    and sum(line_amount(other) == line_amount(txn) for other in txns) == 1):
                txn.is_matched = True
                txn.tally_ref = str(v.voucher_number or v.id)
                await audit_log(db, "bank_transaction", txn.id, "bank_line_auto_matched",
                    client_id=client_id, tenant_id=tenant_id, actor=actor,
                    details={"voucher_id": v.id, "voucher_reference": v.voucher_number or v.bill_ref or v.tally_voucher_id,
                        "amount": txn_amount, "match_basis": "exact_reference" if best_candidates[0][3] else "same_date",
                        "scope": "clearbook_only"})


async def _run_bank_workflow(db, rec, client, pending, user):
    from app.services.accounting import verified_posting_filters, bank_leg
    if rec.opening_balance is None or rec.statement_balance is None:
        return {"error": "Confirm the statement opening and closing balances before running."}
    lines = (await db.execute(select(BankTransaction).where(
        BankTransaction.reconciliation_id == rec.id))).scalars().all()
    if not lines or rec.opening_balance + sum(map(line_amount, lines)) != rec.statement_balance:
        return {"error": "Statement totals differ. Review the source before preparing drafts."}
    try:
        ledger, rows = await read_book(client, rec)
    except Exception:
        # Keep the uploaded source available for a safe retry after recovery.
        return {"error": "Live bank verification unavailable. Check Tally, company and bank balances, then retry."}
    verified = (await db.execute(select(Voucher).where(
        Voucher.tenant_id == rec.tenant_id, Voucher.client_id == rec.client_id,
        Voucher.voucher_date <= rec.period_end, *verified_posting_filters()))).scalars().all()
    linked, issues = coverage(verified, rows, rec, client.tally_company)
    prior = {v.id for v in verified if v.voucher_date < rec.period_start
             and v.tally_company == client.tally_company and v.declared_side != "opening_balances"
             and bank_leg(v, rec.bank_account)}
    reasons = {}
    if pending:
        undone = set((await db.execute(select(AuditLog.entity_id).where(
            AuditLog.tenant_id == rec.tenant_id, AuditLog.client_id == rec.client_id,
            AuditLog.entity_type == "bank_transaction", AuditLog.action == "bank_line_unmatched",
            AuditLog.entity_id.in_([t.id for t in pending])))).scalars())
        pending = [t for t in pending if t.id not in undone]
        reasons.update({key: "Match removed by a reviewer. Select a verified voucher manually." for key in undone})
    if pending:
        # A second live movement with the same amount must never be hidden by a missing link.
        if issues:
            counts = Counter(amount for _, amount in rows)
            linked = {v.id for v in verified if v.id in linked
                      and counts[bank_leg(v, rec.bank_account)] == 1}
            prior = {v.id for v in verified if v.id in prior
                     and not counts[bank_leg(v, rec.bank_account)]}
        for line in pending:
            line.suggested_voucher_id = None
            line.suggested_voucher_ref = None
        await _auto_match_and_suggest(pending, rec.client_id, rec.tenant_id, db,
                                      rec.bank_account, actor=user.email, eligible=linked | prior)
        reasons.update(await prepare_lines(db, rec, pending, rows, user))
        # Preserve the exact supplier-bill fallback for unique, uncovered lines.
        uncovered = [t for t in pending if not issues and reasons.get(t.id) == NO_SOURCE
                     and sum(line_amount(x) == line_amount(t) for x in pending) == 1]
        if uncovered:
            await _create_exact_supplier_settlement_drafts(uncovered, rec.client_id, rec.tenant_id,
                                                          db, rec.bank_account, actor=user.email)
            for line in uncovered:
                if line.suggested_voucher_id:
                    reasons[line.id] = "Exact supplier bill found. Review the draft."
    summary = {"closing": str(ledger["Closing"]), "opening": str(ledger["Opening"]),
               "movements": len(rows), "issues": issues, "review": reasons}
    await audit_log(db, "bank_reconciliation", rec.id, "bank_workflow_run",
                    client_id=rec.client_id, tenant_id=rec.tenant_id, actor=user.email,
                    details=summary)
    return {"closing": ledger["Closing"], "opening": ledger["Opening"],
            "movements": len(rows), "issues": issues, "review": reasons}


async def refresh_reconciliation_matches(db: AsyncSession, rec_id: str, tenant_id: str, user):
    """Idempotently refresh matches and invoice drafts for one open statement."""
    rec = (await db.execute(select(BankReconciliation).where(
        BankReconciliation.id == rec_id, BankReconciliation.tenant_id == tenant_id,
    ).with_for_update())).scalar_one_or_none()
    if not rec:
        raise HTTPException(404, "Reconciliation not found")
    if rec.status in ("completed", "archived"):
        raise HTTPException(409, "Completed and archived statements cannot be refreshed")
    owner = (await db.execute(select(Client).where(
        Client.id == rec.client_id, Client.tenant_id == tenant_id,
    ))).scalar_one_or_none()
    if not owner:
        raise HTTPException(404, "Client not found")
    if owner.period_locked_until and rec.period_start <= owner.period_locked_until:
        raise HTTPException(409, "This bank period is signed and locked. Reconciliation refresh is blocked")
    pending = (await db.execute(select(BankTransaction).where(
        BankTransaction.reconciliation_id == rec.id, BankTransaction.is_matched.is_(False),
    ).with_for_update())).scalars().all()
    run = await _run_bank_workflow(db, rec, owner, pending, user)
    await db.commit()
    return await _rec_out(rec, db, run)


BANK_CHARGE_WORDS = ("bank charge", "bank fee")
BANK_CHARGE_LEDGER = "Bank Charges"
BANK_CHARGE_COST_CENTRE = "Operations"
TRANSFER_PREFIXES = (
    "NEFT TO ", "NEFT FROM ", "IPP TO ", "IPP FROM ", "IMPS TO ", "IMPS FROM ",
    "RTGS TO ", "RTGS FROM ", "TRANSFER TO ", "TRANSFER FROM ",
)


async def _match_ledger(db, tenant_id: str, text: str, group: str) -> Optional[str]:
    """Longest active ledger in the given Tally group whose name appears in the text."""
    from app.models.ledger import Ledger
    rows = (await db.execute(
        select(Ledger).where(Ledger.tenant_id == tenant_id, Ledger.is_active == True, Ledger.group == group)
    )).scalars().all()
    hay = text.upper()
    best = None
    for row in rows:
        name = (row.tally_name or "").strip()
        if len(name) >= 4 and name.upper() in hay and (best is None or len(name) > len(best)):
            best = name
    return best


async def _resolve_bank_ledger(db, tenant_id: str, bank_ledger_name: str) -> str:
    """Use the Tally bank ledger name when the statement header contains it."""
    return await _match_ledger(db, tenant_id, bank_ledger_name, "Bank Accounts") or bank_ledger_name


async def _resolve_counterpart(db, tenant_id: str, description: str, is_credit: bool):
    """Return (ledger name, cost centre) for the other side of a bank line."""
    text = description.strip()
    if is_credit and re.search(r"\b(interest|savings interest)\b", text, re.I):
        return "Bank Interest Received", None
    if any(word in text.lower() for word in BANK_CHARGE_WORDS):
        return BANK_CHARGE_LEDGER, BANK_CHARGE_COST_CENTRE
    group = "Sundry Debtors" if is_credit else "Sundry Creditors"
    matched = await _match_ledger(db, tenant_id, text, group)
    if matched:
        return matched, None
    upper = text.upper()
    for prefix in TRANSFER_PREFIXES:
        if upper.startswith(prefix):
            text = text[len(prefix):]
            break
    return _infer_party_from_description(text, is_credit), None


async def _create_exact_supplier_settlement_drafts(
    txns: list[BankTransaction],
    client_id: str,
    tenant_id: str,
    db: AsyncSession,
    bank_ledger_name: str = "Bank Account",
    actor: str | None = None,
):
    """
    Create a review-only payment draft when a debit line identifies exactly one
    posted supplier bill by its exact reference and equals its full outstanding
    balance. This clears the payable through an Agst Ref allocation; it never
    records the expense a second time and is never posted automatically.
    """
    if not actor:
        raise ValueError("An authenticated preparer is required for bank-created drafts")
    from app.services.accounting import verified_posting_filters
    from app.services.bill_ledger import bill_rows
    from app.models.client import Client
    client = (await db.execute(select(Client).where(Client.id == client_id, Client.tenant_id == tenant_id))).scalar_one()
    invoices = (await db.execute(select(Voucher).where(Voucher.client_id == client_id,
        Voucher.tenant_id == tenant_id, *verified_posting_filters()))).scalars().all()
    try:
        bills = await bill_rows(db, client, max((t.transaction_date for t in txns), default=date.today()))
    except Exception:
        # Duplicate or inconsistent bill identities must never trigger a guessed settlement.
        bills = []
    created = 0
    for txn in txns:
        if txn.is_matched or txn.suggested_voucher_id or not Decimal(str(txn.debit or 0)) or Decimal(str(txn.credit or 0)):
            continue
        text_to_match = " ".join([txn.reference or "", txn.description or ""]).casefold()
        matching_bills = [b for b in bills if b["side"] == "ap" and b["outstanding"] > Decimal("0.005")
            and b["reference"].strip() and re.search(rf"(?<![a-z0-9]){re.escape(b['reference'].casefold())}(?![a-z0-9])", text_to_match)]
        if len(matching_bills) != 1:
            continue
        bill = matching_bills[0]
        amount = Decimal(str(txn.debit)).quantize(Decimal("0.01"))
        if bill["outstanding"] != amount:
            continue
        invoice = next((v for v in invoices if v.id == bill["voucher_id"]), None)
        if invoice is None:
            continue
        party = bill["party"]
        existing_settlement = (await db.execute(select(Voucher.id).where(
            Voucher.client_id == client_id, Voucher.tenant_id == tenant_id,
            Voucher.voucher_type == "Payment", Voucher.bill_ref == bill["reference"],
            Voucher.party_name == party, Voucher.status.notin_(["cancelled", "voided", "rejected"])
        ).limit(1))).scalar_one_or_none()
        if existing_settlement:
            continue
        amount_f = float(amount)
        entries = [
            {"ledger_name": party, "is_debit": True, "amount": amount_f, "bill_ref": bill["reference"], "notes": "Settlement of supplier invoice"},
            {"ledger_name": bank_ledger_name, "is_debit": False, "amount": amount_f, "notes": txn.description or ""},
        ]
        new_voucher = Voucher(
            id=str(uuid.uuid4()),
            tenant_id=tenant_id,
            client_id=client_id,
            voucher_type="Payment",
            voucher_date=txn.transaction_date,
            narration=txn.description or "",
            amount=amount,
            status="draft",
            created_by=actor,
            currency="AED",
            ledger_entries=entries,
            line_items=[{"ledger": party, "type": "debit", "amount": amount_f, "is_party": True},
                {"ledger": bank_ledger_name, "type": "credit", "amount": amount_f, "is_party": False}],
            party_name=party,
            bill_party=party,
            bill_ref=bill["reference"],
            declared_side="supplier_bill_settlement",
        )
        db.add(new_voucher)
        txn.suggested_voucher_id = new_voucher.id
        txn.suggested_voucher_ref = f"Draft payment for {party} · bill {bill['reference']}"
        await audit_log(db, "bank_transaction", txn.id, "supplier_bill_settlement_draft_created",
            client_id=client_id, tenant_id=tenant_id, actor=actor,
            details={"voucher_id": new_voucher.id, "bill_reference": bill["reference"],
                "party": party, "amount": amount_f, "automatic_posting": False})
        created += 1

    return created


def _infer_party_from_description(description: str, is_credit: bool) -> str:
    """
    Try to extract a counterpart ledger name from the transaction description.
    Falls back to "Sundry Debtors" (receipt) or "Sundry Creditors" (payment).
    """
    desc = description.strip()
    # Strip common bank prefixes to surface the party name
    for prefix in (
        "NEFT-", "IMPS-", "RTGS-", "UPI-", "CHQ-", "TRF-", "TRANSFER-",
        "CR-", "DR-", "BY ", "TO ", "FROM ", "RECEIPT-", "PAYMENT-",
        "FT-", "ONLINE TRANSFER ", "WIRE ", "ACH ",
    ):
        if desc.upper().startswith(prefix):
            desc = desc[len(prefix):].strip()
            break

    # Keep only the first meaningful segment (before / or - or numbers)
    # Remove reference numbers at the end (e.g. "ACME TRADING 123456789")
    desc = re.sub(r'\s+\d{6,}$', '', desc).strip()
    # Capitalise words
    desc = desc.title()

    if desc and len(desc) > 3:
        return desc

    return "Sundry Debtors" if is_credit else "Sundry Creditors"


# ── Pydantic schemas ──────────────────────────────────────────────────────────

class ReconciliationCreate(BaseModel):
    client_id: str
    period_start: date
    period_end: date
    bank_account: str
    statement_balance: Optional[float] = 0
    notes: Optional[str] = None


class OutstandingReview(BaseModel):
    voucher_id: str = Field(min_length=1, max_length=36)
    source_document_id: str = Field(min_length=1, max_length=36)
    reason: str = Field(min_length=5, max_length=1000)
    evidence_relevance_confirmed: bool = False

class ReconciliationPatch(BaseModel):
    reconciling_items: list[OutstandingReview] | None = Field(default=None, max_length=500)
    status: Optional[str] = None
    opening_balance: Decimal | None = Field(default=None, max_digits=15, decimal_places=2)
    statement_balance: Decimal | None = Field(default=None,max_digits=15,decimal_places=2)
    closing_balance: Decimal | None = Field(default=None,max_digits=15,decimal_places=2)
    notes: Optional[str] = None


class MatchPayload(BaseModel):
    transaction_id: str
    tally_ref: str
    reason: str | None = Field(default=None,max_length=1000)


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.post("/upload")
async def upload_bank_statement(
    client_id: str = Query(...),
    bank_ledger: str | None = Query(None),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_user),
):
    result = await db.execute(
        select(Client).where(Client.id == client_id, Client.tenant_id == current_user.tenant_id)
    )
    client = result.scalar_one_or_none()
    if not client:
        raise HTTPException(404, "Client not found")

    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in {".csv", ".xlsx", ".xls", ".pdf"}:
        raise HTTPException(400, "Only CSV, XLSX, XLS or PDF files are accepted")

    content = await file.read(25 * 1024 * 1024 + 1)
    if not content or len(content) > 25 * 1024 * 1024:
        raise HTTPException(413, "Choose a non-empty statement file up to 25 MB")
    content_hash = hashlib.sha256(content).hexdigest()

    # Save to temp file for AI extraction
    with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
        tmp.write(content)
        tmp_path = tmp.name

    try:
        ai_result = await asyncio.to_thread(extract_bank_statement, tmp_path)
    except Exception as e:
        ai_result = {"transactions": [], "error": str(e)}
    finally:
        try:
            os.unlink(tmp_path)
        except Exception:
            pass

    raw_transactions = ai_result.get("transactions") or []
    bank_name        = ai_result.get("bank_name")
    account_number   = ai_result.get("account_number")
    account_holder   = ai_result.get("account_holder")
    opening_balance  = ai_result.get("opening_balance")
    closing_balance  = ai_result.get("closing_balance")

    # Build a meaningful Tally ledger name for the bank account
    # e.g. "Emirates NBD Current Account" or just "Bank Account" as fallback
    if bank_name and account_number:
        bank_ledger_name = f"{bank_name} - {account_number}"
    elif bank_name:
        bank_ledger_name = bank_name
    elif account_number:
        bank_ledger_name = f"Bank Account - {account_number}"
    else:
        bank_ledger_name = "Bank Account"

    from app.api.v1.company_setup import live_bank_accounts
    try: available_accounts = await live_bank_accounts(client)
    except HTTPException: raise
    except Exception as exc: raise HTTPException(503,f"Cannot verify the statement bank account: {exc}")
    requested = bank_ledger or bank_ledger_name
    resolved = next((name for name in available_accounts if name.casefold()==requested.strip().casefold()),None)
    if not resolved:
        raise HTTPException(409,"Select this statement's actual Tally bank ledger before upload. Available accounts: "+", ".join(available_accounts))
    bank_ledger_name=resolved
    if not raw_transactions:
        raise HTTPException(
            400,
            f"No transactions found in uploaded file. AI message: {ai_result.get('error', 'Unknown error')}"
        )

    # Determine period from parsed rows
    dates = []
    for r in raw_transactions:
        try:
            d = datetime.strptime(r["date"], "%Y-%m-%d").date()
            dates.append(d)
        except Exception:
            pass

    period_start = min(dates) if dates else date.today().replace(day=1)
    period_end   = max(dates) if dates else date.today()
    try:
        period_start = date.fromisoformat(ai_result["period_start"]) if ai_result.get("period_start") else period_start
        period_end = date.fromisoformat(ai_result["period_end"]) if ai_result.get("period_end") else period_end
    except ValueError:
        raise HTTPException(422, "Review the statement header period dates")
    if period_start > period_end or any(d < period_start or d > period_end for d in dates):
        raise HTTPException(422, "Statement movements fall outside its header period")
    if client.period_locked_until and period_start <= client.period_locked_until:
        raise HTTPException(409, "This bank period is signed and locked. Upload the statement as read-only evidence or use a controlled correction period")

    normalized_bank = bank_ledger_name.strip().lower()
    lock_key = int.from_bytes(hashlib.sha256(f"{current_user.tenant_id}:{client_id}:{normalized_bank}".encode()).digest()[:8], "big", signed=True)
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key})
    incoming = []
    for row in raw_transactions:
        try:
            parsed_date = date.fromisoformat(row["date"])
        except (ValueError, KeyError, TypeError):
            continue
        debit, credit = Decimal(str(row.get("debit") or 0)), Decimal(str(row.get("credit") or 0))
        if not debit.is_finite() or not credit.is_finite() or debit < 0 or credit < 0 or (debit and credit):
            raise HTTPException(422,"Each statement line must contain one nonnegative debit or credit, never both")
        description = str(row.get("description") or "")
        if debit == 0 and credit == 0 or re.match(r"^(opening|closing) balance", description.strip().lower()):
            continue
        incoming.append(transaction_key({"transaction_date": parsed_date, "description": description, "reference": row.get("reference"), "debit": debit, "credit": credit, "balance": row.get("balance")}))
    existing = (await db.execute(select(BankReconciliation).where(
        BankReconciliation.client_id == client_id, BankReconciliation.tenant_id == current_user.tenant_id,
        func.lower(func.trim(BankReconciliation.bank_account)) == normalized_bank, BankReconciliation.status != "archived",
        BankReconciliation.period_start <= period_end, BankReconciliation.period_end >= period_start,
    ))).scalars().all()
    for previous in existing:
        previous_rows = (await db.execute(select(BankTransaction).where(BankTransaction.reconciliation_id == previous.id))).scalars().all()
        signatures = [transaction_key({key: getattr(row, key) for key in ("transaction_date", "description", "reference", "debit", "credit", "balance")}) for row in previous_rows]
        if incoming and Counter(incoming) == Counter(signatures):
            raise HTTPException(409, f"This statement is already uploaded as reconciliation {previous.id}. Open the existing reconciliation instead")
        if set(incoming).intersection(signatures):
            raise HTTPException(409, f"This statement overlaps reconciliation {previous.id}. Review the existing upload before importing a replacement")

    # Preserve the original statement in the evidence store. Reuse an identical
    # active document for duplicate uploads rather than creating duplicate blobs.
    document_lock_key = int.from_bytes(hashlib.sha256(
        f"{current_user.tenant_id}:{client_id}:{content_hash}".encode()).digest()[:8], "big", signed=True)
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": document_lock_key})
    source_document = (await db.execute(select(Document).where(
        Document.tenant_id == current_user.tenant_id, Document.client_id == client_id,
        Document.content_hash == content_hash, Document.status != "archived",
    ))).scalar_one_or_none()
    if source_document is None:
        source_document_id = str(uuid.uuid4())
        s3_key = f"documents/{current_user.tenant_id}/{client_id}/{source_document_id}{ext}"
        content_types = {".pdf": "application/pdf", ".csv": "text/csv",
            ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ".xls": "application/vnd.ms-excel"}
        try:
            from app.api.v1.documents import _upload_to_s3
            await asyncio.to_thread(_upload_to_s3, content, s3_key, content_types.get(ext, "application/octet-stream"))
        except Exception as exc:
            raise HTTPException(503, f"Could not retain the original bank statement in document storage: {exc}")
        source_document = Document(id=source_document_id, tenant_id=current_user.tenant_id,
            client_id=client_id, file_name=file.filename or "bank-statement" , file_type=ext.lstrip("."),
            s3_key=s3_key, content_hash=content_hash, status="uploaded", document_type="bank_statement",
            uploaded_by=current_user.email)
        db.add(source_document)
        # Insert the referenced document first, keeping both writes in one transaction.
        await db.flush()
        await audit_log(db, "document", source_document.id, "bank_statement_source_retained",
            client_id=client_id, tenant_id=current_user.tenant_id, actor=current_user.email,
            details={"file_name": source_document.file_name, "content_hash": content_hash})

    rec = BankReconciliation(
        id=str(uuid.uuid4()),
        tenant_id=current_user.tenant_id,
        client_id=client_id,
        period_start=period_start,
        period_end=period_end,
        bank_account=bank_ledger_name,
        bank_name=bank_name,
        filename=file.filename,
        source_document_id=source_document.id,
        opening_balance=Decimal(str(opening_balance)) if opening_balance is not None else None,
        statement_balance=Decimal(str(closing_balance)) if closing_balance is not None else Decimal("0"),
        status="in_progress",
    )
    db.add(rec)
    await db.flush()

    txn_objects = []
    for r in raw_transactions:
        try:
            txn_date = datetime.strptime(r["date"], "%Y-%m-%d").date()
        except Exception:
            continue

        debit  = Decimal(str(r.get("debit")  or 0))
        credit = Decimal(str(r.get("credit") or 0))
        # Balance lines are not transactions: skip zero rows and opening/closing balance lines.
        desc_l = str(r.get("description") or "").strip().lower()
        if (debit == 0 and credit == 0) or re.match(r"^(opening|closing) balance", desc_l):
            continue
        amount = credit - debit
        balance_val = r.get("balance")

        txn = BankTransaction(
            id=str(uuid.uuid4()),
            reconciliation_id=rec.id,
            bank_account=bank_ledger_name,
            tenant_id=current_user.tenant_id,
            transaction_date=txn_date,
            description=str(r.get("description") or ""),
            amount=amount,
            debit=debit,
            credit=credit,
            balance=Decimal(str(balance_val)) if balance_val is not None else None,
            reference=str(r.get("reference") or "") or None,
            is_matched=False,
        )
        db.add(txn)
        txn_objects.append(txn)

    await db.flush()

    run = await _run_bank_workflow(db, rec, client, txn_objects, current_user)

    # Balance proof: opening balance + net movement must equal the statement's closing balance
    net = sum((t.amount for t in txn_objects), Decimal("0"))
    balance_check = None
    if opening_balance is not None and closing_balance is not None:
        expected = Decimal(str(opening_balance)) + net
        diff = expected - Decimal(str(closing_balance))
        balance_check = {
            "opening": float(opening_balance),
            "net_movement": float(net),
            "expected_closing": float(expected),
            "statement_closing": float(closing_balance),
            "difference": float(diff),
            "balanced": abs(diff) < Decimal("0.01"),
        }

    await db.commit()
    await db.refresh(rec)
    out = await _rec_out(rec, db, run)
    out["balance_check"] = balance_check
    return out


@router.post("")
async def create_reconciliation(
    payload: ReconciliationCreate,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_user),
):
    result = await db.execute(
        select(Client).where(Client.id == payload.client_id, Client.tenant_id == current_user.tenant_id)
    )
    client = result.scalar_one_or_none()
    if not client:
        raise HTTPException(404, "Client not found")

    rec = BankReconciliation(
        id=str(uuid.uuid4()),
        tenant_id=current_user.tenant_id,
        client_id=payload.client_id,
        period_start=payload.period_start,
        period_end=payload.period_end,
        bank_account=payload.bank_account,
        statement_balance=Decimal(str(payload.statement_balance or 0)),
        status="draft",
        notes=payload.notes,
    )
    db.add(rec)
    await db.commit()
    await db.refresh(rec)
    return await _rec_out(rec, db)


@router.get("/client/{client_id}")
async def list_reconciliations(
    client_id: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_user),
):
    result = await db.execute(
        select(BankReconciliation).where(
            BankReconciliation.client_id == client_id,
            BankReconciliation.tenant_id == current_user.tenant_id,
            BankReconciliation.status != "archived",
        ).order_by(BankReconciliation.created_at.desc())
    )
    recs = result.scalars().all()
    return [{"id": r.id, "period_start": r.period_start, "period_end": r.period_end,
             "bank_account": r.bank_account, "status": r.status} for r in recs]


@router.get("/{rec_id}")
async def get_reconciliation(
    rec_id: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_user),
):
    result = await db.execute(
        select(BankReconciliation).where(
            BankReconciliation.id == rec_id,
            BankReconciliation.tenant_id == current_user.tenant_id,
        )
    )
    rec = result.scalar_one_or_none()
    if not rec:
        raise HTTPException(404, "Reconciliation not found")
    return await _rec_out(rec, db)


@router.post("/{rec_id}/refresh-matches")
async def refresh_matches(
    rec_id: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_user),
):
    return await refresh_reconciliation_matches(db, rec_id, current_user.tenant_id, current_user)


@router.patch("/{rec_id}")
async def patch_reconciliation(
    rec_id: str,
    payload: ReconciliationPatch,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_user),
):
    result = await db.execute(
        select(BankReconciliation).where(
            BankReconciliation.id == rec_id,
            BankReconciliation.tenant_id == current_user.tenant_id,
        ).with_for_update()
    )
    rec = result.scalar_one_or_none()
    if not rec:
        raise HTTPException(404, "Reconciliation not found")
    owner = (await db.execute(select(Client).where(Client.id == rec.client_id))).scalar_one()
    if owner.period_locked_until and rec.period_start <= owner.period_locked_until:
        raise HTTPException(409, "This bank period is signed and locked. Use a controlled correction period")
    if rec.status == "archived":
        raise HTTPException(409, "Archived duplicate statements are retained as read-only evidence")
    if rec.status == "completed":
        if current_user.role not in ("ca_admin", "super_admin") or payload.status != "in_progress":
            raise HTTPException(409, "A CA admin must reopen this reconciliation before editing")
        await audit_log(db, "bank_reconciliation", rec.id, "reconciliation_reopened", client_id=rec.client_id, tenant_id=rec.tenant_id, actor=current_user.email)
    if payload.opening_balance is not None:
        rec.opening_balance = payload.opening_balance
    if payload.reconciling_items is not None:
        rec.reconciling_items = [row.model_dump() for row in payload.reconciling_items]
        if len({r["voucher_id"] for r in rec.reconciling_items}) != len(rec.reconciling_items):
            raise HTTPException(422, "Each outstanding voucher may appear only once")
        await audit_log(db, "bank_reconciliation", rec.id, "outstanding_items_reviewed",
            client_id=rec.client_id, tenant_id=rec.tenant_id, actor=current_user.email,
            details={"items": rec.reconciling_items})
    if payload.statement_balance is not None:
        rec.statement_balance = Decimal(str(payload.statement_balance))
    if payload.status:
        if payload.status not in ("draft", "in_progress", "completed"):
            raise HTTPException(422, "Invalid reconciliation status")
        if payload.status == "completed":
            if current_user.role not in ("ca_admin", "super_admin"):
                raise HTTPException(403, "A CA admin must complete bank reconciliation")
            lines = (await db.execute(select(BankTransaction).where(BankTransaction.reconciliation_id == rec.id).with_for_update())).scalars().all()
            ids = {line.suggested_voucher_id for line in lines if line.suggested_voucher_id}
            from app.services.accounting import verified_posting_filters, bank_leg
            verified = (await db.execute(select(Voucher).where(
                Voucher.client_id == rec.client_id, Voucher.tenant_id == rec.tenant_id,
                Voucher.voucher_date <= rec.period_end, *verified_posting_filters()
            ).with_for_update())).scalars().all()
            by_id = {v.id: v for v in verified if v.tally_company == owner.tally_company}
            if not rec.source_document_id or not (await db.execute(select(Document.id).where(
                Document.id == rec.source_document_id, Document.tenant_id == rec.tenant_id,
                Document.client_id == rec.client_id, Document.status != "archived"
            ))).scalar_one_or_none():
                raise HTTPException(409, "Retain a source statement before final sign-off")
            if not lines or len(lines) != len(ids) or any(
                not line.is_matched or line.suggested_voucher_id not in by_id
                or not rec.period_start <= line.transaction_date <= rec.period_end
                or bank_leg(by_id[line.suggested_voucher_id], rec.bank_account) != line_amount(line)
                or not line_amount(line) for line in lines
            ):
                raise HTTPException(409, "Resolve every statement line and verify the matched vouchers in Tally before completion")
            if rec.opening_balance is None:
                raise HTTPException(409, "Review the statement's opening balance before completion")
            opening = Decimal(str(rec.opening_balance))
            closing = Decimal(str(payload.statement_balance if payload.statement_balance is not None else rec.statement_balance or 0))
            calculated = opening + sum(Decimal(str(line.credit or 0)) - Decimal(str(line.debit or 0)) for line in lines)
            if calculated != closing:
                raise HTTPException(409, "Opening balance plus statement movements does not equal the closing statement balance")
            from app.services.bank_reconciliation import reconciliation_bridge
            try:
                ledger, rows = await read_book(owner, rec)
            except Exception as exc:
                raise HTTPException(409, "Live bank verification failed. Check the Tally connection and retry.") from exc
            _, issues = coverage(verified, rows, rec, owner.tally_company)
            if issues:
                raise HTTPException(409, issues[0])
            bridge = await reconciliation_bridge(db, rec, book_balance=ledger["Closing"])
            if not bridge.get("available") or not bridge.get("balanced") or not bridge.get("all_reviewed"):
                raise HTTPException(409, {"message": "Reconcile the book balance and review all outstanding items before completion", "bridge": bridge})
            historical = ids | {item["voucher_id"] for item in bridge["outstanding"]}
            try:
                await check_prior_clearances(owner, rec, [v for v in verified if v.id in historical])
            except Exception as exc:
                raise HTTPException(409, "Recheck prior-period vouchers against Tally before sign-off.") from exc
            snapshot = {
                "company": owner.tally_company, "account": rec.bank_account,
                "start": str(rec.period_start), "end": str(rec.period_end),
                "approved_by": current_user.email, "approved_at": datetime.utcnow().isoformat() + "Z",
                "source": rec.filename, "opening": str(opening), "book_opening": str(ledger["Opening"]),
                "bridge": bridge, "lines": [
                    {"date": str(t.transaction_date), "reference": t.reference or t.description,
                     "movement": str(line_amount(t)), "voucher_id": t.suggested_voucher_id,
                     "voucher": by_id[t.suggested_voucher_id].voucher_number or t.tally_ref,
                     "tally_id": (by_id[t.suggested_voucher_id].tally_verification or {}).get("tally_master_id")
                     or by_id[t.suggested_voucher_id].tally_voucher_id}
                    for t in sorted(lines, key=lambda t: (t.transaction_date, t.id))
                ],
            }
            await audit_log(db, "bank_reconciliation", rec.id, "clearbook_reconciliation_completed",
                            client_id=rec.client_id, tenant_id=rec.tenant_id, actor=current_user.email,
                            details={"scope": "Clearbook statement matching only",
                                     "tally_native_reconciled": False, "brs": snapshot})
        rec.status = payload.status
    if payload.statement_balance is not None:
        rec.statement_balance = Decimal(str(payload.statement_balance))
    if payload.closing_balance is not None:
        rec.closing_balance = Decimal(str(payload.closing_balance))
    if payload.notes is not None:
        rec.notes = payload.notes
    await db.commit()
    return await _rec_out(rec, db)


@router.delete("/{rec_id}")
async def delete_reconciliation(
    rec_id: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_user),
):
    result = await db.execute(
        select(BankReconciliation).where(
            BankReconciliation.id == rec_id,
            BankReconciliation.tenant_id == current_user.tenant_id,
        ).with_for_update()
    )
    rec = result.scalar_one_or_none()
    if not rec:
        raise HTTPException(404, "Reconciliation not found")
    if rec.status in ("completed","archived"):
        raise HTTPException(409,"Signed or archived bank evidence cannot be deleted")
    rows=(await db.execute(select(BankTransaction).where(BankTransaction.reconciliation_id==rec.id))).scalars().all()
    if any(t.is_matched or t.suggested_voucher_id for t in rows):
        raise HTTPException(409, "Resolve linked vouchers before deleting this statement")
    await db.delete(rec)
    await db.commit()
    return {"success": True}


@router.post("/{rec_id}/match")
async def manual_match(
    rec_id: str,
    payload: MatchPayload,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_user),
):
    rec = (await db.execute(select(BankReconciliation).where(
        BankReconciliation.id == rec_id,
        BankReconciliation.tenant_id == current_user.tenant_id,
    ).with_for_update())).scalar_one_or_none()
    if not rec:
        raise HTTPException(404, "Reconciliation not found")
    owner = (await db.execute(select(Client).where(Client.id == rec.client_id))).scalar_one()
    if owner.period_locked_until and rec.period_start <= owner.period_locked_until:
        raise HTTPException(409, "This bank period is signed and locked. Use a controlled correction period")
    if rec.status in ("completed", "archived"):
        raise HTTPException(409, "Reopen this reconciliation before changing its matches")
    result = await db.execute(
        select(BankTransaction).where(
            BankTransaction.reconciliation_id == rec_id,
            BankTransaction.id == payload.transaction_id,
        ).with_for_update()
    )
    txn = result.scalar_one_or_none()
    if not txn:
        raise HTTPException(404, "Transaction not found")
    vresult = await db.execute(select(Voucher).where(
        Voucher.client_id == rec.client_id,
        Voucher.tenant_id == current_user.tenant_id,
        (Voucher.id == payload.tally_ref) | (Voucher.voucher_number == payload.tally_ref) |
        (Voucher.tally_voucher_id == payload.tally_ref),
    ).with_for_update())
    voucher = vresult.scalar_one_or_none()
    if not voucher:
        raise HTTPException(404, "Choose a Clearbook voucher that matches this statement line.")
    if voucher.status not in ("synced_to_tally", "posted_to_tally") or not voucher.tally_verified_at:
        raise HTTPException(409, "Only a posted and verified Tally voucher can be matched. Review and post the draft first.")
    reused = await db.execute(select(BankTransaction).join(BankReconciliation, BankReconciliation.id == BankTransaction.reconciliation_id).where(
        BankTransaction.suggested_voucher_id == voucher.id,
        BankReconciliation.bank_account == rec.bank_account,
        BankTransaction.is_matched == True,
        BankTransaction.id != txn.id,
    ))
    if reused.scalar_one_or_none():
        raise HTTPException(409, "This voucher is already matched to another bank line.")
    txn_amount = float(txn.debit or 0) if float(txn.debit or 0) else float(txn.credit or 0)
    from app.services.bank_reconciliation import validate_clearance
    try:validate_clearance(voucher,txn,rec.bank_account,payload.reason)
    except ValueError as exc:raise HTTPException(409,str(exc))
    txn.is_matched = True
    txn.tally_ref = payload.tally_ref
    txn.suggested_voucher_id = voucher.id
    txn.suggested_voucher_ref = str(voucher.voucher_number or voucher.id)
    await audit_log(db, "bank_transaction", txn.id, "bank_line_matched", client_id=rec.client_id, tenant_id=rec.tenant_id, actor=current_user.email, details={"voucher_id": voucher.id, "amount": txn_amount, "reason":payload.reason, "scope": "clearbook_only"})
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "Another statement line already consumed this voucher. Refresh the reconciliation")

    rec_result = await db.execute(
        select(BankReconciliation).where(BankReconciliation.id == rec_id)
    )
    rec = rec_result.scalar_one_or_none()
    return await _rec_out(rec, db)


@router.post("/{rec_id}/unmatch")
async def manual_unmatch(
    rec_id: str,
    transaction_id: str = Query(...),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_user),
):
    rec = (await db.execute(select(BankReconciliation).where(BankReconciliation.id == rec_id, BankReconciliation.tenant_id == current_user.tenant_id).with_for_update())).scalar_one_or_none()
    if not rec:
        raise HTTPException(404, "Reconciliation not found")
    if rec.status in ("completed", "archived"):
        raise HTTPException(409, "Reopen this reconciliation before changing its matches")
    result = await db.execute(
        select(BankTransaction).where(
            BankTransaction.reconciliation_id == rec_id,
            BankTransaction.id == transaction_id,
        )
    )
    txn = result.scalar_one_or_none()
    if not txn:
        raise HTTPException(404, "Transaction not found")
    owner = (await db.execute(select(Client).where(
        Client.id == rec.client_id, Client.tenant_id == rec.tenant_id))).scalar_one()
    if owner.period_locked_until and rec.period_start <= owner.period_locked_until:
        raise HTTPException(409, "This bank period is signed and locked")
    txn.is_matched = False
    txn.tally_ref = None
    txn.suggested_voucher_id = None
    txn.suggested_voucher_ref = None
    await audit_log(db, "bank_transaction", txn.id, "bank_line_unmatched", client_id=rec.client_id, tenant_id=rec.tenant_id, actor=current_user.email)
    await db.commit()

    rec_result = await db.execute(
        select(BankReconciliation).where(BankReconciliation.id == rec_id)
    )
    rec = rec_result.scalar_one_or_none()
    return await _rec_out(rec, db)
