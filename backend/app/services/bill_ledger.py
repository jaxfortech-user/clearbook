"""Outstanding bills from verified openings and verified financial events."""
from datetime import date
from decimal import Decimal
from sqlalchemy import select
from app.models.voucher import Voucher
from app.models.tally_setup_job import TallySetupJob
from app.services.accounting import verified_posting_filters


async def bill_rows(db, client, as_of):
    result = {}
    guid = (client.tally_setup or {}).get("company_guid")
    jobs = (await db.execute(select(TallySetupJob).where(TallySetupJob.client_id == client.id,
        TallySetupJob.tenant_id == client.tenant_id, TallySetupJob.company_guid == guid,
        TallySetupJob.state == "verified"))).scalars().all()
    for job in jobs:
        if job.payload.get("kind") != "company_opening" or date.fromisoformat(job.payload["cutover_date"]) > as_of:
            continue
        party_groups={r["ledger"]:r["group"] for r in job.payload["lines"]}
        for bill in job.payload["bills"]:
            side="ar" if party_groups[bill["ledger"]]=="Sundry Debtors" else "ap"
            amount=Decimal(bill["amount"])*(1 if (bill["type"]=="debit")== (side=="ar") else -1)
            key = (bill["ledger"].casefold(),bill["reference"].upper())
            result[key] = {"party":bill["ledger"],"reference":bill["reference"],"invoice_date":date.fromisoformat(bill["date"]),
                "amount":amount,"outstanding":amount,
                "side":side, "voucher_id":job.id,
                "source":"opening_bill"}
    vouchers = (await db.execute(select(Voucher).where(Voucher.client_id == client.id,
        Voucher.tenant_id == client.tenant_id,Voucher.voucher_date <= as_of,*verified_posting_filters())
        .order_by(Voucher.voucher_date,Voucher.created_at))).scalars().all()
    for v in vouchers:
        kind = (v.voucher_type or "").strip().lower()
        if kind not in ("sales","sales_invoice","sales invoice","purchase","purchase_invoice","purchase invoice"):
            continue
        ref = (v.bill_ref or v.voucher_number or v.id).strip()
        key=((v.party_name or "").strip().casefold(),ref.upper())
        if key in result:
            raise ValueError(f"Duplicate posted bill identity for {v.party_name}: {ref}")
        result[key]={"party":v.party_name,"reference":ref,"invoice_date":v.voucher_date,
            "amount":Decimal(str(v.amount)),"outstanding":Decimal(str(v.amount)),
            "side":"ar" if kind.startswith("sales") else "ap","voucher_id":v.id,"source":"posted_invoice"}
    for v in vouchers:
        kind=(v.voucher_type or "").strip().lower()
        if kind not in ("receipt","payment","credit note","credit_note","debit note","debit_note"):
            continue
        for entry in v.approved_entries or v.ledger_entries or []:
            party=str(entry.get("ledger_name") or "").strip().casefold()
            if party != (v.party_name or "").strip().casefold(): continue
            ref=str(entry.get("bill_ref") or v.reference_invoice or "").strip().upper()
            target=result.get((party,ref))
            if not target: continue
            movement=Decimal(str(entry.get("amount") or 0))*(1 if entry.get("is_debit") else -1)
            target["outstanding"] += movement*(1 if target["side"]=="ar" else -1)
    return list(result.values())
