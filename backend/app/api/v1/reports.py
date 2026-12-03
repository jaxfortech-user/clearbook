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
    expected_output_vat: float | None = Query(None),
    expected_input_vat: float | None = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """VAT workings: sum Output VAT 5% and Input VAT 5% ledger lines from approved/synced vouchers."""
    today = date.today()
    _from = date.fromisoformat(from_date or f"{today.year}-04-01")
    _to = date.fromisoformat(to_date or today.isoformat())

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
async def get_stock_on_hand(
    client_id: str = Query(...),
    db: AsyncSession = Depends(get_db),
):
    """Aggregate posted purchase and sales stock items, including signed movements."""
    q = select(Voucher).where(
        Voucher.client_id == client_id,
        Voucher.status.in_(["synced_to_tally", "posted_to_tally"]),
        Voucher.tally_verified_at.is_not(None),
    )
    result = await db.execute(q)
    vouchers = result.scalars().all()

    from app.services.stock_valuation import calculate_stock
    stock = calculate_stock(vouchers)
    items_list = sorted(stock.values(), key=lambda x: -x["value"])
    total_value = sum(i["value"] for i in items_list)
    return {
        "client_id": client_id,
        "items": [{**i, "qty": round(i["qty"], 3), "value": round(i["value"], 2)} for i in items_list],
        "total_value": round(total_value, 2),
        "source": "clearbook_vouchers",
        "note": "Weighted-average cost from vouchers verified in Tally. Memo GRNs are excluded; negative stock and inventory adjustments need review.",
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
        Voucher.status.in_(["synced_to_tally", "posted_to_tally"]),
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
        Voucher.status.in_(["synced_to_tally", "posted_to_tally"]),
        Voucher.tally_verified_at.is_not(None),
    )
    result = await db.execute(q)
    vouchers = result.scalars().all()

    ar_types = {"sales_invoice", "sales invoice", "sales"}
    ap_types = {"purchase_invoice", "purchase invoice", "purchase"}
    ar_invoices: dict[tuple[str, str], dict] = {}
    ap_invoices: dict[tuple[str, str], dict] = {}
    invoice_refs: dict[tuple[str, str], tuple[dict, dict]] = {}

    for v in vouchers:
        vtype = (v.voucher_type or "").strip().lower()
        if vtype not in ar_types | ap_types or not v.voucher_date or v.voucher_date > today:
            continue
        party = (v.party_name or "Unknown").strip()
        ref = (v.bill_ref or v.voucher_number or v.id).strip()
        row = {"party": party, "reference": ref, "outstanding": float(v.amount or 0), "invoice_date": v.voucher_date}
        key = (party.casefold(), ref.upper())
        ledger = ar_invoices if vtype in ar_types else ap_invoices
        ledger[key] = row
        invoice_refs[key] = (row, ledger)

    for v in vouchers:
        if (v.voucher_type or "").strip().lower() not in {"receipt", "payment", "credit note", "credit_note"}:
            continue
        if v.voucher_date and v.voucher_date > today:
            continue
        party_key = (v.party_name or "").strip().casefold()
        for entry in (v.approved_entries or v.ledger_entries or []):
            if (v.voucher_type or "").strip().lower() in {"credit note", "credit_note"} and not entry.get("bill_ref") and str(entry.get("ledger_name") or "").strip().casefold() != party_key:
                continue
            ref = str(entry.get("bill_ref") or "").strip().upper()
            if not ref and (v.voucher_type or "").strip().lower() in {"credit note", "credit_note"}:
                ref = str(v.reference_invoice or v.bill_ref or "").strip().upper()
            key = (party_key, ref)
            target = invoice_refs.get(key)
            if not ref or not target:
                continue
            row, _ = target
            row["outstanding"] = max(0.0, row["outstanding"] - float(entry.get("amount") or 0))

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
            outstanding = round(data["outstanding"], 2)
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
    """Approximate balance sheet built from approved/synced vouchers."""
    today = date.fromisoformat(as_of_date) if as_of_date else date.today()

    q = select(Voucher).where(
        Voucher.client_id == client_id,
        Voucher.status.in_(["approved", "synced_to_tally"]),
        Voucher.voucher_date <= today,
    )
    result = await db.execute(q)
    vouchers = result.scalars().all()

    ledger_balances: dict[str, float] = {}
    for v in vouchers:
        entries = v.approved_entries or v.ledger_entries or []
        if not isinstance(entries, list):
            continue
        for e in entries:
            name = (e.get("ledger_name") or "").strip()
            amt = float(e.get("amount") or 0)
            if not name or amt == 0:
                continue
            is_debit = bool(e.get("is_debit"))
            ledger_balances[name] = ledger_balances.get(name, 0) + (amt if is_debit else -amt)

    ASSET_KEYWORDS = ["cash", "bank", "receivable", "stock", "inventory", "deposit", "prepaid", "asset", "equipment", "furniture", "vehicle", "land", "building", "investment"]
    LIABILITY_KEYWORDS = ["payable", "loan", "creditor", "overdraft", "liability", "vat payable", "tax payable", "accrued"]
    EQUITY_KEYWORDS = ["capital", "equity", "retained", "reserve", "profit", "drawings"]

    assets, liabilities, equity = {}, {}, {}

    def _classify(name: str, bal: float):
        nl = name.lower()
        if any(k in nl for k in ASSET_KEYWORDS):
            return "assets"
        if any(k in nl for k in LIABILITY_KEYWORDS):
            return "liabilities"
        if any(k in nl for k in EQUITY_KEYWORDS):
            return "equity"
        return "assets" if bal >= 0 else "liabilities"

    for name, bal in ledger_balances.items():
        cat = _classify(name, bal)
        if cat == "assets":
            assets[name] = round(bal, 2)
        elif cat == "liabilities":
            liabilities[name] = round(abs(bal), 2)
        else:
            equity[name] = round(abs(bal), 2)

    total_assets = round(sum(assets.values()), 2)
    total_liabilities = round(sum(liabilities.values()), 2)
    total_equity = round(sum(equity.values()), 2)

    return {
        "client_id": client_id,
        "as_of_date": str(today),
        "assets": [{"name": k, "amount": v} for k, v in sorted(assets.items())],
        "liabilities": [{"name": k, "amount": v} for k, v in sorted(liabilities.items())],
        "equity": [{"name": k, "amount": v} for k, v in sorted(equity.items())],
        "total_assets": total_assets,
        "total_liabilities": total_liabilities,
        "total_equity": total_equity,
        "total_liabilities_and_equity": round(total_liabilities + total_equity, 2),
        "balanced": abs(total_assets - (total_liabilities + total_equity)) < 1.0,
        "source": "clearbook_vouchers",
    }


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
        Voucher.status.in_(["approved", "synced_to_tally"]),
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
        Voucher.status.in_(["approved", "synced_to_tally"]),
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

    q = select(Voucher).where(
        Voucher.client_id == client_id,
        Voucher.party_name.ilike(f"%{party_name}%"),
        Voucher.status.in_(["approved", "synced_to_tally"]),
        Voucher.voucher_date >= _from,
        Voucher.voucher_date <= _to,
    ).order_by(Voucher.voucher_date)
    result = await db.execute(q)
    vouchers = result.scalars().all()

    DEBIT_TYPES = {"sales_invoice", "Sales Invoice", "Sales"}
    rows = []
    running_balance = 0.0

    for v in vouchers:
        amount = float(v.amount or 0)
        is_debit = v.voucher_type in DEBIT_TYPES
        if is_debit:
            running_balance += amount
        else:
            running_balance -= amount
        rows.append({
            "date": str(v.voucher_date),
            "voucher_id": v.id,
            "type": v.voucher_type,
            "ref": v.voucher_number or v.bill_ref or "—",
            "narration": (v.narration or "")[:100],
            "debit": round(amount, 2) if is_debit else 0.0,
            "credit": round(amount, 2) if not is_debit else 0.0,
            "balance": round(running_balance, 2),
        })

    return {
        "client_id": client_id,
        "party_name": party_name,
        "from_date": str(_from),
        "to_date": str(_to),
        "rows": rows,
        "closing_balance": round(running_balance, 2),
        "total_debit": round(sum(r["debit"] for r in rows), 2),
        "total_credit": round(sum(r["credit"] for r in rows), 2),
    }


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
        Voucher.status.in_(["approved", "synced_to_tally"]),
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

    q = select(Voucher).where(
        Voucher.client_id == client_id,
        Voucher.status.in_(["approved", "synced_to_tally"]),
        Voucher.voucher_date >= _from,
        Voucher.voucher_date <= _to,
    ).order_by(Voucher.voucher_date)
    result = await db.execute(q)
    vouchers = result.scalars().all()

    OPERATING_IN = {"receipt", "Receipt", "our_receipt_voucher", "bank_interest_received_voucher"}
    OPERATING_OUT = {"payment", "Payment", "our_payment_voucher", "cash_payment_voucher", "bank_charges_voucher"}
    SALES_TYPES = {"sales_invoice", "Sales Invoice", "Sales"}
    PURCHASE_TYPES = {"purchase_invoice", "Purchase Invoice", "Purchase"}

    operating_inflows, operating_outflows = [], []
    financing_inflows, financing_outflows = [], []

    for v in vouchers:
        amt = round(float(v.amount or 0), 2)
        label = v.party_name or v.narration or v.voucher_type or "—"
        label = label[:60]
        row = {"date": str(v.voucher_date), "ref": v.voucher_number or "—", "description": label, "amount": amt}
        vt = v.voucher_type or ""
        if vt in OPERATING_IN or vt in SALES_TYPES:
            operating_inflows.append(row)
        elif vt in OPERATING_OUT or vt in PURCHASE_TYPES:
            operating_outflows.append(row)

    total_op_in = round(sum(r["amount"] for r in operating_inflows), 2)
    total_op_out = round(sum(r["amount"] for r in operating_outflows), 2)
    net_operating = round(total_op_in - total_op_out, 2)

    return {
        "client_id": client_id,
        "from_date": str(_from),
        "to_date": str(_to),
        "operating": {
            "inflows": operating_inflows,
            "outflows": operating_outflows,
            "total_inflows": total_op_in,
            "total_outflows": total_op_out,
            "net": net_operating,
        },
        "investing": {"inflows": [], "outflows": [], "total_inflows": 0.0, "total_outflows": 0.0, "net": 0.0},
        "financing": {"inflows": financing_inflows, "outflows": financing_outflows, "total_inflows": 0.0, "total_outflows": 0.0, "net": 0.0},
        "net_change": net_operating,
        "source": "clearbook_vouchers",
        "note": "Approximate — based on voucher types; investing activities require manual journal classification",
    }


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
        Voucher.status.in_(["approved", "synced_to_tally"]),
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

    q = select(Voucher).where(
        Voucher.client_id == client_id,
        Voucher.status.in_(["approved", "synced_to_tally"]),
        Voucher.voucher_date <= today,
    ).order_by(Voucher.voucher_date)
    result = await db.execute(q)
    vouchers = result.scalars().all()

    SALES_TYPES = {"sales_invoice", "Sales Invoice", "Sales"}
    RECEIPT_TYPES = {"receipt", "Receipt", "our_receipt_voucher"}
    CREDIT_TYPES = {"credit_note", "Credit Note"}

    party_outstanding: dict[str, dict] = {}

    for v in vouchers:
        party = (v.party_name or "Unknown").strip()
        amt = float(v.amount or 0)
        vt = v.voucher_type or ""

        if vt in SALES_TYPES:
            if party not in party_outstanding:
                party_outstanding[party] = {"balance": 0.0, "oldest_date": v.voucher_date, "invoices": []}
            party_outstanding[party]["balance"] += amt
            party_outstanding[party]["invoices"].append({
                "date": str(v.voucher_date),
                "ref": v.voucher_number or v.bill_ref or "—",
                "amount": round(amt, 2),
            })
            if v.voucher_date < party_outstanding[party]["oldest_date"]:
                party_outstanding[party]["oldest_date"] = v.voucher_date
        elif vt in RECEIPT_TYPES and party in party_outstanding:
            party_outstanding[party]["balance"] -= amt
        elif vt in CREDIT_TYPES and party in party_outstanding:
            party_outstanding[party]["balance"] -= amt

    rows = []
    for party, data in party_outstanding.items():
        bal = round(data["balance"], 2)
        if bal < 0.01:
            continue
        days = (today - data["oldest_date"]).days
        rows.append({
            "party": party,
            "outstanding": bal,
            "days_overdue": days,
            "oldest_invoice_date": str(data["oldest_date"]),
            "invoice_count": len(data["invoices"]),
        })

    rows.sort(key=lambda r: -r["days_overdue"])

    return {
        "client_id": client_id,
        "as_of_date": str(today),
        "rows": rows,
        "total_outstanding": round(sum(r["outstanding"] for r in rows), 2),
        "count": len(rows),
    }
