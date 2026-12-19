"""Aggregate company-verified, read-only Tally exports for the trading dashboards."""
from collections import defaultdict
from calendar import monthrange
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.services.financial_reports import ledger_chart, snapshot
from app.services.linked_tally import TallyGateway, txt
from app.services.tally_report_data import report_voucher_window

ZERO = Decimal(0)
SIDES = {"sales": ("Sales Accounts", -1), "purchases": ("Purchase Accounts", 1)}
INVOICES = {
    "sales": "sales", "sales invoice": "sales",
    "purchase": "purchases", "purchase invoice": "purchases",
}


def _month_starts(start, end):
    month = start.replace(day=1)
    while month <= end:
        yield month.strftime("%Y-%m")
        if month.year == end.year and month.month == end.month:
            break
        month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)


def _rank(amounts):
    ranked = sorted(amounts.items(), key=lambda row: (-row[1], row[0].casefold()))
    return [{"name": name, "amount": float(amount)} for name, amount in ranked[:8]]


def _voucher_side(voucher, chart, group_amounts):
    kind = voucher["type"].strip().casefold()
    if kind in INVOICES:
        return INVOICES[kind]
    matches = [side for side, amount in group_amounts.items() if amount]
    if kind not in {"credit note", "debit note"}:
        return matches[0] if len(matches) == 1 and voucher["is_invoice"] and voucher["amount_signed"] else None
    if len(matches) == 1:
        return matches[0]
    party_groups = chart.get(voucher["party"].strip().casefold(), set())
    if "Sundry Debtors" in party_groups:
        return "sales"
    if "Sundry Creditors" in party_groups:
        return "purchases"
    return None


def trading_activity(vouchers, ledgers, start, end):
    chart = {row["name"].strip().casefold(): row["groups"] for row in ledgers}
    months = {month: {side: {"register": ZERO, "accounts": ZERO} for side in SIDES}
              for month in _month_starts(start, end)}
    parties = {side: defaultdict(Decimal) for side in SIDES}
    items = {side: defaultdict(Decimal) for side in SIDES}
    invoice_counts = dict.fromkeys(SIDES, 0)
    adjustments = dict.fromkeys(SIDES, 0)
    groups = dict.fromkeys(("Direct Incomes", "Indirect Incomes", "Direct Expenses", "Indirect Expenses"), ZERO)
    cash_in = cash_out = ZERO
    unclassified_notes = 0
    cash_groups = {"Bank Accounts", "Cash-in-Hand", "Bank OD A/c", "Bank OCC A/c"}
    for voucher in vouchers:
        month = months[voucher["date"].strftime("%Y-%m")]
        group_amounts = dict.fromkeys(SIDES, ZERO)
        cash_movement = ZERO
        for entry in voucher["entries"]:
            ancestry = chart.get(entry["ledger_name"].strip().casefold())
            if ancestry is None:
                raise ValueError(f"Tally ledger {entry['ledger_name']} is missing from the verified accounting groups")
            for side, (group, sign) in SIDES.items():
                if group in ancestry:
                    group_amounts[side] += entry["signed"] * sign
            for group in groups:
                if group in ancestry or (group.endswith("Incomes") and group[:-1] in ancestry):
                    groups[group] += entry["signed"] * (-1 if group.endswith("Incomes") else 1)
            if ancestry & cash_groups:
                cash_movement += entry["signed"]
        cash_in += max(ZERO, cash_movement)
        cash_out += max(ZERO, -cash_movement)
        for side, amount in group_amounts.items():
            month[side]["accounts"] += amount
        side = _voucher_side(voucher, chart, group_amounts)
        kind = voucher["type"].strip().casefold()
        if not side:
            unclassified_notes += kind in {"debit note", "credit note"}
            continue
        amount = -voucher["amount_signed"] * SIDES[side][1]
        month[side]["register"] += amount
        if kind not in {"credit note", "debit note"}:
            invoice_counts[side] += 1
        else:
            adjustments[side] += 1
        parties[side][voucher["party"] or "Unnamed party"] += amount
        for item in voucher["inventory_lines"]:
            items[side][item["name"]] += abs(item["amount"]) * (-1 if amount < 0 else 1)

    result = {}
    for side in SIDES:
        trend = [{"month": month, **{key: float(amount) for key, amount in values[side].items()}}
                 for month, values in months.items()]
        result[side] = {"trend": trend, "register": float(sum(row[side]["register"] for row in months.values())),
            "accounts": float(sum(row[side]["accounts"] for row in months.values())),
            "invoice_count": invoice_counts[side], "adjustments": adjustments[side],
            "parties": _rank(parties[side]), "items": _rank(items[side])}
    return {**result, "groups": {key: float(amount) for key, amount in groups.items()},
            "cash_flow": {"in": float(cash_in), "out": float(cash_out), "net": float(cash_in - cash_out)},
            "unclassified_notes": unclassified_notes}


async def dashboard_activity(client, start, end):
    gateway = TallyGateway(client, client.tally_company, start, end)
    company = await gateway.object("Company", client.tally_company, ["Name", "GUID"])
    guid = txt(company, "GUID")
    if not guid or guid != (client.tally_setup or {}).get("company_guid"):
        raise ValueError("The selected Tally company identity is not verified")
    ledgers = await ledger_chart(gateway)
    vouchers = []
    window_start = start
    while window_start <= end:
        window_end = min(end, window_start.replace(day=monthrange(window_start.year, window_start.month)[1]))
        vouchers.extend(await report_voucher_window(gateway, window_start, window_end, include_inventory=True))
        if window_end == end:
            break
        window_start = window_end + timedelta(days=1)
    return trading_activity(vouchers, ledgers, start, end)


def closing_position(data):
    balances = {group: ZERO for group in ("Bank Accounts", "Cash-in-Hand", "Sundry Debtors",
                                              "Sundry Creditors", "Current Assets", "Current Liabilities")}
    banks = {}
    for ledger in data["ledgers"]:
        ancestry = ledger["groups"]
        amount = ledger["balance"]
        for group in balances.keys() & ancestry:
            if group == "Current Assets" and ledger["category"] == "stock":
                continue
            balances[group] += -amount if group in {"Sundry Creditors", "Current Liabilities"} else amount
        if "Bank Accounts" in ancestry and amount:
            banks[ledger["name"]] = amount
    balances["Current Assets"] += data["stock"]
    return {
        "balances": {group: float(amount) for group, amount in balances.items()},
        "banks": _rank(banks),
        "stock": float(data["stock"]),
        "inventory": _rank({row["item_name"]: row["value"] for row in data["stock_rows"] if row["value"]}),
    }


async def dashboard_position(client, end):
    return closing_position(await snapshot(client, end, purpose="position"))


def dashboard_source(client, start, end):
    return {"source": "tally_live", "client_id": client.id, "tally_company": client.tally_company,
            "from_date": start, "to_date": end, "read_at": datetime.now(timezone.utc)}
