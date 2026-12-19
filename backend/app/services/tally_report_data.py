"""Read report transactions directly from the configured Tally company.

Clearbook stores review and workflow state, but report transaction facts must be
read back from Tally. These helpers deliberately fail closed when the selected
company cannot be verified or Tally does not return the requested collection.
"""
from datetime import date, datetime, timedelta
from calendar import monthrange
from decimal import Decimal

from app.services.linked_tally import TallyGateway, active, txt, num


DASHBOARD_VOUCHER_FIELDS = (
    "Date,GUID,MasterID,VoucherTypeName,VoucherNumber,PartyLedgerName,IsCancelled,IsOptional,IsInvoice,"
    "LedgerEntries.LedgerName,LedgerEntries.Amount,AllLedgerEntries.LedgerName,AllLedgerEntries.Amount,"
    "AllInventoryEntries.StockItemName,AllInventoryEntries.Amount,"
    "AllInventoryEntries.AccountingAllocations.LedgerName,AllInventoryEntries.AccountingAllocations.Amount,"
    "InventoryEntries.StockItemName,InventoryEntries.Amount"
)


REPORT_VOUCHER_FIELDS = (
    DASHBOARD_VOUCHER_FIELDS + ",Reference,Narration,"
    "AllLedgerEntries.BillAllocations.Name,AllLedgerEntries.BillAllocations.BillType,"
    "AllLedgerEntries.BillAllocations.Amount,LedgerEntries.BillAllocations.Name,"
    "LedgerEntries.BillAllocations.BillType,LedgerEntries.BillAllocations.Amount"
)
DETAIL_FIELDS = REPORT_VOUCHER_FIELDS + (
    ",AllInventoryEntries.ActualQty,InventoryEntries.ActualQty,"
    "AllInventoryEntries.BilledQty,InventoryEntries.BilledQty"
)


def _ledger_nodes(voucher):
    """Return one accounting view, avoiding Tally's duplicate projection rows."""
    direct = voucher.findall("LEDGERENTRIES.LIST")
    projection = voucher.findall("ALLLEDGERENTRIES.LIST")
    populated = lambda row: bool(txt(row, "LEDGERNAME") or txt(row, "AMOUNT"))
    if any(populated(row) for row in direct):
        rows = list(direct) + list(voucher.findall("ALLINVENTORYENTRIES.LIST/ACCOUNTINGALLOCATIONS.LIST"))
    else:
        rows = [row for row in projection if populated(row)]
        projected_names = {txt(row, "LEDGERNAME").casefold() for row in rows}
        for allocation in voucher.findall("ALLINVENTORYENTRIES.LIST/ACCOUNTINGALLOCATIONS.LIST"):
            name = txt(allocation, "LEDGERNAME").casefold()
            if populated(allocation) and name not in projected_names:
                rows.append(allocation)
                projected_names.add(name)
    result = []
    for row in rows:
        name, raw = txt(row, "LEDGERNAME"), txt(row, "AMOUNT")
        if not name and not raw:
            continue
        if not name or not raw:
            raise ValueError("Tally returned an incomplete ledger row; this report cannot be calculated safely")
        tally_amount = num(raw)
        result.append({
            "ledger_name": name,
            "amount": abs(tally_amount),
            # Tally exports debit balances as negative amounts.
            "is_debit": tally_amount < 0,
            "signed": abs(tally_amount) if tally_amount < 0 else -abs(tally_amount),
            "bill_allocations": [
                    {"reference": txt(bill, "NAME"), "type": txt(bill, "BILLTYPE"),
                 "amount": num(txt(bill, "AMOUNT")),
                 "signed": abs(num(txt(bill, "AMOUNT"))) if num(txt(bill, "AMOUNT")) < 0 else -abs(num(txt(bill, "AMOUNT")))}
                for bill in row.findall("BILLALLOCATIONS.LIST")
                if txt(bill, "NAME") and txt(bill, "AMOUNT")
            ],
        })
    return result


