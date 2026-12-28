"""Prepare unposted bank rows from existing evidence. No extraction or Tally writes."""
from datetime import date
from decimal import Decimal, InvalidOperation
import hashlib

from fastapi import HTTPException
from sqlalchemy import select, text, func, or_

from app.models.bank_reconciliation import BankReconciliation, BankTransaction
from app.models.document import Document
from app.services.batch_review import _doc_data
from app.services.decision_engine import digest, source_version


def money(value):
    amount = Decimal(str(value))
    if not amount.is_finite() or abs(amount) >= 10**13 or amount != amount.quantize(Decimal("0.01")):
        raise ValueError
    return amount


def prepare_statement(doc):
    data = _doc_data(doc)
    if data.get("statement_review") or data.get("account_review") or not data.get("transactions"):
        raise ValueError
    account = str(data.get("bank_account") or "").strip()
    if not account and data.get("bank_name") and data.get("account_number"):
        account = f"{data['bank_name']} - {data['account_number']}"
    if not account or len(account)>255 or account.casefold() in {"bank","cash","bank account"}:
        raise ValueError
    start, end = (date.fromisoformat(data[k]) for k in ("period_start","period_end"))
    opening = balance = money(data["opening_balance"])
    rows, seen = [], set()
    for r in data["transactions"]:
        day = date.fromisoformat(r["date"])
        debit, credit = (money(r.get(k) or 0) for k in ("debit","credit"))
        if not start <= day <= end or min(debit,credit)!=0 or max(debit,credit)<=0:
            raise ValueError
        balance += credit-debit
        ref = str(r.get("reference") or "").strip()
        desc = str(r.get("description") or ref).strip()
        key = (day,ref.casefold() or desc.casefold(),debit,credit)
        if (key in seen or not desc or len(desc)>500 or len(ref)>255
                or r.get("balance") not in (None,"") and money(r["balance"])!=balance):
            raise ValueError
        seen.add(key)
        rows.append(dict(transaction_date=day, reference=ref or None, description=desc,
                         debit=debit,credit=credit,amount=credit-debit,balance=money(balance)))
    if not rows or balance != money(data["closing_balance"]):
        raise ValueError
    return dict(period_start=start,period_end=end,bank_account=account,opening_balance=opening,
                closing_balance=balance,statement_balance=balance), rows


