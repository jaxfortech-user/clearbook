"""
Financial reports from Tally: Trial Balance, Profit & Loss.
Routes via WebSocket tunnel (production) or direct HTTP (dev).
Falls back to demo data when Tally is unreachable.
"""
import xml.etree.ElementTree as ET
from datetime import date
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from app.core.database import get_db
from app.core.tally_routing import route_tally_xml
from app.models.client import Client
from app.models.voucher import Voucher

router = APIRouter()


# ── Demo data (your existing data kept intact) ────────────────────────────────

DEMO_TRIAL_BALANCE = {
    "report_type": "trial_balance",
    "period": "Apr 2024 – Mar 2025",
    "generated_at": "2025-01-11",
    "source": "demo",
    "groups": [
        {
            "name": "Capital Account",
            "entries": [
                {"ledger": "Capital Account", "opening_dr": 0, "opening_cr": 500000, "transactions_dr": 0, "transactions_cr": 0, "closing_dr": 0, "closing_cr": 500000},
            ]
        },
        {
            "name": "Sundry Creditors",
            "entries": [
                {"ledger": "ABC Suppliers",   "opening_dr": 0, "opening_cr": 25000, "transactions_dr": 10000, "transactions_cr": 35000, "closing_dr": 0, "closing_cr": 50000},
                {"ledger": "XYZ Trading LLC", "opening_dr": 0, "opening_cr": 18000, "transactions_dr": 5000,  "transactions_cr": 20000, "closing_dr": 0, "closing_cr": 33000},
            ]
        },
        {
            "name": "Current Assets",
            "entries": [
                {"ledger": "Cash",                       "opening_dr": 15000,  "opening_cr": 0, "transactions_dr": 85000,  "transactions_cr": 72000,  "closing_dr": 28000,  "closing_cr": 0},
                {"ledger": "Bank Account - Emirates NBD","opening_dr": 120000, "opening_cr": 0, "transactions_dr": 320000, "transactions_cr": 290000, "closing_dr": 150000, "closing_cr": 0},
                {"ledger": "Accounts Receivable",        "opening_dr": 45000,  "opening_cr": 0, "transactions_dr": 180000, "transactions_cr": 165000, "closing_dr": 60000,  "closing_cr": 0},
            ]
        },
        {
            "name": "Sales Accounts",
            "entries": [
                {"ledger": "Sales – Services", "opening_dr": 0, "opening_cr": 0, "transactions_dr": 0, "transactions_cr": 450000, "closing_dr": 0, "closing_cr": 450000},
                {"ledger": "Sales – Products", "opening_dr": 0, "opening_cr": 0, "transactions_dr": 0, "transactions_cr": 85000,  "closing_dr": 0, "closing_cr": 85000},
            ]
        },
        {
            "name": "Expenses",
            "entries": [
                {"ledger": "Salaries Payable", "opening_dr": 0, "opening_cr": 0, "transactions_dr": 180000, "transactions_cr": 0, "closing_dr": 180000, "closing_cr": 0},
                {"ledger": "Rent Expense",     "opening_dr": 0, "opening_cr": 0, "transactions_dr": 60000,  "transactions_cr": 0, "closing_dr": 60000,  "closing_cr": 0},
                {"ledger": "Utilities",        "opening_dr": 0, "opening_cr": 0, "transactions_dr": 12000,  "transactions_cr": 0, "closing_dr": 12000,  "closing_cr": 0},
                {"ledger": "Office Expenses",  "opening_dr": 0, "opening_cr": 0, "transactions_dr": 8500,   "transactions_cr": 0, "closing_dr": 8500,   "closing_cr": 0},
            ]
        },
    ],
    "totals": {"debit": 1066500, "credit": 1066500},
}

