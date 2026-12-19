"""Read-only projections. Financial values come exclusively from the verified company."""
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select

from app.models.voucher import Voucher
from app.services.financial_reports import dated_collection, group_ancestry, stock_summary_nodes
from app.services.linked_tally import TallyGateway, num, quantity, txt
from app.services.tally_report_data import tally_report_vouchers

INVENTORY = {"stock-summary", "stock-valuation", "inventory-analysis"}
CONTROLS = {"bank-statements", "tally-reconciliation", "vat-reconciliation", "accounting-exceptions", "month-end"}
JOURNALS = {"day-book", "invoice-audit", "stock-movement", "vat-dashboard"}


async def verified_gateway(client, start, end):
    gateway = TallyGateway(client, client.tally_company, start, end)
    company = await gateway.object("Company", gateway.company, ["Name", "GUID", "BooksFrom", "StartingFrom"])
    guid = txt(company, "GUID")
    if not guid or guid != (client.tally_setup or {}).get("company_guid"):
        raise ValueError("Verify the Tally company before reading reports.")
    return gateway, company


def stock_rows(nodes, view):
    rows = []
    for node in nodes:
        name = node.get("NAME") or txt(node, "NAME")
        if not name or node.find("CLOSINGVALUE") is None or node.find("CLOSINGBALANCE") is None:
            raise ValueError("Incomplete Tally stock balances. Check the stock masters and retry.")
        raw = txt(node, "CLOSINGBALANCE")
        qty = quantity(raw)[0] if raw else Decimal(0)
        # Tally exports inventory debit values as negative amounts.
        value = abs(num(txt(node, "CLOSINGVALUE") or "0"))
        if qty < 0:
            value = -value
        row = {"Item": name, "Group": txt(node, "PARENT"), "Unit": txt(node, "BASEUNITS")}
        if view == "stock-summary":
            opening = txt(node, "OPENINGBALANCE")
            row["Opening qty"] = quantity(opening)[0] if opening else None
            row["Net change"] = qty - row["Opening qty"] if opening else None
        if view == "stock-valuation":
            row["Basis"] = "Tally Stock Summary"
        row.update({"Closing qty": qty, "Unit value": round(value / qty, 4) if qty else None, "Value": value})
        rows.append(row)
    total = sum((r["Value"] for r in rows), Decimal(0))
    if view == "inventory-analysis":
        rows.sort(key=lambda r: r["Value"], reverse=True)
        for row in rows:
            row["Value share %"] = round(100 * row["Value"] / total, 2) if total else None
            row["Stock status"] = ("Negative" if row["Closing qty"] < 0 else
                                   "Check value" if bool(row["Closing qty"]) != bool(row["Value"]) else
                                   "In stock" if row["Closing qty"] else "Out of stock")
    return {"metrics": {"Items": len(rows), "Closing value (AED)": total}, "rows": rows}


async def inventory(client, start, end, view):
    gateway, _ = await verified_gateway(client, start if view == "stock-summary" else end, end)
    return stock_rows(await stock_summary_nodes(gateway), view)


def ledger_details(v):
    return [{"Ledger": e["ledger_name"], "Debit": e["amount"] if e["is_debit"] else None,
             "Credit": None if e["is_debit"] else e["amount"],
             "Bills": ", ".join(b["reference"] for b in e["bill_allocations"])} for e in v["entries"]]


def journal_rows(vouchers, view):
    rows = []
    for v in vouchers:
        common = {"Date": v["date"], "Type": v["type"], "No.": v["number"], "Party": v["party"]}
        if view == "stock-movement":
            for line in v["stock_lines"]:
                rows.append({**common, "Item": line["item"], "Actual qty": line["actual"],
                             "Billed qty": line["billed"], "Tally amount": line["amount"]})
            continue
        if view == "invoice-audit" and not (v["is_invoice"] or v["type"].casefold() in
                {"sales", "purchase", "sales invoice", "purchase invoice", "debit note", "credit note"}):
            continue
        refs = dict.fromkeys([v["reference"]] + [bill["reference"] for e in v["entries"]
                                               for bill in e["bill_allocations"]])
        row = {**common, "Reference": ", ".join(filter(None, refs)), "Narration": v["narration"]}
        if view == "invoice-audit":
            row.update({"VAT ledger amount": v["tax_amount"], "Party amount": abs(v["amount_signed"]),
                        "Tally ID": v["guid"] or v["master_id"], "_master": v["master_id"]})
        else:
            row.update({"Debit": v["debit_total"], "Credit": v["credit_total"]})
        row["_entries"] = ledger_details(v)
        row["_items"] = [{"Item": x["item"], "Actual": x["actual"], "Billed": x["billed"],
                          "Amount": x["amount"]} for x in v["stock_lines"]]
        rows.append(row)
    return rows