def proposal(client, doc):
    try:
        header, rows = prepare_statement(doc)
    except (InvalidOperation, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return None
    token = digest([client.tenant_id,client.id,getattr(client,"connector_id",None),client.tally_company,
                    (client.tally_setup or {}).get("company_guid"),doc.id,source_version(doc),header,rows])
    return dict(token=token,account=header["bank_account"],count=len(rows),
                opening=str(header["opening_balance"]),closing=str(header["closing_balance"]),
                start=str(header["period_start"]),end=str(header["period_end"]))


def printed_proof(client, doc):
    """Automatic drafts require a complete independent reconstruction of printed rows."""
    from types import SimpleNamespace
    from app.services.source_recovery import statement_from_text
    from app.services.linked_tally import inventory_key
    data = _doc_data(doc)
    if (not isinstance(data.get("extraction_coverage") or {},dict) or data.get("source_text_method")!="pdf_text" or data.get("corrected_fields")
            or data.get("source_evidence_review") or data.get("resolution_hold")
            or getattr(doc,"corrections",None) or getattr(doc,"accounting_review",None)
            or data.get("extraction_coverage") and not data["extraction_coverage"].get("complete")):
        return False
    try:
        printed = statement_from_text(data.get("source_text") or "")
        if (not printed or not printed.get("account_holder") or not printed.get("bank_account")
                or any(data.get(k) and inventory_key(data[k])!=inventory_key(printed.get(k))
                       for k in ("bank_name","account_number")) or
                inventory_key(printed["account_holder"]) not in
                {inventory_key(client.tally_company),inventory_key(getattr(client,"name",None))}
                or data.get("account_holder") and inventory_key(data["account_holder"])!=inventory_key(printed["account_holder"])
                or printed["currency"]!=data.get("currency") or printed["currency"]!="AED"):
            return False
        original, rows = prepare_statement(SimpleNamespace(extracted_data=printed))
        saved, movements = prepare_statement(doc)
        return original==saved and rows==movements
    except (ArithmeticError,ValueError,TypeError,KeyError,AttributeError):
        return False


def statement_status(client, doc, draft, coverage, catalog, banks):
    from app.services.linked_tally import inventory_key
    if not draft:
        return "Verify the statement source, period, account and balances."
    if not coverage["complete"]:
        return "Refresh the company master lists."
    start, end = date.fromisoformat(draft["start"]), date.fromisoformat(draft["end"])
    if getattr(client,"period_locked_until",None) and start<=client.period_locked_until:
        return "The statement overlaps a locked period."
    key = inventory_key(draft["account"])
    names = [n for n in catalog.get("ledger_names",[]) if inventory_key(n)==key]
    if len(names)!=1 or names[0].casefold()!=draft["account"].casefold():
        return "Verify or create the exact bank ledger in company setup."
    for bank in banks:
        if (inventory_key(bank.bank_account)==key and getattr(bank,"period_start",None)
                and getattr(bank,"period_end",None) and bank.period_start<=end and bank.period_end>=start):
            return "Review the overlapping period in Bank Reconciliation."
    return None


async def save_statement(db, client, user, document_id, token, *, automatic=False):
    from app.api.v1.company_setup import live_bank_accounts
    from app.services.audit_service import log
    from app.services.master_catalog import health
    if user.tenant_id!=client.tenant_id or not user.is_active or user.role not in ("ca_admin","ca_staff"):
        raise HTTPException(403,"Company accounting access required.")
    scope = dict(t=client.tenant_id,c=client.id,d=document_id)
    doc = await db.scalar(select(Document).filter_by(tenant_id=client.tenant_id, client_id=client.id,
                          id=document_id).with_for_update())
    if not doc or doc.corrections or doc.status in ("archived","uploaded","processing","failed") or not doc.content_hash:
        raise HTTPException(409,"Verify the active statement original.")
    preview = await db.scalar(text("""
        SELECT result->'setup_plan'->'statements'->CAST(:d AS text)
        FROM company_validation WHERE tenant_id=:t AND client_id=:c AND failures=0
        AND NOT EXISTS (SELECT 1 FROM validation_changes WHERE tenant_id=:t AND client_id=:c)
    """),scope) or {}
    if (not token or token!=preview.get("token") or token!=(proposal(client,doc) or {}).get("token")
            or not health(client)["complete"]):
        raise HTTPException(409,"Evidence changed. Check the updated statement preview.")
    if preview.get("blocker"):
        raise HTTPException(409,preview["blocker"])
    if automatic:
        archived = await db.scalar(select(BankReconciliation.id).filter_by(
            tenant_id=client.tenant_id,client_id=client.id,source_document_id=doc.id).limit(1))
        if preview.get("automatic") is not True or archived or not printed_proof(client,doc):
            raise HTTPException(409,"Recheck the printed statement and previous drafts.")
    header, rows = prepare_statement(doc)
    if client.period_locked_until and header["period_start"]<=client.period_locked_until:
        raise HTTPException(409,"The statement overlaps a locked period.")
    accounts = [n for n in await live_bank_accounts(client) if n.casefold()==header["bank_account"].casefold()]
    if len(accounts)!=1:
        raise HTTPException(409,"Verify the exact bank ledger in Tally setup.")
    account = header["bank_account"] = accounts[0]
    await db.execute(text("SET LOCAL lock_timeout='4s'"))
    # Same lock order and key namespace as manual statement uploads.
    for value in (doc.content_hash,account.strip().lower()):
        key = int.from_bytes(hashlib.sha256(f"{client.tenant_id}:{client.id}:{value}".encode()).digest()[:8],"big",signed=True)
        if not await db.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"),{"key":key}):
            raise HTTPException(409,"An upload is in progress. Check Bank Reconciliation before retrying.")
    Rec = BankReconciliation
    prior = await db.scalar(select(Rec.id).where(Rec.tenant_id==client.tenant_id,
        Rec.client_id==client.id,Rec.status!="archived",or_(Rec.source_document_id==doc.id,
        (func.lower(func.trim(Rec.bank_account))==account.strip().lower()) &
        (Rec.period_start<=header["period_end"]) & (Rec.period_end>=header["period_start"]))).limit(1))
    if prior:
        raise HTTPException(409,"This statement or bank period already exists. Review it in Bank Reconciliation.")
    if await db.scalar(text("""SELECT 1 FROM validation_changes
            WHERE tenant_id=:t AND client_id=:c LIMIT 1"""),scope):
        raise HTTPException(409,"Evidence changed while checking the bank account. Review the refreshed statement.")
    rec = Rec(tenant_id=client.tenant_id,client_id=client.id,filename=doc.file_name,
              source_document_id=doc.id,status="draft",**header)
    db.add(rec)
    await db.flush()
    db.add_all([BankTransaction(tenant_id=client.tenant_id,reconciliation_id=rec.id,bank_account=account,
                                is_matched=False,**row) for row in rows])
    await log(db,"bank_reconciliation",rec.id,"statement_draft_created",actor=user.id,
              tenant_id=client.tenant_id,client_id=client.id,details={"automatic":automatic,"document":doc.id,"rows":len(rows)})
    await db.commit()
    return {"id":rec.id,"transactions":len(rows)}
