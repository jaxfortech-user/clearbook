"""Shared population for final accounting reports and reconciliation."""
from decimal import Decimal
from app.models.voucher import Voucher

POSTED_STATUSES = ("synced_to_tally", "posted_to_tally")

def verified_posting_filters():
    return (Voucher.status.in_(POSTED_STATUSES), Voucher.tally_verified_at.is_not(None))

def bank_leg(voucher, account):
    """Signed bank movement: debit increases an asset account, credit decreases it."""
    return sum((Decimal(str(e.get("amount") or 0)) * (1 if e.get("is_debit") else -1)
        for e in (voucher.approved_entries or voucher.ledger_entries or [])
        if str(e.get("ledger_name") or "").strip().casefold() == account.strip().casefold()), Decimal(0))


async def verified_ledger_balances(db, client, as_of):
    from collections import defaultdict
    from datetime import date
    from sqlalchemy import select
    from app.models.tally_setup_job import TallySetupJob
    balances=defaultdict(Decimal)
    jobs=(await db.execute(select(TallySetupJob).where(TallySetupJob.client_id==client.id,
        TallySetupJob.tenant_id==client.tenant_id,TallySetupJob.company_guid==(client.tally_setup or {}).get("company_guid"),
        TallySetupJob.state=="verified"))).scalars().all()
    for job in jobs:
        if job.payload.get("kind")!="company_opening" or date.fromisoformat(job.payload["cutover_date"])>as_of:continue
        for row in job.payload["lines"]:
            if row["group"]!="Stock-in-Hand":
                balances[row["ledger"]]+=Decimal(row["amount"])*(1 if row["type"]=="debit" else -1)
    vouchers=(await db.execute(select(Voucher).where(Voucher.client_id==client.id,
        Voucher.tenant_id==client.tenant_id,Voucher.voucher_date<=as_of,*verified_posting_filters()))).scalars().all()
    for voucher in vouchers:
        for entry in voucher.approved_entries or voucher.ledger_entries or []:
            balances[str(entry.get("ledger_name") or "").strip()]+=Decimal(str(entry.get("amount") or 0))*(1 if entry.get("is_debit") else -1)
    return dict(balances)
