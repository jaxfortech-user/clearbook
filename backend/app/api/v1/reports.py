"""Financial reports with fail-closed responses and tenant-scoped access."""
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape
from datetime import date
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from app.core.database import get_db
from app.core.deps import get_current_user, tenant_filter
from app.core.tally_routing import route_tally_xml
from app.models.client import Client
from app.models.document import Document
from app.models.voucher import Voucher
from app.models.user import User
from app.services.accounting import verified_posting_filters

async def _require_report_client(
    client_id: str = Query(...),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> Client:
    query = select(Client).where(Client.id == client_id)
    tid = tenant_filter(user)
    if tid:
        query = query.where(Client.tenant_id == tid)
    client = (await db.execute(query)).scalar_one_or_none()
    if not client:
        raise HTTPException(404, "Client not found")
    return client


router = APIRouter(dependencies=[Depends(_require_report_client)])


# ── Tally XML builders ────────────────────────────────────────────────────────

def _trial_balance_xml(company: str, from_date: str, to_date: str) -> str:
    return f"""<ENVELOPE>
  <HEADER><TALLYREQUEST>Export Data</TALLYREQUEST></HEADER>
  <BODY><EXPORTDATA>
    <REQUESTDESC>
      <REPORTNAME>Trial Balance</REPORTNAME>
      <STATICVARIABLES>
        <SVFROMDATE>{from_date}</SVFROMDATE>
        <SVTODATE>{to_date}</SVTODATE>
        <SVCURRENTCOMPANY>{escape(company)}</SVCURRENTCOMPANY>
        <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
      </STATICVARIABLES>
    </REQUESTDESC>
  </EXPORTDATA></BODY>
</ENVELOPE>"""


def _pl_xml(company: str, from_date: str, to_date: str) -> str:
    return f"""<ENVELOPE>
  <HEADER><TALLYREQUEST>Export Data</TALLYREQUEST></HEADER>
  <BODY><EXPORTDATA>
    <REQUESTDESC>
      <REPORTNAME>Profit and Loss</REPORTNAME>
      <STATICVARIABLES>
        <SVFROMDATE>{from_date}</SVFROMDATE>
        <SVTODATE>{to_date}</SVTODATE>
        <SVCURRENTCOMPANY>{escape(company)}</SVCURRENTCOMPANY>
        <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
      </STATICVARIABLES>
    </REQUESTDESC>
  </EXPORTDATA></BODY>
</ENVELOPE>"""


# ── Tally XML parsers ─────────────────────────────────────────────────────────

def _parse_trial_balance(xml_text: str, period: str) -> dict:
    """Parse Tally Trial Balance XML into structured groups."""
    try:
        root = ET.fromstring(xml_text)
        groups: dict = {}

        for ledger in root.iter("LEDGER"):
            name = ledger.findtext("NAME") or ledger.get("NAME", "Unknown")
            parent = ledger.findtext("PARENT") or "Uncategorised"
            closing_dr = -float(ledger.findtext("CLOSINGBALANCE") or 0)
            closing_cr = 0.0
            if closing_dr < 0:
                closing_cr = abs(closing_dr)
                closing_dr = 0.0

            if parent not in groups:
                groups[parent] = []
            groups[parent].append({
                "ledger": name,
                # This Tally response only supplies closing balances. Never present
                # unavailable opening/transaction movements as genuine zeroes.
                "opening_dr": None, "opening_cr": None,
                "transactions_dr": None, "transactions_cr": None,
                "closing_dr": closing_dr,
                "closing_cr": closing_cr,
            })

        total_dr = sum(e["closing_dr"] for g in groups.values() for e in g)
        total_cr = sum(e["closing_cr"] for g in groups.values() for e in g)

        return {
            "report_type": "trial_balance",
            "period": period,
            "source": "tally",
            "groups": [{"name": k, "entries": v} for k, v in groups.items()],
            "totals": {"debit": round(total_dr, 2), "credit": round(total_cr, 2)},
        }
    except Exception:
        return None


def _parse_pl(xml_text: str, period: str) -> dict:
    """Parse Tally P&L XML into income/expense structure."""
    INCOME_GROUPS = {"Sales Accounts", "Direct Income", "Indirect Income", "Other Income"}
    EXPENSE_GROUPS = {"Direct Expenses", "Indirect Expenses", "Purchase Accounts"}

    try:
        root = ET.fromstring(xml_text)
        income, expenses = [], []

        for ledger in root.iter("LEDGER"):
            name = ledger.findtext("NAME") or ledger.get("NAME", "Unknown")
            parent = ledger.findtext("PARENT") or ""
            amount = abs(float(ledger.findtext("CLOSINGBALANCE") or 0))
            if amount == 0:
                continue

            if any(g in parent for g in INCOME_GROUPS):
                income.append({"name": name, "amount": round(amount, 2)})
            elif any(g in parent for g in EXPENSE_GROUPS):
                expenses.append({"name": name, "amount": round(amount, 2)})

        total_income = sum(i["amount"] for i in income)
        total_expenses = sum(e["amount"] for e in expenses)

        return {
            "report_type": "profit_loss",
            "period": period,
            "source": "tally",
            "income": income,
            "expenses": expenses,
            "total_income": round(total_income, 2),
            "total_expenses": round(total_expenses, 2),
            "net_profit": round(total_income - total_expenses, 2),
            "gross_profit": round(total_income - total_expenses, 2),
        }
    except Exception:
        return None


# ── Endpoint ──────────────────────────────────────────────────────────────────

@router.get("/tally")
async def get_tally_report(
    client_id: str = Query(...),
    report_type: str = Query("trial_balance"),  # trial_balance | profit_loss
    from_date: str = Query(None),
    to_date: str = Query(None),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(Client).where(Client.id == client_id))
    client = result.scalar_one_or_none()
    if not client:
        raise HTTPException(404, "Client not found")

    today = date.today()
    _from = from_date or f"{today.year}-04-01"
    _to = to_date or today.isoformat()
    period_label = f"{_from} – {_to}"

    if not client.tally_company or (not client.connector_id and not client.tally_host):
        raise HTTPException(
            status_code=503,
            detail="Live data unavailable: configure this client's Tally company and connector.",
        )

    if report_type not in {"trial_balance", "profit_loss"}:
        raise HTTPException(status_code=400, detail="Unsupported report type")
    try:
        date.fromisoformat(_from)
        date.fromisoformat(_to)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Report dates must use YYYY-MM-DD format") from exc
    if _from > _to:
        raise HTTPException(status_code=422, detail="Start date must be on or before end date")

    from app.services.financial_reports import snapshot
    from datetime import timedelta
    from decimal import Decimal
    try:
        end = await snapshot(client,date.fromisoformat(_to))
        if report_type == "trial_balance":
            groups = {}
            for row in end["ledgers"]:
                if row["category"] == "stock": continue
                balance = row["balance"]
                groups.setdefault(row["parent"],[]).append({"ledger":row["name"],
                    "closing_dr":float(max(balance,Decimal(0))),"closing_cr":float(max(-balance,Decimal(0))),
                    "opening_dr":None,"opening_cr":None,"transactions_dr":None,"transactions_cr":None})
            if end["opening_stock"]:
                groups.setdefault("Stock-in-Hand",[]).append({"ledger":"Opening inventory", "closing_dr":float(end["opening_stock"]),"closing_cr":0,
                    "opening_dr":None,"opening_cr":None,"transactions_dr":None,"transactions_cr":None})
            debit = sum(r["closing_dr"] for rows in groups.values() for r in rows)
            credit = sum(r["closing_cr"] for rows in groups.values() for r in rows)
            if abs(debit-credit)>.01:
                raise ValueError("The live trial balance does not reconcile")
            parsed = {"groups":[{"name":k,"entries":v} for k,v in groups.items()],"totals":{"debit":round(debit,2),"credit":round(credit,2)}}
        else:
            before = await snapshot(client,date.fromisoformat(_from)-timedelta(days=1))
            previous = {r["name"]:r["balance"] for r in before["ledgers"]}
            income,expenses=[],[]
            purchases=Decimal(0)
            for row in end["ledgers"]:
                movement=row["balance"]-previous.get(row["name"],Decimal(0))
                if row["category"]=="income": income.append({"name":row["name"],"amount":float(-movement)})
                if row["category"]=="expenses": expenses.append({"name":row["name"],"amount":float(movement)})
                if row["category"]=="purchases": purchases+=movement
            opening_stock = end["opening_stock"] if end["books_begin"] == _from.replace("-","") else before["stock"]
            cogs=opening_stock+purchases-end["stock"]
            revenue=sum(r["amount"] for r in income)
            operating=sum(r["amount"] for r in expenses)
            expenses.insert(0,{"name":"Cost of goods sold","amount":float(cogs)})
            parsed={"income":income,"expenses":expenses,"total_income":round(revenue,2),
                "total_expenses":round(operating+float(cogs),2),"gross_profit":round(revenue-float(cogs),2),
                "net_profit":round(revenue-float(cogs)-operating,2),
                "stock_bridge":{"opening":float(opening_stock),"net_purchases":float(purchases),"closing":float(end["stock"])}}
        return {**parsed,"report_type":report_type,"period":period_label,"client_id":client_id,
            "client_name":client.name,"company_guid":end["company_guid"],"source":"tally_live","generated_at":date.today().isoformat()}
    except Exception as exc:
        raise HTTPException(409,f"Live financial report unavailable: {exc}")


# ── VAT Form 201 ──────────────────────────────────────────────────────────────

@router.get("/vat")
async def get_vat_workings(
    client_id: str = Query(...),
    from_date: str = Query(None),
    to_date: str = Query(None),
    expected_output_vat: float | None = Query(None),
    expected_input_vat: float | None = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """VAT workings: sum Output VAT 5% and Input VAT 5% ledger lines from approved/synced vouchers."""
    today = date.today()
    _from = date.fromisoformat(from_date or f"{today.year}-04-01")
    _to = date.fromisoformat(to_date or today.isoformat())
    if _from > _to:
        raise HTTPException(status_code=422, detail="Start date must be on or before end date")

    q = select(Voucher).where(
        Voucher.client_id == client_id,
        Voucher.status.in_(["synced_to_tally", "posted_to_tally"]),
        Voucher.tally_verified_at.is_not(None),
        Voucher.voucher_date >= _from,
        Voucher.voucher_date <= _to,
    )
    result = await db.execute(q)
    vouchers = result.scalars().all()

    # Only invoice/credit-note types generate new VAT. Payment and receipt vouchers settle
    # existing bills — their VAT was already counted on the original invoice.
    # bank_charges_voucher is an exception: it's a direct bank debit that creates genuine input VAT.
    VAT_ELIGIBLE_SIDES = {
        "our_sales_invoice", "supplier_invoice",
        "our_credit_note", "supplier_credit_note",
        "bank_charges_voucher",
    }
    VAT_ELIGIBLE_TYPES = {
        "sales_invoice", "purchase_invoice", "credit_note",
        "Sales Invoice", "Purchase Invoice", "Credit Note",
        "Sales", "Purchase",
    }

    output_vat = 0.0
    input_vat = 0.0
    output_entries: list = []
    input_entries: list = []

    for v in vouchers:
        # Skip payment/receipt vouchers to prevent double-counting VAT already on invoices
        if v.declared_side:
            if v.declared_side not in VAT_ELIGIBLE_SIDES:
                continue
        elif v.voucher_type not in VAT_ELIGIBLE_TYPES:
            continue
        entries = v.approved_entries or v.ledger_entries or []
        for e in entries:
            name_lower = (e.get("ledger_name") or "").lower()
            raw_amount = float(e.get("amount") or 0)
            is_debit = bool(e.get("is_debit", False))
            row = {
                "voucher_id": v.id,
                "voucher_type": v.voucher_type,
                "voucher_date": str(v.voucher_date),
                "narration": v.narration,
                "ledger": e.get("ledger_name"),
                "amount": round(raw_amount, 2),
                "is_debit": is_debit,
            }
            if "output vat" in name_lower:
                amount = -raw_amount if is_debit else raw_amount
                output_vat += amount
                output_entries.append({**row, "amount": round(amount, 2)})
            elif "input vat" in name_lower:
                amount = raw_amount if is_debit else -raw_amount
                input_vat += amount
                input_entries.append({**row, "amount": round(amount, 2)})

    result_data = {
        "client_id": client_id,
        "from_date": str(_from),
        "to_date": str(_to),
        "output_vat": round(output_vat, 2),
        "input_vat": round(input_vat, 2),
        "net_vat_payable": round(output_vat - input_vat, 2),
        "output_entries": output_entries,
        "input_entries": input_entries,
        "voucher_count": len(vouchers),
        "source": "Clearbook vouchers marked posted to Tally; compare to live Tally VAT ledgers before sign-off",
    }
    if expected_output_vat is not None or expected_input_vat is not None:
        expected_out = expected_output_vat if expected_output_vat is not None else output_vat
        expected_in = expected_input_vat if expected_input_vat is not None else input_vat
        result_data["comparison"] = {
            "expected_output_vat": round(expected_out, 2),
            "output_variance": round(output_vat - expected_out, 2),
            "expected_input_vat": round(expected_in, 2),
            "input_variance": round(input_vat - expected_in, 2),
            "expected_net_vat": round(expected_out - expected_in, 2),
            "net_variance": round((output_vat - input_vat) - (expected_out - expected_in), 2),
        }
    return result_data


@router.get("/stock")
async def get_stock_on_hand(client_id: str = Query(...), db: AsyncSession = Depends(get_db)):
    from app.services.financial_reports import snapshot
    client=(await db.execute(select(Client).where(Client.id==client_id))).scalar_one()
    try:
        data=await snapshot(client,date.today())
    except Exception as exc:
        raise HTTPException(409,f"Inventory report unavailable: {exc}")
    return {"client_id":client_id,"items":data["stock_rows"],"total_value":float(data["stock"]),
        "source":"tally_live","company_guid":data["company_guid"],
        "note":"Includes actual Tally opening inventory and all physical movements."}


@router.get("/vat201")
async def get_vat201(
    client_id: str = Query(...),
    from_date: str = Query(None),
    to_date: str = Query(None),
    db: AsyncSession = Depends(get_db),
):
    from app.models.client_period import ClientPeriod, VATReturn, VATReturnStatus
    from app.services.vat_workpaper import evidence
    from app.api.v1.periods import _serialize_vat
    start=date.fromisoformat(from_date or f"{date.today().year}-04-01")
    end=date.fromisoformat(to_date or date.today().isoformat())
    if start>end:raise HTTPException(422,"Start date must be before end date")
    candidates=(await db.execute(select(VATReturn,ClientPeriod).join(ClientPeriod,VATReturn.period_id==ClientPeriod.id)
        .where(ClientPeriod.client_id==client_id))).all()
    workpaper=next(((v,p) for v,p in candidates if (v.evidence or {}).get("from")==str(start)
        and (v.evidence or {}).get("to")==str(end)),None)
    labels={}
    for i,label in {1:"Standard-rated supplies",2:"Tourist refunds",3:"Reverse-charge supplies",4:"Zero-rated supplies",
        5:"Exempt supplies",6:"Goods imported",7:"Import adjustments",9:"Standard-rated expenses",10:"Reverse-charge inputs"}.items():
        labels[f"{i}_amount"]=f"Box {i} — {label}, amount"
        if i not in (4,5):labels[f"{i}_vat"]=f"Box {i} — {label}, VAT"
    for emirate in ("Abu Dhabi","Dubai","Sharjah","Ajman","Umm Al Quwain","Ras Al Khaimah","Fujairah"):
        for field in ("amount","vat"):labels[f"1_{emirate}_{field}"]=f"Box 1 — {emirate}, {field}"
    labels.update({"8":"Box 8 — Total output VAT","11":"Box 11 — Total recoverable inputs",
        "12":"Box 12 — Total tax due","13":"Box 13 — Total recoverable tax","14":"Box 14 — Net payable / recoverable"})
    values={key:None for key in labels}
    blockers=[]
    sources=[]
    status="NOT_PREPARED"
    if workpaper:
        vat,period=workpaper
        status=vat.status.value
        try:
            checked=await evidence(db,period,vat.evidence["configuration"],require_closed=vat.status!=VATReturnStatus.DRAFT)
            if checked["fingerprint"]!=vat.evidence.get("fingerprint"):raise ValueError("Source transactions changed; prepare the workpaper again")
            vat.recalculate()
            for key in values:
                if key.startswith("1_") and key.count("_")==2:values[key]=float(checked["boxes"].get("box"+key,0))
                elif "_" in key:values[key]=float(getattr(vat,"box"+key) or 0)
            values.update({"8":float(vat.box8_total_output_vat),"11":float(vat.box11_vat),"12":float(vat.box12_vat),
                "13":float(vat.box13_total_input_vat),"14":float(vat.box14_net_vat_due)})
            rows=(await db.execute(select(Voucher).where(Voucher.id.in_(checked["source_voucher_ids"]),Voucher.client_id==client_id))).scalars().all()
            sources=[{"voucher_id":v.id,"voucher_type":v.voucher_type,"voucher_number":v.voucher_number,"date":str(v.voucher_date),
                "party":v.party_name,"amount":float(v.amount),"tax_amount":float(v.tax_amount or 0),"document_id":v.document_id,
                "tally_verified_at":v.tally_verified_at.isoformat()} for v in rows]
        except Exception as exc:blockers.append(str(exc))
    else:
        blockers.append("Prepare the complete return and its ledger classifications in the company Periods tab. A monthly activity summary is not a tax return.")
    return {"client_id":client_id,"from_date":str(start),"to_date":str(end),"period":f"{start} to {end}",
        "boxes":values,"labels":labels,"source":"Reviewed VAT workpaper and live control-account reconciliation",
        "status":status,"ready_for_ca_review":not blockers,"blocking_issues":blockers,"source_vouchers":sources}


# ── AR / AP Ageing ────────────────────────────────────────────────────────────

@router.get("/ageing")
async def get_ageing(
    client_id: str = Query(...),
    as_of_date: str = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """AR and AP ageing report bucketed into 0-30, 31-60, 61-90, 90+ days."""
    from datetime import timedelta

    today = date.fromisoformat(as_of_date) if as_of_date else date.today()

    from app.services.bill_ledger import bill_rows
    client = (await db.execute(select(Client).where(Client.id == client_id))).scalar_one()
    bills = await bill_rows(db,client,today)
    ar_invoices = {i:r for i,r in enumerate(bills) if r["side"] == "ar"}
    ap_invoices = {i:r for i,r in enumerate(bills) if r["side"] == "ap"}

    def _age_bucket(d: date) -> str:
        days = (today - d).days
        if days <= 30:
            return "0-30"
        elif days <= 60:
            return "31-60"
        elif days <= 90:
            return "61-90"
        return "90+"

    def _build_rows(ledger: dict) -> list:
        rows = []
        for data in ledger.values():
            outstanding = round(float(data["outstanding"]), 2)
            if outstanding < 0.01:
                continue
            bucket = _age_bucket(data["invoice_date"])
            rows.append({
                "party": data["party"],
                "invoice_reference": data["reference"],
                "outstanding": outstanding,
                "bucket": bucket,
                "days": (today - data["invoice_date"]).days,
                "oldest_invoice_date": str(data["invoice_date"]),
            })
        return sorted(rows, key=lambda r: -r["days"])

    ar_rows = _build_rows(ar_invoices)
    ap_rows = _build_rows(ap_invoices)

    def _bucket_totals(rows: list) -> dict:
        totals = {"0-30": 0.0, "31-60": 0.0, "61-90": 0.0, "90+": 0.0}
        for r in rows:
            totals[r["bucket"]] = round(totals[r["bucket"]] + r["outstanding"], 2)
        return totals

    return {
        "client_id": client_id,
        "as_of_date": str(today),
        "ar": {
            "rows": ar_rows,
            "totals": _bucket_totals(ar_rows),
            "grand_total": round(sum(r["outstanding"] for r in ar_rows), 2),
        },
        "ap": {
            "rows": ap_rows,
            "totals": _bucket_totals(ap_rows),
            "grand_total": round(sum(r["outstanding"] for r in ap_rows), 2),
        },
    }


# ── Balance Sheet ─────────────────────────────────────────────────────────────

@router.get("/balance-sheet")
async def get_balance_sheet(
    client_id: str = Query(...),
    as_of_date: str = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Final balance sheet from the selected, verified Tally company's actual groups."""
    today = date.fromisoformat(as_of_date) if as_of_date else date.today()
    client = (await db.execute(select(Client).where(Client.id == client_id))).scalar_one()
    from app.services.financial_reports import snapshot, balance_sheet
    try:
        data = await snapshot(client, today)
        result = balance_sheet(data)
        if not result["balanced"]:
            raise ValueError("The live balance sheet does not balance; resolve ledger or inventory policy differences")
    except Exception as exc:
        raise HTTPException(409, f"Financial report unavailable: {exc}")
    return {**result, "client_id": client_id, "as_of_date": str(today), "source": "tally_live",
        "company_guid": data["company_guid"], "accounting_policy": "purchases_opening_closing_stock"}


# ── Tax Invoice Register ───────────────────────────────────────────────────────

@router.get("/tax-invoice-register")
async def get_tax_invoice_register(
    client_id: str = Query(...),
    from_date: str = Query(None),
    to_date: str = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Output tax register — all sales invoices with VAT amounts."""
    today = date.today()
    _from = date.fromisoformat(from_date or f"{today.year}-04-01")
    _to = date.fromisoformat(to_date or today.isoformat())

    SALES_TYPES = {"sales_invoice", "Sales Invoice", "Sales", "our_sales_invoice"}
    q = select(Voucher).where(
        Voucher.client_id == client_id,
        *verified_posting_filters(),
        Voucher.voucher_date >= _from,
        Voucher.voucher_date <= _to,
    ).order_by(Voucher.voucher_date)
    result = await db.execute(q)
    vouchers = result.scalars().all()

    rows = []
    total_taxable, total_vat, total_gross = 0.0, 0.0, 0.0

    for v in vouchers:
        if v.voucher_type not in SALES_TYPES:
            continue
        gross = float(v.amount or 0)
        vat = float(v.tax_amount or 0)
        taxable = gross - vat
        # Try to get VAT from entries if tax_amount is 0
        if vat == 0:
            entries = v.approved_entries or v.ledger_entries or []
            if isinstance(entries, list):
                vat = sum(float(e.get("amount") or 0) for e in entries if "output vat" in (e.get("ledger_name") or "").lower())
                taxable = gross - vat
        rows.append({
            "date": str(v.voucher_date),
            "voucher_id": v.id,
            "invoice_no": v.voucher_number or v.bill_ref or "—",
            "party": v.party_name or "—",
            "narration": (v.narration or "")[:80],
            "taxable_amount": round(taxable, 2),
            "vat_amount": round(vat, 2),
            "gross_amount": round(gross, 2),
            "currency": v.currency or "AED",
            "status": v.status,
        })
        total_taxable += taxable
        total_vat += vat
        total_gross += gross

    return {
        "client_id": client_id,
        "from_date": str(_from),
        "to_date": str(_to),
        "rows": rows,
        "summary": {
            "count": len(rows),
            "total_taxable": round(total_taxable, 2),
            "total_vat": round(total_vat, 2),
            "total_gross": round(total_gross, 2),
        },
    }


# ── Purchase Register ─────────────────────────────────────────────────────────

@router.get("/purchase-register")
async def get_purchase_register(
    client_id: str = Query(...),
    from_date: str = Query(None),
    to_date: str = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Input tax register — all purchase invoices with recoverable VAT."""
    today = date.today()
    _from = date.fromisoformat(from_date or f"{today.year}-04-01")
    _to = date.fromisoformat(to_date or today.isoformat())

    PURCHASE_TYPES = {"purchase_invoice", "Purchase Invoice", "Purchase", "supplier_invoice", "bank_charges_voucher"}
    q = select(Voucher).where(
        Voucher.client_id == client_id,
        *verified_posting_filters(),
        Voucher.voucher_date >= _from,
        Voucher.voucher_date <= _to,
    ).order_by(Voucher.voucher_date)
    result = await db.execute(q)
    vouchers = result.scalars().all()

    rows = []
    total_taxable, total_vat, total_gross = 0.0, 0.0, 0.0

    for v in vouchers:
        if v.voucher_type not in PURCHASE_TYPES:
            continue
        gross = float(v.amount or 0)
        vat = float(v.tax_amount or 0)
        taxable = gross - vat
        if vat == 0:
            entries = v.approved_entries or v.ledger_entries or []
            if isinstance(entries, list):
                vat = sum(float(e.get("amount") or 0) for e in entries if "input vat" in (e.get("ledger_name") or "").lower())
                taxable = gross - vat
        rows.append({
            "date": str(v.voucher_date),
            "voucher_id": v.id,
            "invoice_no": v.voucher_number or v.bill_ref or "—",
            "supplier": v.party_name or "—",
            "narration": (v.narration or "")[:80],
            "taxable_amount": round(taxable, 2),
            "vat_amount": round(vat, 2),
            "gross_amount": round(gross, 2),
            "currency": v.currency or "AED",
            "status": v.status,
        })
        total_taxable += taxable
        total_vat += vat
        total_gross += gross

    return {
        "client_id": client_id,
        "from_date": str(_from),
        "to_date": str(_to),
        "rows": rows,
        "summary": {
            "count": len(rows),
            "total_taxable": round(total_taxable, 2),
            "total_vat": round(total_vat, 2),
            "total_gross": round(total_gross, 2),
        },
    }


# ── Party Ledger ──────────────────────────────────────────────────────────────

@router.get("/party-ledger")
async def get_party_ledger(
    client_id: str = Query(...),
    party_name: str = Query(...),
    from_date: str = Query(None),
    to_date: str = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Statement of account for a specific party with running balance."""
    today = date.today()
    _from = date.fromisoformat(from_date or f"{today.year}-01-01")
    _to = date.fromisoformat(to_date or today.isoformat())

    from datetime import timedelta
    from decimal import Decimal
    from app.services.accounting import verified_ledger_balances
    client=(await db.execute(select(Client).where(Client.id==client_id))).scalar_one()
    balances=await verified_ledger_balances(db,client,_from-timedelta(days=1))
    running=sum((value for name,value in balances.items() if name.casefold()==party_name.strip().casefold()),Decimal(0))
    # An opening at the first day is brought forward, not current-period income.
    from app.models.tally_setup_job import TallySetupJob
    openings=(await db.execute(select(TallySetupJob).where(TallySetupJob.client_id==client.id,TallySetupJob.tenant_id==client.tenant_id,
        TallySetupJob.company_guid==(client.tally_setup or {}).get("company_guid"),TallySetupJob.state=="verified"))).scalars().all()
    for job in openings:
        if job.payload.get("kind")=="company_opening" and job.payload["cutover_date"]==str(_from):
            for line in job.payload["lines"]:
                if line["ledger"].casefold()==party_name.strip().casefold():running+=Decimal(line["amount"])*(1 if line["type"]=="debit" else -1)
    opening=running
    vouchers=(await db.execute(select(Voucher).where(Voucher.client_id==client_id,*verified_posting_filters(),
        Voucher.voucher_date>=_from,Voucher.voucher_date<=_to).order_by(Voucher.voucher_date,Voucher.created_at))).scalars().all()
    rows=[]
    for v in vouchers:
        debit=credit=Decimal(0)
        for e in v.approved_entries or v.ledger_entries or []:
            if str(e.get("ledger_name") or "").strip().casefold()!=party_name.strip().casefold():continue
            if e.get("is_debit"):debit+=Decimal(str(e.get("amount") or 0))
            else:credit+=Decimal(str(e.get("amount") or 0))
        if not debit and not credit:continue
        running+=debit-credit
        rows.append({"date":str(v.voucher_date),"voucher_id":v.id,"type":v.voucher_type,"ref":v.voucher_number or v.bill_ref or v.id,
            "narration":v.narration or "","debit":float(debit),"credit":float(credit),"balance":float(running)})
    return {"client_id":client_id,"party_name":party_name,"from_date":str(_from),"to_date":str(_to),"rows":rows,
        "opening_balance":float(opening),"closing_balance":float(running),"total_debit":round(sum(r["debit"] for r in rows),2),
        "total_credit":round(sum(r["credit"] for r in rows),2),"source":"verified_openings_and_posted_ledger_entries"}


# ── Party List (for autocomplete) ─────────────────────────────────────────────

@router.get("/parties")
async def get_parties(
    client_id: str = Query(...),
    db: AsyncSession = Depends(get_db),
):
    """Distinct party names for a client."""
    q = select(Voucher.party_name).where(
        Voucher.client_id == client_id,
        Voucher.party_name.isnot(None),
    ).distinct()
    result = await db.execute(q)
    names = sorted([r[0] for r in result.fetchall() if r[0]])
    return {"parties": names}


# ── Sales Analysis ────────────────────────────────────────────────────────────

@router.get("/sales-analysis")
async def get_sales_analysis(
    client_id: str = Query(...),
    from_date: str = Query(None),
    to_date: str = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Sales grouped by month and by customer."""
    today = date.today()
    _from = date.fromisoformat(from_date or f"{today.year}-01-01")
    _to = date.fromisoformat(to_date or today.isoformat())

    SALES_TYPES = {"sales_invoice", "Sales Invoice", "Sales"}
    q = select(Voucher).where(
        Voucher.client_id == client_id,
        Voucher.voucher_type.in_(SALES_TYPES),
        *verified_posting_filters(),
        Voucher.voucher_date >= _from,
        Voucher.voucher_date <= _to,
    ).order_by(Voucher.voucher_date)
    result = await db.execute(q)
    vouchers = result.scalars().all()

    by_month: dict[str, float] = {}
    by_customer: dict[str, float] = {}
    total = 0.0

    for v in vouchers:
        amt = float(v.amount or 0)
        month_key = v.voucher_date.strftime("%b %Y")
        party = v.party_name or "Unknown"
        by_month[month_key] = round(by_month.get(month_key, 0) + amt, 2)
        by_customer[party] = round(by_customer.get(party, 0) + amt, 2)
        total += amt

    return {
        "client_id": client_id,
        "from_date": str(_from),
        "to_date": str(_to),
        "total_sales": round(total, 2),
        "invoice_count": len(vouchers),
        "by_month": [{"month": k, "amount": v} for k, v in by_month.items()],
        "by_customer": sorted([{"customer": k, "amount": v} for k, v in by_customer.items()], key=lambda x: -x["amount"]),
    }


# ── Voucher Register ──────────────────────────────────────────────────────────

@router.get("/voucher-register")
async def get_voucher_register(
    client_id: str = Query(...),
    from_date: str = Query(None),
    to_date: str = Query(None),
    voucher_type: str = Query(None),
    status: str = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Full audit-trail register of all vouchers."""
    today = date.today()
    _from = date.fromisoformat(from_date or f"{today.year}-04-01")
    _to = date.fromisoformat(to_date or today.isoformat())

    filters = [
        Voucher.client_id == client_id,
        Voucher.voucher_date >= _from,
        Voucher.voucher_date <= _to,
    ]
    if voucher_type:
        filters.append(Voucher.voucher_type == voucher_type)
    if status:
        filters.append(Voucher.status == status)

    q = select(Voucher).where(*filters).order_by(Voucher.voucher_date.desc())
    result = await db.execute(q)
    vouchers = result.scalars().all()

    rows = [{
        "date": str(v.voucher_date),
        "voucher_id": v.id,
        "type": v.voucher_type,
        "ref": v.voucher_number or v.bill_ref or "—",
        "party": v.party_name or "—",
        "narration": (v.narration or "")[:80],
        "amount": round(float(v.amount or 0), 2),
        "tax": round(float(v.tax_amount or 0), 2),
        "currency": v.currency or "AED",
        "status": v.status,
        "approved_by": v.approved_by or "—",
    } for v in vouchers]

    by_type: dict[str, dict] = {}
    for r in rows:
        t = r["type"]
        if t not in by_type:
            by_type[t] = {"count": 0, "amount": 0.0}
        by_type[t]["count"] += 1
        by_type[t]["amount"] = round(by_type[t]["amount"] + r["amount"], 2)

    return {
        "client_id": client_id,
        "from_date": str(_from),
        "to_date": str(_to),
        "rows": rows,
        "summary": {
            "total_vouchers": len(rows),
            "total_amount": round(sum(r["amount"] for r in rows), 2),
            "by_type": [{"type": k, **v} for k, v in sorted(by_type.items())],
        },
    }


# ── Cash Flow Statement ────────────────────────────────────────────────────────

@router.get("/cash-flow")
async def get_cash_flow(
    client_id: str = Query(...),
    from_date: str = Query(None),
    to_date: str = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Approximate cash flow from voucher activity."""
    today = date.today()
    _from = date.fromisoformat(from_date or f"{today.year}-04-01")
    _to = date.fromisoformat(to_date or today.isoformat())

    from app.services.financial_reports import snapshot
    from app.services.accounting import bank_leg
    from decimal import Decimal
    client=(await db.execute(select(Client).where(Client.id==client_id))).scalar_one()
    try: chart=await snapshot(client,_to)
    except Exception as exc:raise HTTPException(409,f"Verify the live accounting chart before cash-flow reporting: {exc}")
    cash={r["name"] for r in chart["ledgers"] if r.get("cash_account")}
    accounts={r["name"]:r for r in chart["ledgers"]}
    vouchers=(await db.execute(select(Voucher).where(Voucher.client_id==client_id,*verified_posting_filters(),
        Voucher.voucher_date>=_from,Voucher.voucher_date<=_to).order_by(Voucher.voucher_date))).scalars().all()
    sections={key:{"inflows":[],"outflows":[],"total_inflows":0.0,"total_outflows":0.0,"net":0.0} for key in ("operating","investing","financing")}
    for v in vouchers:
        movement=sum((bank_leg(v,name) for name in cash),Decimal(0))
        if not movement:continue
        entries=v.approved_entries or v.ledger_entries or []
        counterpart=[accounts.get(e.get("ledger_name")) for e in entries if e.get("ledger_name") not in cash and e.get("amount")]
        if any(r is None for r in counterpart):raise HTTPException(409,"A cash-flow counterpart is absent from the verified accounting chart")
        kinds={"financing" if r["category"]=="equity" or r["parent"] in ("Loans (Liability)","Secured Loans","Unsecured Loans")
            else "investing" if r.get("investing_account") else "operating" for r in counterpart if r["category"]!="tax"}
        if len(kinds)>1:raise HTTPException(409,"A cash transaction spans different cash-flow categories; split and review its allocation")
        section=sections[next(iter(kinds),"operating")]
        side="inflows" if movement>0 else "outflows"
        section[side].append({"date":str(v.voucher_date),"ref":v.voucher_number or v.bill_ref or v.id,
            "description":v.party_name or v.narration or v.voucher_type,"amount":float(abs(movement))})
    for section in sections.values():
        for side in ("inflows","outflows"):section["total_"+side]=round(sum(r["amount"] for r in section[side]),2)
        section["net"]=round(section["total_inflows"]-section["total_outflows"],2)
    return {"client_id":client_id,"from_date":str(_from),"to_date":str(_to),**sections,
        "net_change":round(sum(r["net"] for r in sections.values()),2),"source":"verified_cash_and_bank_ledger_movements",
        "note":"Cash and bank legs only; credit invoices are excluded and internal transfers net to zero."}


# ── Expense Analysis ───────────────────────────────────────────────────────────

@router.get("/expense-analysis")
async def get_expense_analysis(
    client_id: str = Query(...),
    from_date: str = Query(None),
    to_date: str = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Expenses grouped by ledger name and by month."""
    today = date.today()
    _from = date.fromisoformat(from_date or f"{today.year}-04-01")
    _to = date.fromisoformat(to_date or today.isoformat())

    EXPENSE_KEYWORDS = ["expense", "cost", "salary", "salaries", "rent", "utility", "utilities", "depreciation", "maintenance", "insurance", "marketing", "advertising", "bank charges", "interest", "postage", "travel", "transport", "printing"]

    q = select(Voucher).where(
        Voucher.client_id == client_id,
        *verified_posting_filters(),
        Voucher.voucher_date >= _from,
        Voucher.voucher_date <= _to,
    )
    result = await db.execute(q)
    vouchers = result.scalars().all()

    by_category: dict[str, float] = {}
    by_month: dict[str, float] = {}
    total = 0.0

    for v in vouchers:
        entries = v.approved_entries or v.ledger_entries or []
        if not isinstance(entries, list):
            continue
        month_key = v.voucher_date.strftime("%b %Y")
        for e in entries:
            name = (e.get("ledger_name") or "").strip()
            amt = float(e.get("amount") or 0)
            if not name or amt <= 0:
                continue
            if any(k in name.lower() for k in EXPENSE_KEYWORDS):
                by_category[name] = round(by_category.get(name, 0) + amt, 2)
                by_month[month_key] = round(by_month.get(month_key, 0) + amt, 2)
                total += amt

    return {
        "client_id": client_id,
        "from_date": str(_from),
        "to_date": str(_to),
        "total_expenses": round(total, 2),
        "by_category": sorted([{"category": k, "amount": v} for k, v in by_category.items()], key=lambda x: -x["amount"]),
        "by_month": [{"month": k, "amount": v} for k, v in by_month.items()],
    }


# ── Outstanding Invoices ───────────────────────────────────────────────────────

@router.get("/outstanding")
async def get_outstanding_invoices(
    client_id: str = Query(...),
    as_of_date: str = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Unpaid sales invoices with days overdue."""
    today = date.fromisoformat(as_of_date) if as_of_date else date.today()

    from app.services.bill_ledger import bill_rows
    client=(await db.execute(select(Client).where(Client.id==client_id))).scalar_one()
    bills=await bill_rows(db,client,today)
    parties={}
    for bill in bills:
        if bill["side"]!="ar" or bill["outstanding"]<=0:continue
        item=parties.setdefault(bill["party"],{"party":bill["party"],"outstanding":0.0,"days_overdue":0,"oldest_invoice_date":str(today),"invoice_count":0})
        item["outstanding"]+=float(bill["outstanding"])
        item["invoice_count"]+=1
        item["oldest_invoice_date"]=min(item["oldest_invoice_date"],str(bill["invoice_date"]))
        item["days_overdue"]=max(item["days_overdue"],(today-bill["invoice_date"]).days)
    rows=sorted(parties.values(),key=lambda r:-r["days_overdue"])
    for row in rows:row["outstanding"]=round(row["outstanding"],2)
    return {"client_id":client_id,"as_of_date":str(today),"rows":rows,
        "total_outstanding":round(sum(r["outstanding"] for r in rows),2),"count":len(rows)}