def _voucher_row(node, include_inventory=False):
    raw_date = txt(node, "DATE")
    try:
        voucher_date = datetime.strptime(raw_date, "%Y%m%d").date()
    except ValueError as exc:
        raise ValueError("Tally returned a voucher with an invalid date") from exc
    entries = _ledger_nodes(node)
    debit_total = sum((entry["amount"] for entry in entries if entry["is_debit"]), Decimal(0))
    credit_total = sum((entry["amount"] for entry in entries if not entry["is_debit"]), Decimal(0))
    if abs(debit_total-credit_total) > Decimal("0.01"):
        raise ValueError("Tally returned an unbalanced voucher; reports cannot use its partial ledger rows")
    party_amount = sum((entry["signed"] for entry in entries
                        if entry["ledger_name"].strip().casefold()==txt(node,"PARTYLEDGERNAME").strip().casefold()), Decimal(0))
    voucher_type=txt(node,"VOUCHERTYPENAME").casefold()
    if voucher_type in {"sales", "sales invoice", "purchase", "purchase invoice", "credit note", "debit note"} and not party_amount:
        raise ValueError("Tally did not return the party ledger amount for an invoice voucher")
    row = {
        "id": txt(node, "GUID") or txt(node, "MASTERID") or txt(node, "VOUCHERNUMBER"),
        "master_id": txt(node, "MASTERID"),
        "guid": txt(node, "GUID"),
        "date": voucher_date,
        "type": txt(node, "VOUCHERTYPENAME"),
        "number": txt(node, "VOUCHERNUMBER"),
        "reference": txt(node, "REFERENCE"),
        "party": txt(node, "PARTYLEDGERNAME"),
        "narration": txt(node, "NARRATION"),
        "entries": entries,
        "debit_total": debit_total,
        "credit_total": credit_total,
        "amount_signed": party_amount,
        "amount": abs(party_amount) if party_amount else max(debit_total, credit_total),
        "tax_amount": sum((entry["amount"] for entry in entries
                           if "vat" in entry["ledger_name"].casefold()), Decimal(0)),
        # Signed VAT entry lets sales analysis remove output VAT from the
        # customer control amount while preserving credit-note reversals.
        "tax_signed": sum((entry["signed"] for entry in entries
                           if "vat" in entry["ledger_name"].casefold()), Decimal(0)),
    }
    if include_inventory:
        row["is_invoice"] = txt(node, "ISINVOICE").casefold() == "yes"
        lines = node.findall("ALLINVENTORYENTRIES.LIST") or node.findall("INVENTORYENTRIES.LIST")
        row["inventory_lines"] = [
            {"name": txt(line, "STOCKITEMNAME"), "amount": num(line.findtext("AMOUNT"))}
            for line in lines if txt(line, "STOCKITEMNAME") and line.findtext("AMOUNT", "").strip()
        ]
        row["stock_lines"] = [
            {"item": txt(line, "STOCKITEMNAME"), "actual": txt(line, "ACTUALQTY"),
             "billed": txt(line, "BILLEDQTY"), "amount": num(txt(line, "AMOUNT")) if txt(line, "AMOUNT") else None}
            for line in lines if txt(line, "STOCKITEMNAME")
        ]
    return row


def tally_control_movements(vouchers, input_ledger: str, output_ledger: str) -> dict[str, Decimal]:
    """Calculate period VAT control movements from the exported voucher lines.

    Tally's Ledger Object ClosingBalance export is not consistently date-scoped
    by SVFROMDATE/SVTODATE. Sum the already date-filtered voucher rows instead.
    ``signed`` is debit-positive; input VAT is normally debit-positive and
    output VAT is normally credit-positive, so normalize both roles to positive
    tax movements.
    """
    names = {
        "input": (input_ledger or "").strip().casefold(),
        "output": (output_ledger or "").strip().casefold(),
    }
    movements = {"input": Decimal(0), "output": Decimal(0)}
    for voucher in vouchers:
        for entry in voucher.get("entries", []):
            ledger = str(entry.get("ledger_name") or "").strip().casefold()
            role = next((key for key, name in names.items() if name and ledger == name), None)
            if role is None:
                continue
            signed = Decimal(str(entry.get("signed", 0)))
            movements[role] += signed if role == "input" else -signed
    return movements