async def attach_workflow(rows, client, db):
    # Never join on an invoice number alone. It can repeat across years and types.
    ids = {i for r in rows for i in (r["Tally ID"], r["_master"]) if i}
    if not ids:
        return
    matches = defaultdict(list)
    for v in (await db.execute(select(Voucher).where(
        Voucher.tenant_id == client.tenant_id, Voucher.client_id == client.id,
        Voucher.tally_company == client.tally_company, Voucher.tally_voucher_id.in_(ids)
    ))).scalars():
        matches[(v.tally_voucher_id, v.voucher_date)].append(v)
    for row in rows:
        candidates = [v for i in {row["Tally ID"], row.pop("_master")} if i
                      for v in matches.get((i, row["Date"]), [])]
        row["Jaxfor workflow"] = "Unlinked"
        if len(candidates) == 1:
            v = candidates[0]
            row.update({"Jaxfor workflow": v.status, "_voucher": v.id, "_document": v.document_id})


def vat_dashboard(vouchers):
    totals = defaultdict(Decimal)
    rows = []
    for v in vouchers:
        for e in v["entries"]:
            name = e["ledger_name"].casefold()
            if "vat" not in name:
                continue
            side = "Input" if "input vat" in name else "Output" if "output vat" in name else "Other"
            amount = -e["signed"] if side == "Output" else e["signed"]
            totals[side] += amount
            rows.append({"Date": v["date"], "No.": v["number"], "Party": v["party"],
                         "Ledger": e["ledger_name"], "Side": side, "Movement": amount})
    return {"metrics": {"Output VAT": totals["Output"], "Input VAT": totals["Input"],
                        "Output less input": totals["Output"] - totals["Input"]}, "rows": rows}


async def ledger_balances(gateway, as_of, books, *, names=None):
    # At the start of books there is no preceding period to query.
    field = "OpeningBalance" if as_of < books else "ClosingBalance"
    point = TallyGateway(gateway.client, gateway.company, books, max(books, as_of))
    nodes = await dated_collection(point, "ControlBalances", "Ledger", ["Name", "Parent", field], names=names)
    balances = {}
    for node in nodes:
        name = node.get("NAME") or txt(node, "NAME")
        if not name or name in balances or node.find(field.upper()) is None:
            raise ValueError("Tally returned missing or ambiguous ledger balances.")
        balances[name] = (txt(node, "PARENT"), -num(txt(node, field.upper()) or "0"))
    if not balances:
        raise ValueError("Tally returned no ledger balances.")
    return balances


def reconcile(opening, closing, vouchers, view, banks, vat_names):
    activity = defaultdict(list)
    for v in vouchers:
        for e in v["entries"]:
            activity[e["ledger_name"]].append((v, e))
    rows, differences = [], 0
    for name in sorted(set(opening) | set(closing) | set(activity)):
        if view == "bank-statements" and name not in banks:
            continue
        if view == "vat-reconciliation" and name not in vat_names and "vat" not in name.casefold():
            continue
        before = opening.get(name, (None, None))[1]
        after = closing.get(name, (None, None))[1]
        entries = activity[name]
        debit = sum((e["amount"] for _, e in entries if e["is_debit"]), Decimal(0))
        credit = sum((e["amount"] for _, e in entries if not e["is_debit"]), Decimal(0))
        difference = None if before is None or after is None else round(after - before - debit + credit, 2)
        status = "Missing balance" if difference is None else "Difference" if difference else "Matched"
        if difference != 0:
            differences += 1
        elif view == "accounting-exceptions":
            continue
        details = []
        running = before
        for v, e in entries:
            if running is not None:
                running += e["signed"]
            details.append({"Date": v["date"], "Voucher": v["type"] + " " + v["number"],
                            "Party": v["party"], "Narration": v["narration"],
                            "Debit": e["amount"] if e["is_debit"] else None,
                            "Credit": None if e["is_debit"] else e["amount"], "Running": running})
        rows.append({"Ledger": name, "Opening": before, "Debit": debit, "Credit": credit, "Closing": after,
                     "Difference": difference, "Status": status, "_entries": details})
    metrics = {"Vouchers reviewed": len(vouchers), "Ledger exceptions": differences}
    if view in {"accounting-exceptions", "month-end", "tally-reconciliation"}:
        metrics["Opening imbalance"] = abs(sum(amount for _, amount in opening.values()))
        metrics["Closing imbalance"] = abs(sum(amount for _, amount in closing.values()))
    return {"metrics": metrics, "rows": rows}


