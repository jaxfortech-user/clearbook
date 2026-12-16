"""Financial reports with fail-closed responses and tenant-scoped access."""
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape
from datetime import date
from contextlib import asynccontextmanager
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from app.core.database import get_db
from app.core.deps import get_current_user, tenant_filter
from app.core.tally_routing import dashboard_tally_read, route_tally_xml
from app.models.client import Client
from app.models.user import User
from app.services.tally_report_data import tally_report_vouchers, tally_bill_rows
from app.services.trading_dashboard import dashboard_activity, dashboard_position, dashboard_source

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


@asynccontextmanager
async def _read_scope(request, client):
    # Direct callers (including dashboard composition) also need protection.
    if request is None or getattr(request, "scope", {}).get("report_client") == client.id:
        yield
    else:
        async with dashboard_tally_read(client, is_disconnected=request.is_disconnected):
            yield


async def _protect_reports(request: Request, client: Client = Depends(_require_report_client)):
    try:
        async with _read_scope(request, client):
            request.scope["report_client"] = client.id
            try:
                yield
            finally:
                request.scope.pop("report_client", None)
    except (ConnectionError, TimeoutError, ValueError) as exc:
        raise HTTPException(409, str(exc) or "Tally did not finish the report.") from exc


router = APIRouter(dependencies=[Depends(_protect_reports)])


@router.get("/trading-dashboard")
async def get_trading_dashboard(
    request: Request,
    from_date: date,
    to_date: date,
    client: Client = Depends(_require_report_client),
):
    if from_date > to_date:
        raise HTTPException(422, "Start date must be on or before end date")
    try:
        async with _read_scope(request, client):
            activity = await dashboard_activity(client, from_date, to_date)
    except Exception as exc:
        raise HTTPException(409, f"Tally trading activity is unavailable: {exc}") from exc
    return {**activity, **dashboard_source(client, from_date, to_date)}


@router.get("/trading-dashboard/position")
async def get_trading_dashboard_position(
    request: Request,
    as_of_date: date,
    client: Client = Depends(_require_report_client),
):
    try:
        async with _read_scope(request, client):
            position = await dashboard_position(client, as_of_date)
    except Exception as exc:
        raise HTTPException(409, f"Tally closing balances are unavailable: {exc}") from exc
    return {**position, **dashboard_source(client, as_of_date, as_of_date)}


