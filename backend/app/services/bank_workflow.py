"""Read-only Tally checks and evidence-backed bank draft preparation."""
import re
from collections import Counter, defaultdict
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import select

from app.models.document import Document
from app.models.voucher import Voucher
from app.services.accounting import bank_leg
from app.services.audit_service import log
from app.services.report_views import controls
from app.services.tally_report_data import tally_report_vouchers

SIDES = {"our_payment_voucher", "our_receipt_voucher", "contra_voucher",
         "bank_charges_voucher", "bank_interest_received_voucher"}


def movement(line):
    return Decimal(str(line.credit or 0)) - Decimal(str(line.debit or 0))


def references(line):
    text = f"{line.reference or ''} {line.description or ''}".casefold()
    return set(re.findall(r"[\w]+(?:[-/.][\w]+)*", text))


def bank_rows(sources, account):
    rows = []
    for source in sources:
        legs = [entry["signed"] for entry in source["entries"]
                if entry["ledger_name"] == account]
        if legs:
            rows.append((source, sum(legs, Decimal(0))))
    return rows


def live_identity(voucher, row, amount, account):
    identity = (voucher.tally_verification or {}).get("tally_master_id") or voucher.tally_voucher_id
    return (voucher.voucher_date == row["date"]
            and bool(identity)
            and str(identity) in {row["guid"], row["master_id"]}
            and voucher.voucher_type.casefold() == row["type"].casefold()
            and bank_leg(voucher, account) == amount)


async def read_book(client, rec):
    from app.core.tally_routing import dashboard_tally_read
    async with dashboard_tally_read(client):
        report = await controls(client, rec.period_start, rec.period_end,
                                "bank-statements", bank_account=rec.bank_account)
    ledger = next((r for r in report["rows"] if r["Ledger"] == rec.bank_account), None)
    if not ledger or ledger["Difference"] != 0:
        raise ValueError("Check the selected bank and its opening and closing balances in Tally.")
    return ledger, bank_rows(report["sources"], rec.bank_account)


def coverage(vouchers, rows, rec, company):
    """Require a one-to-one link to every current-period bank movement."""
    current = [v for v in vouchers if rec.period_start <= v.voucher_date <= rec.period_end
               and v.declared_side != "opening_balances" and bank_leg(v, rec.bank_account)]
    linked, exceptions = set(), []
    for row, amount in rows:
        candidates = [v for v in current if v.tally_company == company
                      and live_identity(v, row, amount, rec.bank_account)]
        if len(candidates) == 1 and candidates[0].id not in linked:
            linked.add(candidates[0].id)
        else:
            exceptions.append(f"Verify Tally {row['type']} {row['number']} on {row['date']} ({amount:,.2f}). No unique verified link.")
    for v in current:
        if v.id not in linked:
            exceptions.append(f"Recheck {v.voucher_type} {v.voucher_number or v.id} on {v.voucher_date} against Tally.")
    return linked, exceptions


async def check_prior_clearances(client, rec, vouchers):
    """Recheck historical payments used by this sign-off in serial month windows."""
    months = defaultdict(list)
    for v in vouchers:
        if v.voucher_date < rec.period_start:
            months[v.voucher_date.replace(day=1)].append(v)
    for group in months.values():
        dates = [v.voucher_date for v in group]
        sources = await tally_report_vouchers(client, min(dates), max(dates))
        rows = bank_rows(sources, rec.bank_account)
        used = set()
        for voucher in group:
            hits = [i for i, (row, amount) in enumerate(rows)
                    if live_identity(voucher, row, amount, rec.bank_account)]
            if len(hits) != 1 or hits[0] in used or voucher.tally_company != client.tally_company:
                raise ValueError("Prior voucher could not be uniquely verified")
            used.add(hits[0])


NO_SOURCE = "No supporting document with an exact reference. Check prior clearances or upload evidence."


def document_reference(doc):
    data = {**(doc.extracted_data or {}), **(doc.corrections or {})}
    return str((doc.corrections or {}).get("invoice_number") or data.get("document_number") or data.get("invoice_number")
               or data.get("payment_reference") or "").strip().casefold()