async def tally_report_vouchers(client, start: date, end: date, *, include_inventory=False) -> list[dict]:
    """Export active voucher rows from Tally for the selected period."""
    if not client.tally_company:
        raise ValueError("Configure this company's Tally connection before loading reports")
    if start > end:
        raise ValueError("Choose an end date on or after the start date.")
    from app.core.tally_routing import report_session
    async with report_session(client):
        return await _read_windows(client, start, end, include_inventory)


async def _read_windows(client, start, end, include_inventory):
    gateway = TallyGateway(client, client.tally_company, end, end)
    company = await gateway.object("Company", client.tally_company, ["Name", "GUID", "BooksFrom", "StartingFrom"])
    guid = txt(company, "GUID")
    configured_guid = (client.tally_setup or {}).get("company_guid")
    if not guid or guid != configured_guid:
        raise ValueError("The selected Tally company identity is not verified")
    query_start = start
    raw_begin = txt(company, "BOOKSFROM") or txt(company, "STARTINGFROM")
    if start.year <= 1900 or raw_begin:
        try:
            query_start = max(start, datetime.strptime(raw_begin, "%Y%m%d").date())
        except ValueError as exc:
            raise ValueError("Tally did not return the books start date. Cannot safely read outstanding bills.") from exc
    rows = []
    while query_start <= end:
        last = min(end, query_start.replace(day=monthrange(query_start.year, query_start.month)[1]))
        rows.extend(await report_voucher_window(gateway, query_start, last, include_inventory=include_inventory,
                                                detail=include_inventory))
        if last == end:
            break
        query_start = last + timedelta(days=1)
    return rows


async def report_voucher_window(gateway, start, end, *, include_inventory=False, detail=False):
    """Read and validate a voucher window from an already verified company."""
    fields = DETAIL_FIELDS if detail else DASHBOARD_VOUCHER_FIELDS if include_inventory else REPORT_VOUCHER_FIELDS
    nodes = await gateway._vouchers(start, end, fields)
    # Tally's collection FILTER is an optimization, not the final authority for
    # the requested period. Some Tally exports include rows outside the static
    # date variables; enforce the user-selected interval against each voucher
    # date before any report consumes the data.
    rows = [
        row for node in nodes if active(node)
        for row in [_voucher_row(node, include_inventory=include_inventory)]
        if start <= row["date"] <= end
    ]
    return sorted(rows, key=lambda row: (row["date"], row["number"], row["id"]))


def tally_bill_rows(vouchers, as_of: date) -> list[dict]:
    """Reconstruct open bills from Tally's invoice and bill-allocation rows."""
    bills = {}
    for voucher in vouchers:
        kind = voucher["type"].casefold()
        if kind in ("sales", "sales invoice", "sales_invoice", "purchase", "purchase invoice", "purchase_invoice"):
            side = "ar" if kind.startswith("sales") else "ap"
            for entry in voucher["entries"]:
                if entry["ledger_name"].strip().casefold() != voucher["party"].strip().casefold():
                    continue
                for allocation in entry["bill_allocations"]:
                    if allocation["type"].casefold() not in ("new ref", "new reference"):
                        continue
                    key = (voucher["party"].strip().casefold(), allocation["reference"].upper())
                    if key in bills:
                        raise ValueError(f"Tally returned duplicate bill reference {allocation['reference']}")
                    signed = allocation["signed"]
                    outstanding = signed if side == "ar" else -signed
                    bills[key] = {"party": voucher["party"], "reference": allocation["reference"],
                        "invoice_date": voucher["date"], "outstanding": outstanding,
                        "side": side, "source": "tally"}
        else:
            for entry in voucher["entries"]:
                party = entry["ledger_name"].strip().casefold()
                for allocation in entry["bill_allocations"]:
                    key = (party, allocation["reference"].upper())
                    bill = bills.get(key)
                    if not bill or allocation["type"].casefold() not in ("agst ref", "against ref"):
                        continue
                    signed = allocation["signed"]
                    bill["outstanding"] += signed if bill["side"] == "ar" else -signed
    return [bill for bill in bills.values() if bill["invoice_date"] <= as_of]