DEMO_PL = {
    "report_type": "profit_loss",
    "period": "Apr 2024 – Mar 2025",
    "generated_at": "2025-01-11",
    "source": "demo",
    "income": [
        {"name": "Sales – Services", "amount": 450000},
        {"name": "Sales – Products", "amount": 85000},
        {"name": "Other Income",     "amount": 12500},
    ],
    "expenses": [
        {"name": "Salaries & Wages",        "amount": 180000},
        {"name": "Rent Expense",            "amount": 60000},
        {"name": "Cost of Goods Sold",      "amount": 42000},
        {"name": "Utilities",               "amount": 12000},
        {"name": "Office Expenses",         "amount": 8500},
        {"name": "Marketing & Advertising", "amount": 15000},
        {"name": "Depreciation",            "amount": 9000},
    ],
    "gross_profit": 450500,
    "net_profit": 221000,
    "total_income": 547500,
    "total_expenses": 326500,
}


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
        <SVCOMPANYNAME>{company}</SVCOMPANYNAME>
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
        <SVCOMPANYNAME>{company}</SVCOMPANYNAME>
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
            closing_dr = float(ledger.findtext("CLOSINGBALANCE") or 0)
            closing_cr = 0.0
            if closing_dr < 0:
                closing_cr = abs(closing_dr)
                closing_dr = 0.0

            if parent not in groups:
                groups[parent] = []
            groups[parent].append({
                "ledger": name,
                "opening_dr": 0, "opening_cr": 0,
                "transactions_dr": 0, "transactions_cr": 0,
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

    # Fallback to demo if Tally not configured
    if not client.tally_company or not client.tally_host:
        demo = DEMO_PL if report_type == "profit_loss" else DEMO_TRIAL_BALANCE
        return {**demo, "client_id": client_id, "client_name": client.name}

    # Build XML for the requested report
    if report_type == "profit_loss":
        xml = _pl_xml(client.tally_company, _from, _to)
    else:
        xml = _trial_balance_xml(client.tally_company, _from, _to)

    try:
        raw_xml = await route_tally_xml(client, xml)

        # Parse real Tally response
        if report_type == "profit_loss":
            parsed = _parse_pl(raw_xml, period_label)
        else:
            parsed = _parse_trial_balance(raw_xml, period_label)

        if parsed:
            return {**parsed, "client_id": client_id, "client_name": client.name}

        # Parse failed — return demo with warning
        demo = DEMO_PL if report_type == "profit_loss" else DEMO_TRIAL_BALANCE
        return {**demo, "client_id": client_id, "client_name": client.name,
                "source": "demo", "warning": "Could not parse Tally response"}

    except Exception as e:
        # Connector offline or Tally error — graceful demo fallback
        demo = DEMO_PL if report_type == "profit_loss" else DEMO_TRIAL_BALANCE
        return {**demo, "client_id": client_id, "client_name": client.name,
                "source": "demo", "tally_error": str(e)}


@router.get("/vat")
async def get_vat_workings(
    client_id: str = Query(...),
    from_date: str = Query(None),
    to_date: str = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """VAT workings: sum Output VAT 5% and Input VAT 5% ledger lines from approved/synced vouchers."""
    today = date.today()
    _from = date.fromisoformat(from_date or f"{today.year}-04-01")
    _to = date.fromisoformat(to_date or today.isoformat())

    q = select(Voucher).where(
        Voucher.client_id == client_id,
        Voucher.status.in_(["approved", "synced_to_tally"]),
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
            amount = float(e.get("amount") or 0)
            row = {
                "voucher_id": v.id,
                "voucher_type": v.voucher_type,
                "voucher_date": str(v.voucher_date),
                "narration": v.narration,
                "ledger": e.get("ledger_name"),
                "amount": round(amount, 2),
            }
            if "output vat" in name_lower:
                output_vat += amount
                output_entries.append(row)
            elif "input vat" in name_lower:
                input_vat += amount
                input_entries.append(row)

    return {
        "client_id": client_id,
        "from_date": str(_from),
        "to_date": str(_to),
        "output_vat": round(output_vat, 2),
        "input_vat": round(input_vat, 2),
        "net_vat_payable": round(output_vat - input_vat, 2),
        "output_entries": output_entries,
        "input_entries": input_entries,
        "voucher_count": len(vouchers),
    }


@router.get("/stock")
async def get_stock_on_hand(
    client_id: str = Query(...),
    db: AsyncSession = Depends(get_db),
):
    """Aggregate stock items from approved purchase vouchers to show approximate stock on hand."""
    q = select(Voucher).where(
        Voucher.client_id == client_id,
        Voucher.voucher_type.in_(["purchase_invoice", "Purchase"]),
        Voucher.status.in_(["approved", "synced_to_tally"]),
    )
    result = await db.execute(q)
    vouchers = result.scalars().all()

    stock: dict[str, dict] = {}
    for v in vouchers:
        items = v.stock_items or []
        for item in items:
            name = (item.get("item_name") or item.get("description") or "").strip()
            if not name:
                continue
            qty = float(item.get("quantity") or item.get("qty") or 0)
            unit = (item.get("unit") or item.get("uom") or "Nos").strip()
            value = float(item.get("total") or item.get("amount") or 0)
            if name not in stock:
                stock[name] = {"item_name": name, "unit": unit, "qty": 0, "value": 0.0}
            stock[name]["qty"] += qty
            stock[name]["value"] += value

    items_list = sorted(stock.values(), key=lambda x: -x["value"])
    total_value = sum(i["value"] for i in items_list)
    return {
        "client_id": client_id,
        "items": [{**i, "qty": round(i["qty"], 3), "value": round(i["value"], 2)} for i in items_list],
        "total_value": round(total_value, 2),
        "source": "clearbook_vouchers",
        "note": "Approximate — based on purchase voucher stock items; does not account for sales or adjustments",
    }


# ── VAT Form 201 ──────────────────────────────────────────────────────────────

@router.get("/vat201")
async def get_vat201(
    client_id: str = Query(...),
    from_date: str = Query(None),
    to_date: str = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Map VAT workings to UAE FTA Form 201 boxes."""
    today = date.today()
    _from = date.fromisoformat(from_date or f"{today.year}-04-01")
    _to = date.fromisoformat(to_date or today.isoformat())

    q = select(Voucher).where(
        Voucher.client_id == client_id,
        Voucher.status.in_(["approved", "synced_to_tally"]),
        Voucher.voucher_date >= _from,
        Voucher.voucher_date <= _to,
    )
    result = await db.execute(q)
    vouchers = result.scalars().all()

    # Invoice/credit-note types that generate VAT
    OUTPUT_TYPES = {"sales_invoice", "Sales Invoice", "Sales", "credit_note", "Credit Note"}
    INPUT_TYPES = {"purchase_invoice", "Purchase Invoice", "Purchase", "bank_charges_voucher"}
    CREDIT_NOTE_TYPES = {"credit_note", "Credit Note"}

    # Totals for Form 201 boxes
    box1a_sales = 0.0       # Taxable supplies (standard rated) - taxable amount
    box1b_output = 0.0      # Output VAT on box1a
    box4a_zero = 0.0        # Zero-rated supplies (export)
    box5_exempt = 0.0       # Exempt supplies
    box9a_purchases = 0.0   # Standard-rated expenses - taxable amount
    box9b_input = 0.0       # Recoverable input VAT
    box3a_credits = 0.0     # Adjustments / credit notes (output)
    box10a_credits = 0.0    # Adjustments / credit notes (input)

    for v in vouchers:
        entries = v.approved_entries or v.ledger_entries or []
        if not isinstance(entries, list):
            entries = []

        taxable_amount = float(v.amount or 0) - float(v.tax_amount or 0)
        vat_amount = float(v.tax_amount or 0)

        # Derive amounts from entries if available
        entry_output_vat = sum(float(e.get("amount") or 0) for e in entries if "output vat" in (e.get("ledger_name") or "").lower())
        entry_input_vat = sum(float(e.get("amount") or 0) for e in entries if "input vat" in (e.get("ledger_name") or "").lower())

        vtype = v.voucher_type or ""
        if vtype in OUTPUT_TYPES:
            if vtype in CREDIT_NOTE_TYPES:
                box3a_credits += taxable_amount
                box1b_output -= entry_output_vat or vat_amount
            else:
                box1a_sales += taxable_amount
                box1b_output += entry_output_vat or vat_amount
        elif vtype in INPUT_TYPES:
            box9a_purchases += taxable_amount
            box9b_input += entry_input_vat or vat_amount

    # Box 11 = output adjustments (from credit notes issued)
    # Box 12 = total output VAT due (box1b + box11 adjustments)
    box11_adjustments = -box3a_credits * 0.05 if box3a_credits > 0 else 0.0
    box12_total_output = box1b_output + box11_adjustments
    # Box 13 = input VAT recoverable adjustments
    box13_adjustments = 0.0
    # Box 14 = net VAT payable
    box14_net = box12_total_output - box9b_input - box13_adjustments

    return {
        "client_id": client_id,
        "from_date": str(_from),
        "to_date": str(_to),
        "period": f"{_from.strftime('%b %Y')} – {_to.strftime('%b %Y')}",
        "boxes": {
            "1a": round(box1a_sales, 2),
            "1b": round(box1b_output, 2),
            "2a": 0.0,
            "2b": 0.0,
            "3a": round(box3a_credits, 2),
            "3b": round(box3a_credits * 0.05, 2),
            "4a": round(box4a_zero, 2),
            "4b": 0.0,
            "5": round(box5_exempt, 2),
            "6": round(box1a_sales + box4a_zero + box5_exempt, 2),
            "7": round(box1b_output, 2),
            "8": 0.0,
            "9a": round(box9a_purchases, 2),
            "9b": round(box9b_input, 2),
            "10a": round(box10a_credits, 2),
            "10b": 0.0,
            "11": round(box11_adjustments, 2),
            "12": round(box12_total_output, 2),
            "13": round(box13_adjustments, 2),
            "14": round(box14_net, 2),
        },
        "labels": {
            "1a": "Standard rated supplies",
            "1b": "VAT on standard rated supplies",
            "2a": "Tax refunds provided to tourists",
            "2b": "VAT refunded to tourists",
            "3a": "Supplies subject to Reverse Charge",
            "3b": "VAT on Reverse Charge supplies",
            "4a": "Zero-rated supplies",
            "4b": "Exempt supplies",
            "5": "Goods imported into UAE",
            "6": "Total value of sales and all other outputs",
            "7": "Total output tax (incl. tax on imports)",
            "8": "Supplies subject to Reverse Charge (Purchases)",
            "9a": "Standard rated expenses",
            "9b": "Recoverable VAT on expenses",
            "10a": "Supplies subject to Reverse Charge",
            "10b": "VAT on Reverse Charge (Purchases)",
            "11": "Total value of purchases and all other inputs",
            "12": "Total input tax",
            "13": "Net VAT due (or refundable)",
            "14": "Net VAT payable to FTA",
        },
    }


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

    q = select(Voucher).where(
        Voucher.client_id == client_id,
        Voucher.status.in_(["approved", "synced_to_tally"]),
    )
    result = await db.execute(q)
    vouchers = result.scalars().all()

    AR_TYPES = {"sales_invoice", "Sales Invoice", "Sales"}
    AP_TYPES = {"purchase_invoice", "Purchase Invoice", "Purchase"}
    RECEIPT_TYPES = {"receipt", "Receipt", "our_receipt_voucher"}
    PAYMENT_TYPES = {"payment", "Payment", "our_payment_voucher", "cash_payment_voucher"}
    CREDIT_NOTE_TYPES = {"credit_note", "Credit Note"}

    # party -> {total_amount, paid_amount, oldest_date}
    ar: dict[str, dict] = {}
    ap: dict[str, dict] = {}

    for v in vouchers:
        party = (v.party_name or "Unknown").strip()
        amount = float(v.amount or 0)
        vtype = v.voucher_type or ""

        if vtype in AR_TYPES:
            if party not in ar:
                ar[party] = {"outstanding": 0.0, "oldest_date": v.voucher_date}
            ar[party]["outstanding"] += amount
            if v.voucher_date < ar[party]["oldest_date"]:
                ar[party]["oldest_date"] = v.voucher_date
        elif vtype in RECEIPT_TYPES:
            if party in ar:
                ar[party]["outstanding"] -= amount
        elif vtype in CREDIT_NOTE_TYPES:
            if party in ar:
                ar[party]["outstanding"] -= amount

        if vtype in AP_TYPES:
            if party not in ap:
                ap[party] = {"outstanding": 0.0, "oldest_date": v.voucher_date}
            ap[party]["outstanding"] += amount
            if v.voucher_date < ap[party]["oldest_date"]:
                ap[party]["oldest_date"] = v.voucher_date
        elif vtype in PAYMENT_TYPES:
            if party in ap:
                ap[party]["outstanding"] -= amount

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
        for party, data in ledger.items():
            outstanding = round(data["outstanding"], 2)
            if abs(outstanding) < 0.01:
                continue
            bucket = _age_bucket(data["oldest_date"])
            rows.append({
                "party": party,
                "outstanding": outstanding,
                "bucket": bucket,
                "days": (today - data["oldest_date"]).days,
                "oldest_invoice_date": str(data["oldest_date"]),
            })
        return sorted(rows, key=lambda r: -r["days"])

    ar_rows = _build_rows(ar)
    ap_rows = _build_rows(ap)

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