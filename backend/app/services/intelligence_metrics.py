"""UTC extraction cohort metrics. Never expose source text or correction contents."""
from datetime import datetime
from decimal import Decimal
from sqlalchemy import select
from app.core.config import settings
from app.models.audit_log import AuditLog
from app.models.tenant import Tenant
from app.models.subscription import Subscription


def price(usage, rates=settings):
    inp, out = usage["input_tokens"], usage["output_tokens"]
    ai = None
    if inp + out and rates.DI_INPUT_USD_PER_MILLION is not None and rates.DI_OUTPUT_USD_PER_MILLION is not None:
        ai = float((Decimal(str(rates.DI_INPUT_USD_PER_MILLION))*inp +
                    Decimal(str(rates.DI_OUTPUT_USD_PER_MILLION))*out)/1000000)
    rate = rates.DI_DETECT_USD_PER_PAGE if usage["ocr_type"] == "detect" else rates.DI_ANALYSIS_USD_PER_PAGE
    pages = usage["ocr_pages"]
    return dict(ai_usd=ai, ocr_usd=0 if not pages else None if rate is None else pages*rate)


def counters():
    return dict(compared=0, token_delta=0, attempts=0, retries=0, failures=0, flagged=0, text_routes=0,
                input_tokens=0, output_tokens=0, ocr_pages=0, field_count=0, unmatched=0,
                ai_usd=0., ocr_usd=0., unpriced=0, corrections=0)


def add(row, u, retry):
    row["attempts"] += 1
    if "token_delta" in u:
        row["compared"] += 1
        row["token_delta"] += u["token_delta"]
    row["retries"] += int(retry)
    row["failures"] += int(bool(u.get("failed")))
    row["flagged"] += int(bool(u.get("flagged")))
    row["text_routes"] += int(u.get("route")=="verified_layout_text")
    for k in ("input_tokens","output_tokens","ocr_pages","field_count","unmatched","ai_usd","ocr_usd"):
        row[k] += u.get(k) or 0
    row["unpriced"] += int(u.get("ai_usd") is None or u.get("ocr_usd") is None)


async def report(db, start, offset):
    end = datetime(start.year + start.month//12, start.month%12+1, 1)
    firms, docs, total = {}, {}, counters()
    reviewed = set()
    names = {tid:(name,plan,fee) for tid,name,plan,fee in (await db.execute(
        select(Tenant.id,Tenant.name,Subscription.plan,Subscription.annual_cents)
        .outerjoin(Subscription, Subscription.tenant_id==Tenant.id))).all()}
    events = await db.stream(select(AuditLog.tenant_id,AuditLog.entity_id,AuditLog.action, AuditLog.details)
        .where(AuditLog.entity_type=="document", AuditLog.created_at>=start, AuditLog.created_at<end,
               AuditLog.action.in_(["extraction_complete","extraction_failed","field_corrected","source_extraction_corrected","source_fields_reviewed"]))
        .order_by(AuditLog.created_at,AuditLog.id).execution_options(yield_per=250))
    async for tid, did, action, details in events:
        key = (tid, did)
        if action == "source_fields_reviewed":
            if key in docs:
                reviewed.add(key)
            continue
        if action in ("field_corrected","source_extraction_corrected"):
            if key in docs:
                for row in (total, firms[tid], docs[key]):
                    row["corrections"] += 1
            continue
        reviewed.discard(key)
        usage = (details or {}).get("usage")
        if not usage:
            continue
        if tid not in firms:
            name, plan, fee = names.get(tid, ("Archived firm", None, None))
            firms[tid] = dict(**counters(), firm=name, plan=plan, monthly_fee=fee/1200 if fee is not None else None)
        retry = key in docs
        if not retry:
            docs[key] = dict(**counters(), id=did, firm=firms[tid]["firm"])
        for row in (total, firms[tid], docs[key]):
            add(row, usage, retry)
    budget = settings.DI_MONTHLY_BUDGET_USD
    return dict(reviewed=len(reviewed), unchanged=sum(not docs[k]["corrections"] for k in reviewed),
                total=total, budget=budget, firms=list(firms.values()), count=len(docs),
                documents=list(docs.values())[::-1][offset:offset+50])