async def bank_snapshots(gateway, books, start, end, account=None):
    """Discover bank masters cheaply, then read only those ledgers at each cutoff."""
    groups = {n.get("NAME") or txt(n, "NAME"): txt(n, "PARENT")
              for n in await gateway.collection("BankGroups", "Group", ["Name", "Parent"])}
    banks = {}
    for node in await gateway.collection("BankLedgers", "Ledger", ["Name", "Parent"]):
        parent = txt(node, "PARENT")
        if group_ancestry(parent, groups) & {"Bank Accounts", "Bank OD A/c", "Bank OCC A/c"}:
            name = node.get("NAME") or txt(node, "NAME")
            if not name or name in banks:
                raise ValueError("Tally returned a missing or duplicate bank ledger name.")
            banks[name] = parent
    if account is not None:
        banks = {name: parent for name, parent in banks.items() if name == account}
    if not banks:
        raise ValueError("No bank ledgers returned by Tally.")

    return await selected_snapshots(gateway, books, start, end, banks)


async def selected_snapshots(gateway, books, start, end, ledgers):
    """Read individual controls serially. Never retry with a full balance collection."""
    if not ledgers or start < books or end < start:
        raise ValueError("Check the selected ledgers and reporting dates.")

    async def snapshot(cutoff):
        field = "OpeningBalance" if cutoff < books else "ClosingBalance"
        point = TallyGateway(gateway.client, gateway.company, books, max(books, cutoff))
        balances = {}
        for name, parent in ledgers.items():
            ledger = await point.object("Ledger", name, ["Name", field])
            cells = ledger.findall(field.upper())
            if len(cells) != 1 or len(cells[0]):
                raise ValueError(f"Tally omitted or duplicated the balance for {name} at {cutoff}.")
            amount = num((cells[0].text or "").strip() or "0")
            if not amount.is_finite():
                raise ValueError(f"Invalid Tally balance for {name}.")
            balances[name] = (parent, -amount)
        return balances

    return await snapshot(start - timedelta(days=1)), await snapshot(end)


async def vat_snapshots(gateway, books, start, end, configured, *, exact=False):
    # Catalog metadata only. Keep explicitly mapped controls even when their
    # display names do not contain VAT. Never assume absent masters are zero.
    wanted = {name.strip().casefold() for name in configured}
    selected = {}
    for node in await gateway.collection("VATLedgerNames", "Ledger", ["Name", "Parent"]):
        name = (node.get("NAME") or txt(node, "NAME")).strip()
        key = name.casefold()
        if key not in wanted and (exact or "vat" not in key):
            continue
        if not key or key in selected:
            raise ValueError("Missing or ambiguous VAT ledger name.")
        selected[key] = (name, txt(node, "PARENT"))
    if not selected or wanted.difference(selected):
        raise ValueError("Check the VAT control ledger names in the selected Tally company.")
    return await selected_snapshots(gateway, books, start, end, dict(selected.values()))


async def controls(client, start, end, view, *, bank_account=None):
    gateway, company = await verified_gateway(client, start, end)
    raw = txt(company, "BOOKSFROM") or txt(company, "STARTINGFROM")
    if not raw:
        raise ValueError("Tally did not return the start of books.")
    books = datetime.strptime(raw, "%Y%m%d").date()
    if start < books:
        raise ValueError(f"Select a start date on or after {books}.")
    banks = set()
    vat_names = (client.tally_setup or {}).get("vat_control_ledgers") or []
    if view == "bank-statements":
        opening, closing = await bank_snapshots(gateway, books, start, end, bank_account)
        banks = set(opening)
    elif view == "vat-reconciliation":
        opening, closing = await vat_snapshots(gateway, books, start, end, vat_names)
        vat_names = set(opening)
    else:
        opening = await ledger_balances(gateway, start - timedelta(days=1), books)
        closing = await ledger_balances(gateway, end, books)
    vouchers = await tally_report_vouchers(client, start, end)
    report = reconcile(opening, closing, vouchers, view, banks, vat_names)
    if bank_account is not None:
        report["sources"] = vouchers
    return report


async def report_view(client, start: date, end: date, view, db):
    if start > end:
        raise ValueError("Choose an end date on or after the start date.")
    if view in INVENTORY:
        return await inventory(client, start, end, view)
    if view in CONTROLS:
        return await controls(client, start, end, view)
    if view not in JOURNALS:
        raise ValueError("Unknown report.")
    vouchers = await tally_report_vouchers(client, start, end, include_inventory=view != "vat-dashboard")
    if view == "vat-dashboard":
        return vat_dashboard(vouchers)
    rows = journal_rows(vouchers, view)
    if view == "invoice-audit":
        await attach_workflow(rows, client, db)
    metrics = {"Rows": len(rows)}
    if view == "day-book":
        metrics.update({"Debits": sum(v["debit_total"] for v in vouchers),
                        "Credits": sum(v["credit_total"] for v in vouchers)})
    return {"metrics": metrics, "rows": rows}
