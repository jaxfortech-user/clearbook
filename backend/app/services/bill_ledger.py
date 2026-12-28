"""Outstanding bills from verified openings and verified financial events."""
from datetime import date
from decimal import Decimal
from sqlalchemy import select
from app.models.voucher import Voucher
from app.models.tally_setup_job import TallySetupJob
from app.services.accounting import verified_posting_filters


async def validate_settlement(db, client, voucher):
    """Against-reference receipts/payments require this company's verified bill."""
    from fastapi import HTTPException
    from collections import defaultdict
    kind = (voucher.voucher_type or '').casefold()
    if kind not in {'receipt', 'payment'}:
        return
    entries = voucher.approved_entries or voucher.ledger_entries or []
    if isinstance(entries, str):
        import json
        entries = json.loads(entries)
    allocations = defaultdict(Decimal)
    party = (voucher.party_name or '').strip().casefold()
    for row in entries:
        reference = str(row.get('bill_ref') or '').strip().upper()
        if not reference:
            continue  # A separately reviewed on-account advance has no invoice reference.
        if str(row.get('ledger_name') or '').strip().casefold() != party or row.get('is_debit') != (kind == 'payment'):
            raise HTTPException(422, 'Review the settlement party and debit/credit allocation.')
        from decimal import InvalidOperation
        try:
            value = Decimal(str(row.get('amount') or 0))
        except InvalidOperation:
            raise HTTPException(422, 'Invalid settlement amount.')
        if not value.is_finite() or value <= 0 or reference in allocations:
            raise HTTPException(422, 'Use one positive allocation per bill reference.')
        allocations[reference] = value
    if not allocations:
        return
    bills = {}
    for r in await bill_rows(db,client,voucher.voucher_date):
        key = (r['party'].strip().casefold(), r['reference'].strip().upper())
        if key in bills and key[0] == party and key[1] in allocations:
            raise HTTPException(422, 'Multiple verified bills share this party and reference.')
        bills[key] = r
    pending = (await db.execute(select(Voucher).where(Voucher.client_id==client.id,
        Voucher.tenant_id==client.tenant_id, Voucher.id!=getattr(voucher,'id',''),
        Voucher.voucher_type==voucher.voucher_type, Voucher.tally_verified_at.is_(None),
        Voucher.status.in_(['approved','queued_for_tally','posting_to_tally','verification_failed','posted_to_tally','synced_to_tally'])))).scalars().all()
    reserved=defaultdict(Decimal)
    for other in pending:
        if (other.party_name or '').strip().casefold()!=party: continue
        rows=other.approved_entries or other.ledger_entries or []
        if isinstance(rows,str):
            import json
            rows=json.loads(rows)
        for row in rows:
            if str(row.get('ledger_name') or '').strip().casefold()==party:
                reserved[str(row.get('bill_ref') or '').strip().upper()] += Decimal(str(row.get('amount') or 0))
    for ref, value in allocations.items():
        target = bills.get((party, ref))
        if target and target['side'] != ('ar' if kind == 'receipt' else 'ap'):
            # A refund returns a verified credit balance on the original invoice.
            if value + reserved[ref] > -target['outstanding'] + Decimal('.005'):
                raise HTTPException(422, 'The refund exceeds the verified credit balance on this invoice. Review its allocation.')
            continue
        if not target:
            raise HTTPException(422, 'A settlement needs a verified original invoice or opening bill for the same company and party.')
        if value <= 0 or value + reserved[ref] > target['outstanding'] + Decimal('.005'):
            raise HTTPException(422, 'The settlement exceeds the verified outstanding invoice amount. Review its allocation.')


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
        context=getattr(v,'accounting_context',None) or {}
        if context.get('retention_original_id'):
            kind='sales' if context['retention_side']=='ar' else 'purchase'
        if kind not in ("sales","sales_invoice","sales invoice","purchase","purchase_invoice","purchase invoice"):
            continue
        ref = (v.bill_ref or v.voucher_number or v.id).strip()
        key=((v.party_name or "").strip().casefold(),ref.upper())
        if key in result:
            raise ValueError(f"Duplicate posted bill identity for {v.party_name}: {ref}")
        result[key]={"party":v.party_name,"reference":ref,"invoice_date":v.voucher_date,
            "amount":Decimal(str(v.amount)),"outstanding":Decimal(str(v.amount)),
            "side":"ar" if kind.startswith("sales") else "ap","voucher_id":v.id,"source":"posted_invoice"}
        context=getattr(v,'accounting_context',None) or {}
        if (context.get('terms') or {}).get('retention_amount') not in (None,'0','0.00',0):
            value=sum(Decimal(str(e['amount'])) for e in v.approved_entries or v.ledger_entries or []
                if str(e.get('ledger_name') or '').casefold()==(v.party_name or '').casefold())
            result[key]['amount']=result[key]['outstanding']=value
        if context.get('source_currency') and context.get('aed_per_unit'):
            result[key].update(source_currency=context['source_currency'],foreign_amount=Decimal(context['source_total']),
                foreign_outstanding=Decimal(context['source_total']),aed_per_unit=Decimal(context['aed_per_unit']))
    for v in vouchers:
        kind=(v.voucher_type or "").strip().lower()
        application=(getattr(v,'accounting_context',None) or {}).get('advance_original_id')
        if kind not in ("receipt","payment","credit note","credit_note","debit note","debit_note") and not application:
            continue
        for entry in v.approved_entries or v.ledger_entries or []:
            party=str(entry.get("ledger_name") or "").strip().casefold()
            if party != (v.party_name or "").strip().casefold(): continue
            ref=str(entry.get("bill_ref") or v.reference_invoice or "").strip().upper()
            target=result.get((party,ref))
            if not target: continue
            movement=Decimal(str(entry.get("amount") or 0))*(1 if entry.get("is_debit") else -1)
            target["outstanding"] += movement*(1 if target["side"]=="ar" else -1)
        for allocation in (getattr(v,'accounting_context',None) or {}).get('foreign_allocations',[]):
            target=result.get((allocation['party'].casefold(),allocation['reference'].upper()))
            if target and 'foreign_outstanding' in target:
                target['foreign_outstanding']-=Decimal(allocation['amount'])
    return list(result.values())