async def prepare_lines(db, rec, pending, rows, user):
    """Reuse document validation, locks, duplicate checks and voucher approvals."""
    from app.api.v1.documents import prepare_document_voucher
    if not any(not line.is_matched and not line.suggested_voucher_id for line in pending):
        return {}
    docs = (await db.execute(select(Document).where(
        Document.client_id == rec.client_id, Document.tenant_id == rec.tenant_id,
        Document.declared_side.in_(SIDES), Document.status.in_(
            ["extracted", "reviewed", "voucher_created"]),
        Document.extracted_data.is_not(None)).order_by(Document.id))).scalars().all()
    active = (await db.execute(select(Voucher).where(
        Voucher.tenant_id == rec.tenant_id, Voucher.client_id == rec.client_id,
        Voucher.status.notin_(["cancelled_in_tally", "voided", "cancelled"])))).scalars().all()
    index = {}
    for doc in docs:
        ref = document_reference(doc)
        if len(ref) >= 4:
            index.setdefault(ref, []).append(doc.id)
    sides = {doc.id: doc.declared_side for doc in docs}
    keys = {line.id: references(line) for line in pending}
    counts = Counter(key for tokens in keys.values() for key in tokens if key in index)
    reasons = {}
    for line in pending:
        if line.is_matched:
            continue
        refs = keys[line.id] & index.keys()
        amount = movement(line)
        if line.suggested_voucher_id:
            reasons[line.id] = "Review the linked voucher and its posting status."
            continue
        if any(value == amount or (refs and refs.intersection(re.findall(
                r"[\w]+(?:[-/.][\w]+)*", f"{row.get('reference')} {row.get('narration')}".casefold())))
               for row, value in rows):
            reasons[line.id] = "Possible existing Tally movement. Verify its reference before creating a voucher."
            continue
        same = [v for v in active if v.voucher_date == line.transaction_date
                and bank_leg(v, rec.bank_account) == amount]
        if not refs and same:
            if (len(same) == 1 and same[0].declared_side == "supplier_bill_settlement"
                    and same[0].status in ("draft", "pending_approval", "approved")
                    and (same[0].bill_ref or "").casefold() in keys[line.id]):
                line.suggested_voucher_id = same[0].id
                line.suggested_voucher_ref = same[0].bill_ref
            reasons[line.id] = "Check existing vouchers with the same bank, date and amount."
            continue
        if not refs:
            reasons[line.id] = NO_SOURCE
            continue
        ref = next(iter(refs))
        if len(refs) != 1 or len(index[ref]) != 1 or counts[ref] != 1:
            reasons[line.id] = "Multiple documents or statement lines share a reference. Check allocations."
            continue
        doc_id = index[ref][0]
        # A same-day transfer and supplier settlement may share an amount.
        # Only distinguish them when both sources have explicit, different roles.
        existing = [v for v in active if v.document_id == doc_id or
                    (v in same and (v.document_id not in sides or sides[v.document_id] == sides[doc_id]))]
        if existing:
            if (len(existing) == 1 and existing[0].document_id == doc_id
                    and existing[0].status in ("draft", "pending_approval", "approved")
                    and bank_leg(existing[0], rec.bank_account) == amount
                    and existing[0].voucher_date == line.transaction_date):
                line.suggested_voucher_id = existing[0].id
                line.suggested_voucher_ref = ref.upper()
            reasons[line.id] = "Review the existing voucher before posting."
            continue
        try:
            async with db.begin_nested():
                source = (await db.execute(select(Document).where(
                    Document.id == doc_id, Document.client_id == rec.client_id,
                    Document.tenant_id == rec.tenant_id).with_for_update()
                    .execution_options(populate_existing=True))).scalar_one_or_none()
                if (not source or document_reference(source) != ref or source.declared_side not in SIDES
                        or source.status not in ("extracted", "reviewed")):
                    raise ValueError("Source changed")
                result = await prepare_document_voucher(doc_id, db, user)
                draft = await db.get(Voucher, result["id"])
                if (draft.tenant_id != rec.tenant_id or draft.client_id != rec.client_id
                        or draft.status != "draft" or draft.currency != "AED"
                        or draft.declared_side not in SIDES or draft.voucher_date != line.transaction_date
                        or not amount or bank_leg(draft, rec.bank_account) != amount):
                    raise ValueError("Source differs")
                line.suggested_voucher_id = draft.id
                line.suggested_voucher_ref = ref.upper()
                await log(db, "bank_transaction", line.id, "bank_draft_prepared",
                          client_id=rec.client_id, tenant_id=rec.tenant_id, actor=user.email,
                          details={"document_id": doc_id, "voucher_id": draft.id, "statement": rec.id})
            active.append(draft)
            reasons[line.id] = "Draft ready for accountant review."
        except (HTTPException, ValueError) as exc:
            reasons[line.id] = (exc.detail if isinstance(exc, HTTPException) and isinstance(exc.detail, str)
                                else "Confirm source date, account, amount and direction.")
    return reasons