@router.get("/trading-dashboard/profit")
async def get_trading_dashboard_profit(
    request: Request,
    from_date: date,
    to_date: date,
    client: Client = Depends(_require_report_client),
    db: AsyncSession = Depends(get_db),
):
    try:
        async with _read_scope(request, client):
            return await get_tally_report(client.id, "profit_loss", str(from_date), str(to_date), db)
    except (ConnectionError, ValueError) as exc:
        raise HTTPException(409, f"Tally profit and loss is unavailable: {exc}") from exc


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

    if not client.tally_company:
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
    """VAT workings from live Tally voucher ledger entries."""
    today = date.today()
    _from = date.fromisoformat(from_date or f"{today.year}-04-01")
    _to = date.fromisoformat(to_date or today.isoformat())
    if _from > _to:
        raise HTTPException(status_code=422, detail="Start date must be on or before end date")

    client = (await db.execute(select(Client).where(Client.id == client_id))).scalar_one()
    try:
        vouchers = await tally_report_vouchers(client, _from, _to)
    except Exception as exc:
        raise HTTPException(409, f"Live Tally VAT data unavailable: {exc}")

    output_vat = 0.0
    input_vat = 0.0
    output_entries: list = []
    input_entries: list = []

    for v in vouchers:
        # Settlement vouchers normally have no VAT ledger movement. If Tally
        # contains a VAT entry (for example bank charges), include that live row.
        for e in v["entries"]:
            name_lower = e["ledger_name"].lower()
            raw_amount = float(e["amount"])
            is_debit = e["is_debit"]
            row = {
                "voucher_id": v["id"],
                "voucher_type": v["type"],
                "voucher_date": str(v["date"]),
                "narration": v["narration"],
                "ledger": e["ledger_name"],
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
        "source": "Live Tally voucher ledger entries",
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
async def get_stock_on_hand(client_id: str = Query(...), db: AsyncSession = Depends(get_db), as_of_date: date | None = None):
    from app.services.financial_reports import snapshot
    client=(await db.execute(select(Client).where(Client.id==client_id))).scalar_one()
    try:
        data=await snapshot(client,as_of_date or date.today())
    except Exception as exc:
        raise HTTPException(409,f"Inventory report unavailable: {exc}")
    return {"client_id":client_id,"as_of_date":as_of_date or date.today(),"items":data["stock_rows"],"total_value":float(data["stock"]),
        "source":"tally_live","company_guid":data["company_guid"],
        "note":"Includes actual Tally opening inventory and all physical movements."}


@router.get("/vat201")
async def get_vat201(
    client_id: str = Query(...),
    from_date: str = Query(None),
    to_date: str = Query(None),
    db: AsyncSession = Depends(get_db),
):
    from app.models.client_period import ClientPeriod, VATReturn
    from types import SimpleNamespace
    from datetime import timedelta
    from app.services.vat_workpaper import compute_boxes
    from app.services.financial_reports import snapshot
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
            configuration=vat.evidence["configuration"]
            client=(await db.execute(select(Client).where(Client.id==client_id))).scalar_one()
            live=await tally_report_vouchers(client,start,end)
            mappings=configuration["mappings"]
            # Workpaper rules may have been keyed by a Clearbook ID, a Tally
            # number, or a Tally reference. Resolve them against this live export
            # and pass only Tally identities into the classifier.
            ref_index={}
            for voucher in live:
                for ref in (voucher["id"],voucher["number"],voucher["reference"]):
                    if ref:
                        ref_index.setdefault(str(ref).casefold(),set()).add(voucher["id"])
            live_mappings=[]
            for mapping in mappings:
                rule=dict(mapping)
                source=rule.get("voucher_id")
                if source:
                    matches=ref_index.get(str(source).casefold(),set())
                    if len(matches)!=1:
                        raise ValueError("A source-specific VAT classification does not identify exactly one live Tally voucher. Reconfirm it against the Tally voucher number")
                    rule["voucher_id"]=next(iter(matches))
                live_mappings.append(rule)
            live_models=[SimpleNamespace(id=v["id"],declared_side=None,voucher_type=v["type"],
                tax_amount=float(v["tax_amount"]),approved_entries=None,
                ledger_entries=[{"ledger_name":e["ledger_name"],"amount":float(e["amount"]),"is_debit":e["is_debit"]} for e in v["entries"]],
                voucher_date=v["date"],narration=v["narration"],tally_verified_at="live") for v in live]
            calculated,_,calculated_sources=compute_boxes(live_models,live_mappings)
            for key in values:
                if key.startswith("1_") and key.count("_")==2:
                    values[key]=float(calculated.get("box"+key,0))
                elif "_" in key:
                    values[key]=float(calculated.get("box"+key,0))
            output_total=sum(float(calculated.get(f"box{i}_vat",0)) for i in (1,2,3,6,7))
            input_total=sum(float(calculated.get(f"box{i}_vat",0)) for i in (9,10))
            values.update({"8":output_total,"11":input_total,"12":output_total,"13":input_total,"14":output_total-input_total})
            source_ids={row["voucher_id"] for row in calculated_sources}
            sources=[{"voucher_id":v["id"],"tally_voucher_id":v["id"],"voucher_type":v["type"],
                "voucher_number":v["number"],"date":str(v["date"]),"party":v["party"],
                "amount":float(v["amount"]),"tax_amount":float(v["tax_amount"]),"document_id":None,
                "tally_verified_at":"live"} for v in live if v["id"] in source_ids]

            before=await snapshot(client,start-timedelta(days=1),include_stock=False)
            after=await snapshot(client,end,include_stock=False)
            before_balances={r["name"].casefold():r["balance"] for r in before["ledgers"]}
            after_balances={r["name"].casefold():r["balance"] for r in after["ledgers"]}
            requested={role:configuration[f"{role}_ledger"] for role in ("input","output")}
            if len({name.casefold() for name in requested.values()})!=2:
                raise ValueError("Select separate input and output VAT control ledgers in the reviewed workpaper")
            setup_controls=set((client.tally_setup or {}).get("vat_control_ledgers") or [])
            if setup_controls and setup_controls!={name for name in requested.values()}:
                raise ValueError("The workpaper VAT control ledgers differ from the verified Tally company setup")
            for role,name in requested.items():
                key=name.casefold()
                if key not in before_balances or key not in after_balances:
                    raise ValueError(f"Tally did not return the configured {role} VAT control ledger")
                movement=after_balances[key]-before_balances[key]
                if role=="output":movement=-movement
                expected=sum(float(calculated.get(f"box{i}_vat",0)) for i in ((9,10) if role=="input" else (1,2,3,6,7)))
                if abs(float(movement)-expected)>.01:
                    raise ValueError(f"The live Tally {role} VAT control movement does not agree with the classified voucher data")
        except Exception as exc:blockers.append(str(exc))
    else:
        blockers.append("Prepare the complete return and its ledger classifications in the company Periods tab. A monthly activity summary is not a tax return.")
    return {"client_id":client_id,"from_date":str(start),"to_date":str(end),"period":f"{start} to {end}",
        "boxes":values,"labels":labels,"source":"Live Tally vouchers and VAT control ledgers; Clearbook stores review classifications only",
        "status":status,"ready_for_ca_review":not blockers,"blocking_issues":blockers,"source_vouchers":sources}


# ── AR / AP Ageing ────────────────────────────────────────────────────────────

@router.get("/ageing")
async def get_ageing(
    request: Request,
    client_id: str = Query(...),
    as_of_date: str = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """AR and AP ageing report bucketed into 0-30, 31-60, 61-90, 90+ days."""
    from datetime import timedelta

    today = date.fromisoformat(as_of_date) if as_of_date else date.today()

    client = (await db.execute(select(Client).where(Client.id == client_id))).scalar_one()
    try:
        async with _read_scope(request, client):
            vouchers = await tally_report_vouchers(client, date(1900, 1, 1), today)
        bills = tally_bill_rows(vouchers, today)
    except Exception as exc:
        raise HTTPException(409,f"Live Tally ageing data unavailable: {exc}")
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
        "source": "tally_live",
    }


# ── Balance Sheet ─────────────────────────────────────────────────────────────

@router.get("/balance-sheet")
async def get_balance_sheet(
    request: Request,
    client_id: str = Query(...),
    as_of_date: str = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Final balance sheet from the selected, verified Tally company's actual groups."""
    today = date.fromisoformat(as_of_date) if as_of_date else date.today()
    client = (await db.execute(select(Client).where(Client.id == client_id))).scalar_one()
    from app.services.financial_reports import snapshot, balance_sheet
    try:
        async with _read_scope(request, client):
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

    SALES_TYPES = {"sales invoice", "sales", "credit note"}
    client = (await db.execute(select(Client).where(Client.id == client_id))).scalar_one()
    try:
        vouchers = await tally_report_vouchers(client, _from, _to)
    except Exception as exc:
        raise HTTPException(409, f"Live Tally sales data unavailable: {exc}")

    rows = []
    total_taxable, total_vat, total_gross = 0.0, 0.0, 0.0

    for v in vouchers:
        if v["type"].casefold() not in SALES_TYPES:
            continue
        gross = float(v["amount_signed"])
        vat = sum(float(e["signed"]) * -1 for e in v["entries"] if "output vat" in e["ledger_name"].casefold())
        taxable = gross - vat
        rows.append({
            "date": str(v["date"]),
            "voucher_id": v["id"],
            "invoice_no": v["reference"] or v["number"] or "—",
            "party": v["party"] or "—",
            "narration": v["narration"][:80],
            "taxable_amount": round(taxable, 2),
            "vat_amount": round(vat, 2),
            "gross_amount": round(gross, 2),
            "currency": "AED",
            "status": "present in Tally",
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
        "source": "tally_live",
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

    PURCHASE_TYPES = {"purchase invoice", "purchase", "debit note"}
    client = (await db.execute(select(Client).where(Client.id == client_id))).scalar_one()
    try:
        vouchers = await tally_report_vouchers(client, _from, _to)
    except Exception as exc:
        raise HTTPException(409, f"Live Tally purchase data unavailable: {exc}")

    rows = []
    total_taxable, total_vat, total_gross = 0.0, 0.0, 0.0

    for v in vouchers:
        has_input_vat=any("input vat" in e["ledger_name"].casefold() for e in v["entries"])
        if v["type"].casefold() not in PURCHASE_TYPES and not has_input_vat:
            continue
        gross = -float(v["amount_signed"])
        vat = sum(float(e["signed"]) for e in v["entries"] if "input vat" in e["ledger_name"].casefold())
        taxable = gross - vat
        rows.append({
            "date": str(v["date"]),
            "voucher_id": v["id"],
            "invoice_no": v["reference"] or v["number"] or "—",
            "supplier": v["party"] or "—",
            "narration": v["narration"][:80],
            "taxable_amount": round(taxable, 2),
            "vat_amount": round(vat, 2),
            "gross_amount": round(gross, 2),
            "currency": "AED",
            "status": "present in Tally",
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
        "source": "tally_live",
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
    from app.services.linked_tally import TallyGateway, num, txt
    client=(await db.execute(select(Client).where(Client.id==client_id))).scalar_one()
    try:
        # Read only the selected party's ledger balance for the opening point.
        # A full financial snapshot also exports every ledger and stock item,
        # which is unnecessary here and can make Tally unresponsive.
        if not client.tally_company:
            raise ValueError("Configure this company's Tally connection before loading the party ledger")
        opening_date = _from-timedelta(days=1)
        gateway = TallyGateway(client, client.tally_company, date(1900, 1, 1), opening_date)
        company = await gateway.object("Company", client.tally_company, ["Name", "GUID"])
        guid = txt(company, "GUID")
        configured_guid = (client.tally_setup or {}).get("company_guid")
        if not guid or guid != configured_guid:
            raise ValueError("The selected Tally company identity is not verified")
        ledger = await gateway.object("Ledger", party_name, ["Name", "Parent", "ClosingBalance"])
        raw_opening = txt(ledger, "ClosingBalance")
        if not raw_opening:
            raise ValueError("Tally did not return this party's opening balance")
        opening = -num(raw_opening)  # Tally negative is debit; internal positive is debit.
        vouchers=await tally_report_vouchers(client,_from,_to)
    except Exception as exc:
        raise HTTPException(409,f"Live Tally party ledger unavailable: {exc}")
    running=opening
    rows=[]
    for v in vouchers:
        debit=credit=Decimal(0)
        for e in v["entries"]:
            if e["ledger_name"].strip().casefold()!=party_name.strip().casefold():continue
            if e["is_debit"]:debit+=e["amount"]
            else:credit+=e["amount"]
        if not debit and not credit:continue
        running+=debit-credit
        rows.append({"date":str(v["date"]),"voucher_id":v["id"],"type":v["type"],"ref":v["reference"] or v["number"] or v["id"],
            "narration":v["narration"],"debit":float(debit),"credit":float(credit),"balance":float(running)})
    return {"client_id":client_id,"party_name":party_name,"from_date":str(_from),"to_date":str(_to),"rows":rows,
        "opening_balance":float(opening),"closing_balance":float(running),"total_debit":round(sum(r["debit"] for r in rows),2),
        "total_credit":round(sum(r["credit"] for r in rows),2),"source":"tally_live"}


# ── Party List (for autocomplete) ─────────────────────────────────────────────

@router.get("/parties")
async def get_parties(
    client_id: str = Query(...),
    db: AsyncSession = Depends(get_db),
):
    """Distinct party names for a client."""
    client=(await db.execute(select(Client).where(Client.id==client_id))).scalar_one()
    try:
        from app.services.financial_reports import cash_flow_ledger_chart
        chart = await cash_flow_ledger_chart(client)
    except Exception as exc:
        raise HTTPException(409,f"Live Tally party list unavailable: {exc}")
    names = sorted({row["name"] for row in chart if row["groups"] & {"Sundry Debtors", "Sundry Creditors"}})
    return {"parties":names,"source":"tally_live"}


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

    SALES_TYPES = {"sales invoice", "sales", "credit note"}
    client=(await db.execute(select(Client).where(Client.id==client_id))).scalar_one()
    try:
        vouchers=await tally_report_vouchers(client,_from,_to)
    except Exception as exc:
        raise HTTPException(409,f"Live Tally sales analysis unavailable: {exc}")

    by_month: dict[str, float] = {}
    by_customer: dict[str, float] = {}
    total = 0.0
    sales_count = 0

    for v in vouchers:
        if v["type"].casefold() not in SALES_TYPES:
            continue
        # Revenue excludes output VAT. VAT control entries carry the opposite
        # sign to the customer ledger, so adding signed VAT yields net sales;
        # this also handles credit notes without special cases.
        amt = float(v["amount_signed"] + v["tax_signed"])
        sales_count += 1
        month_key = v["date"].strftime("%b %Y")
        party = v["party"] or "Unknown"
        by_month[month_key] = round(by_month.get(month_key, 0) + amt, 2)
        by_customer[party] = round(by_customer.get(party, 0) + amt, 2)
        total += amt

    return {
        "client_id": client_id,
        "from_date": str(_from),
        "to_date": str(_to),
        "total_sales": round(total, 2),
        "invoice_count": sales_count,
        "by_month": [{"month": k, "amount": v} for k, v in by_month.items()],
        "by_customer": sorted([{"customer": k, "amount": v} for k, v in by_customer.items()], key=lambda x: -x["amount"]),
        "source": "tally_live",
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

    client=(await db.execute(select(Client).where(Client.id==client_id))).scalar_one()
    try:
        vouchers=await tally_report_vouchers(client,_from,_to)
    except Exception as exc:
        raise HTTPException(409,f"Live Tally voucher register unavailable: {exc}")
    if voucher_type:
        vouchers=[v for v in vouchers if v["type"].casefold()==voucher_type.casefold()]
    # Tally does not expose Clearbook's workflow approval status. Never filter
    # or label live vouchers with a status that only exists in Clearbook.
    if status:
        raise HTTPException(422,"Workflow status is not a Tally field. Clear the status filter to view Tally vouchers.")

    rows = [{
        "date": str(v["date"]),
        "voucher_id": v["id"],
        "type": v["type"],
        "ref": v["number"] or v["reference"] or "—",
        "party": v["party"] or "—",
        "narration": v["narration"][:80],
        "amount": round(float(v["amount"]), 2),
        "tax": round(float(v["tax_amount"]), 2),
        "currency": "AED",
        "status": "present in Tally",
        "approved_by": "—",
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
        "source": "tally_live",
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

    from app.services.financial_reports import cash_flow_ledger_chart
    from decimal import Decimal
    client=(await db.execute(select(Client).where(Client.id==client_id))).scalar_one()
    try: ledgers=await cash_flow_ledger_chart(client)
    except Exception as exc:raise HTTPException(409,f"Cash-flow report could not read the required Tally chart data: {exc}")
    cash={r["name"].casefold() for r in ledgers if r.get("cash_account")}
    accounts={r["name"].casefold():r for r in ledgers}
    try:
        vouchers=await tally_report_vouchers(client,_from,_to)
    except Exception as exc:
        raise HTTPException(409,f"Live Tally cash-flow data unavailable: {exc}")
    sections={key:{"inflows":[],"outflows":[],"total_inflows":0.0,"total_outflows":0.0,"net":0.0} for key in ("operating","investing","financing")}
    for v in vouchers:
        movement=sum((e["signed"] for e in v["entries"] if e["ledger_name"].strip().casefold() in cash),Decimal(0))
        if not movement:continue
        entries=v["entries"]
        counterpart=[accounts.get(e["ledger_name"].strip().casefold()) for e in entries if e["ledger_name"].strip().casefold() not in cash and e["amount"]]
        if any(r is None for r in counterpart):raise HTTPException(409,"A cash-flow counterpart is absent from the verified accounting chart")
        kinds={"financing" if r["category"]=="equity" or r["parent"] in ("Loans (Liability)","Secured Loans","Unsecured Loans")
            else "investing" if r.get("investing_account") else "operating" for r in counterpart if r["category"]!="tax"}
        if len(kinds)>1:raise HTTPException(409,"A cash transaction spans different cash-flow categories; split and review its allocation")
        section=sections[next(iter(kinds),"operating")]
        side="inflows" if movement>0 else "outflows"
        section[side].append({"date":str(v["date"]),"ref":v["number"] or v["reference"] or v["id"],
            "description":v["party"] or v["narration"] or v["type"],"amount":float(abs(movement))})
    for section in sections.values():
        for side in ("inflows","outflows"):section["total_"+side]=round(sum(r["amount"] for r in section[side]),2)
        section["net"]=round(section["total_inflows"]-section["total_outflows"],2)
    return {"client_id":client_id,"from_date":str(_from),"to_date":str(_to),**sections,
        "net_change":round(sum(r["net"] for r in sections.values()),2),"source":"tally_live",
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

    from app.services.financial_reports import expense_ledger_names
    client=(await db.execute(select(Client).where(Client.id==client_id))).scalar_one()
    try:
        expense_ledgers=await expense_ledger_names(client)
        vouchers=await tally_report_vouchers(client,_from,_to)
    except Exception as exc:
        raise HTTPException(409,f"Live Tally expense data unavailable: {exc}")

    by_category: dict[str, float] = {}
    category_vouchers: dict[str, set[str]] = {}
    by_month: dict[str, float] = {}
    expense_voucher_ids: set[str] = set()
    total = 0.0

    for v in vouchers:
        month_key = v["date"].strftime("%b %Y")
        for e in v["entries"]:
            name = e["ledger_name"].strip()
            amt = float(e["amount"])
            if not e["is_debit"] or not name or amt <= 0 or name.casefold() not in expense_ledgers:
                continue
            by_category[name] = round(by_category.get(name, 0) + amt, 2)
            category_vouchers.setdefault(name, set()).add(v["id"])
            expense_voucher_ids.add(v["id"])
            by_month[month_key] = round(by_month.get(month_key, 0) + amt, 2)
            total += amt

    return {
        "client_id": client_id,
        "from_date": str(_from),
        "to_date": str(_to),
        "total_expenses": round(total, 2),
        "by_category": sorted([{"category": k, "amount": v, "count": len(category_vouchers[k])}
                               for k, v in by_category.items()], key=lambda x: -x["amount"]),
        "by_month": [{"month": k, "amount": v} for k, v in by_month.items()],
        "transaction_count": len(expense_voucher_ids),
        "source": "tally_live",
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

    client=(await db.execute(select(Client).where(Client.id==client_id))).scalar_one()
    try:
        bills=tally_bill_rows(await tally_report_vouchers(client,date(1900,1,1),today),today)
    except Exception as exc:
        raise HTTPException(409,f"Live Tally outstanding invoice data unavailable: {exc}")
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
        "total_outstanding":round(sum(r["outstanding"] for r in rows),2),"count":len(rows),"source":"tally_live"}


@router.get("/views/{view}")
async def read_view(view: str, from_date: date, to_date: date,
                    client: Client = Depends(_require_report_client), db: AsyncSession = Depends(get_db)):
    from app.services.report_views import report_view
    from decimal import InvalidOperation
    try:
        data = await report_view(client, from_date, to_date, view, db)
    except (ValueError, InvalidOperation, ConnectionError, TimeoutError) as exc:
        raise HTTPException(409, f"Tally report unavailable: {exc}") from exc
    return {**data, "source": "tally_live", "company": client.tally_company,
            "client_id": client.id, "from_date": from_date, "to_date": to_date, "view": view}
