"""Book-to-statement bridge. Unknown live balances never become zero."""
from datetime import date
from decimal import Decimal
from sqlalchemy import select
from app.models.bank_reconciliation import BankTransaction, BankReconciliation
from app.models.client import Client
from app.models.document import Document
from app.models.voucher import Voucher
from app.services.accounting import verified_posting_filters, bank_leg
from app.services.linked_tally import TallyGateway, txt, num


def bridge_amounts(book, statement, outstanding):
    # Positive bank legs are deposits in transit; negative legs unpresented payments.
    adjusted = book - sum(outstanding, Decimal(0))
    return {"book_balance": float(book), "statement_balance": float(statement),
            "adjusted_book_balance": float(adjusted), "variance": float(statement-adjusted),
            "balanced": statement == adjusted}


def validate_clearance(voucher, transaction, account, reason=None):
    expected=Decimal(str(transaction.credit or 0))-Decimal(str(transaction.debit or 0))
    if not expected or abs(bank_leg(voucher,account)-expected)>Decimal("0.005"):
        raise ValueError("The selected bank ledger's movement must equal the statement amount and direction")
    if not voucher.voucher_date or not transaction.transaction_date:
        raise ValueError("Both book and statement dates are required")
    if abs((voucher.voucher_date-transaction.transaction_date).days)>7 and len((reason or "").strip())<10:
        raise ValueError("Confirm the reason for delayed bank clearance (at least 10 characters)")


async def reconciliation_bridge(db, rec, review=None, *, book_balance=None):
    client = (await db.execute(select(Client).where(Client.id == rec.client_id,
        Client.tenant_id == rec.tenant_id))).scalar_one()
    if book_balance is not None:
        book = book_balance
    else:
        try:
            from app.core.tally_routing import dashboard_tally_read
            async with dashboard_tally_read(client):
                gateway = TallyGateway(client, client.tally_company, rec.period_start, rec.period_end)
                company = await gateway.object("Company", client.tally_company, ["Name", "GUID"])
                if not txt(company, "GUID") or txt(company, "GUID") != (client.tally_setup or {}).get("company_guid"):
                    raise ValueError("Verify this company's identity in company setup first")
                ledger = await gateway.object("Ledger", rec.bank_account, ["Name", "ClosingBalance"])
            raw = ledger.findtext("CLOSINGBALANCE")
            if raw is None:
                raise ValueError("Tally did not supply the bank book balance")
            book = -num(raw)
        except Exception as exc:
            return {"available": False, "balanced": False, "error": str(exc), "outstanding": []}
    vouchers = (await db.execute(select(Voucher).where(Voucher.client_id == rec.client_id,
        Voucher.tenant_id == rec.tenant_id, Voucher.voucher_date <= rec.period_end,
        *verified_posting_filters()))).scalars().all()
    matched = set((await db.execute(select(BankTransaction.suggested_voucher_id).join(
        BankReconciliation, BankReconciliation.id == BankTransaction.reconciliation_id).where(
        BankReconciliation.client_id == rec.client_id, BankReconciliation.tenant_id == rec.tenant_id,
        BankReconciliation.status != "archived", BankReconciliation.bank_account == rec.bank_account, BankTransaction.is_matched.is_(True),
        BankTransaction.transaction_date <= rec.period_end))).scalars().all())
    approvals = {r["voucher_id"]: r for r in (review if review is not None else rec.reconciling_items or [])}
    outstanding, amounts = [], []
    for voucher in vouchers:
        if voucher.id in matched or voucher.declared_side == "opening_balances":
            continue
        movement = bank_leg(voucher, rec.bank_account)
        if not movement:
            continue
        approval = approvals.get(voucher.id, {})
        evidence = None
        if approval.get("source_document_id"):
            evidence = (await db.execute(select(Document.id).where(
                Document.id == approval["source_document_id"], Document.client_id == rec.client_id,
                Document.tenant_id == rec.tenant_id, Document.status != "archived"))).scalar_one_or_none()
        reviewed = bool(evidence and str(approval.get("reason") or "").strip()
            and approval.get("evidence_relevance_confirmed") is True)
        amounts.append(movement)
        outstanding.append({"voucher_id": voucher.id, "reference": voucher.voucher_number or voucher.bill_ref,
            "date": str(voucher.voucher_date), "movement": float(movement),
            "kind": "deposit_in_transit" if movement > 0 else "unpresented_payment",
            "reviewed": reviewed, "source_document_id": approval.get("source_document_id"),
            "reason": approval.get("reason", ""),
            "evidence_relevance_confirmed": approval.get("evidence_relevance_confirmed") is True})
    actual_ids = {r["voucher_id"] for r in outstanding}
    obsolete = set(approvals) - actual_ids
    result = bridge_amounts(book, Decimal(str(rec.statement_balance or 0)), amounts)
    return {**result, "available": True, "outstanding": outstanding,
        "all_reviewed": not obsolete and all(r["reviewed"] for r in outstanding),
        "obsolete_reviews": sorted(obsolete)}
