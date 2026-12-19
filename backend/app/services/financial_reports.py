"""Company-verified Tally ledger/stock snapshots, with explicit group classification."""
from datetime import date, datetime
from decimal import Decimal
from xml.sax.saxutils import escape
from app.services.linked_tally import TallyGateway, txt, num, xml_root
from app.core.tally_routing import route_tally_xml

ROOTS = {
    "Capital Account": "equity", "Reserves & Surplus": "equity",
    "Current Assets": "assets", "Fixed Assets": "assets", "Investments": "assets",
    "Current Liabilities": "liabilities", "Loans (Liability)": "liabilities",
    "Sales Accounts": "income", "Direct Incomes": "income", "Indirect Incomes": "income",
    "Direct Income": "income", "Indirect Income": "income",
    "Purchase Accounts": "purchases", "Direct Expenses": "expenses", "Indirect Expenses": "expenses",
    "Bank OD A/c":"liabilities", "Bank OCC A/c":"liabilities",
    "Bank Accounts": "assets", "Cash-in-Hand": "assets", "Sundry Debtors": "assets",
    "Sundry Creditors": "liabilities", "Stock-in-Hand": "stock",
    "Duties & Taxes": "tax", "Suspense A/c": "suspense",
}


def group_ancestry(parent, groups):
    ancestry = set()
    while parent and parent not in ancestry:
        ancestry.add(parent)
        parent = groups.get(parent)
    return ancestry


BALANCE_BATCH_SIZE = 16


def books_start(company):
    raw = txt(company, "BOOKSFROM") or txt(company, "STARTINGFROM")
    try:
        return datetime.strptime(raw, "%Y%m%d").date()
    except ValueError as exc:
        raise ValueError("Tally did not return a valid start of books.") from exc


async def dated_collection(gateway, label, kind, fields, *, names=None):
    """Calculate dated balances in small, independently checked exports.

    Filter on numeric master IDs only. Names can contain TDL operators and
    quotes. Never fall back to an unfiltered balance calculation on failure.
    """
    if kind not in {"Ledger", "StockItem"} or gateway.first > gateway.last:
        raise ValueError("Invalid report balance request.")
    catalog = await gateway.collection(f"Report{kind}IDs", kind, ["Name", "MasterID"])
    if not catalog and kind == "StockItem":
        return []
    selected = None if names is None else {name.strip().casefold() for name in names}
    ids, seen = {}, set()
    for node in catalog:
        if node.tag != kind.upper():
            raise ValueError("Unexpected object in Tally master list.")
        name = (node.get("NAME") or txt(node, "NAME")).strip().casefold()
        if selected is not None and name not in selected:
            continue
        key = txt(node, "MASTERID")
        if not name or name in seen or not key.isascii() or not key.isdecimal() or int(key) <= 0 or key in ids:
            raise ValueError("Missing or ambiguous Tally master identity.")
        ids[key] = name
        seen.add(name)
    if not ids or (selected is not None and seen != selected):
        raise ValueError("Tally did not return all requested masters.")
    result = []
    keys = list(ids)
    fetch = escape(",".join(["MasterID", *fields]))
    for pos in range(0, len(keys), BALANCE_BATCH_SIZE):
        batch = keys[pos:pos + BALANCE_BATCH_SIZE]
        condition = " OR ".join(f"($MasterID = {key})" for key in batch)
        xml = (f'<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST>'
            f'<TYPE>Collection</TYPE><ID>CB{label}</ID></HEADER><BODY><DESC><STATICVARIABLES>'
            f'<SVCURRENTCOMPANY>{escape(gateway.company)}</SVCURRENTCOMPANY>'
            f'<SVFROMDATE>{gateway.first:%Y%m%d}</SVFROMDATE><SVTODATE>{gateway.last:%Y%m%d}</SVTODATE>'
            f'<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES><TDL><TDLMESSAGE>'
            f'<COLLECTION NAME="CB{label}"><TYPE>{kind}</TYPE><FETCH>{fetch}</FETCH>'
            '<FILTER>CBReportIDs</FILTER></COLLECTION>'
            f'<SYSTEM TYPE="Formulae" NAME="CBReportIDs">{condition}</SYSTEM>'
            '</TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>')
        root = xml_root(await route_tally_xml(gateway.client, xml))
        pending = set(batch)
        for node in root.findall(f".//COLLECTION/{kind.upper()}"):
            key = txt(node, "MASTERID")
            name = (node.get("NAME") or txt(node, "NAME")).strip().casefold()
            if key not in pending or ids[key] != name:
                raise ValueError("Unexpected master in Tally balance export. Read the report again after checking the masters.")
            if any(node.find(field.upper()) is None for field in fields if field in {"OpeningBalance", "ClosingBalance", "OpeningValue"}):
                raise ValueError("Tally omitted a requested balance.")
            pending.remove(key)
            result.append(node)
        if pending:
            raise ValueError("Incomplete Tally balance export.")
    return result


def category(parent, groups):
    seen = set()
    while parent not in ROOTS:
        if not parent or parent in seen or parent not in groups:
            raise ValueError(f"Unclassified Tally ledger group: {parent or '(missing)'}")
        seen.add(parent)
        parent = groups[parent]
    return ROOTS[parent]


async def expense_ledger_names(client):
    """Read only Tally ledger/group masters needed to classify expenses.

    Expense analysis does not need dated balances or inventory valuation; a
    full financial snapshot is much heavier and can stall Tally unnecessarily.
    """
    if not client.tally_company:
        raise ValueError("Configure this company's Tally connection before loading expense analysis")
    gateway = TallyGateway(client, client.tally_company, date.today(), date.today())
    company = await gateway.object("Company", client.tally_company, ["Name", "GUID"])
    guid = txt(company, "GUID")
    if not guid or guid != (client.tally_setup or {}).get("company_guid"):
        raise ValueError("The selected Tally company identity is not verified")
    group_nodes = await gateway.collection("ExpenseAnalysisGroups", "Group", ["Name", "Parent"])
    groups = {n.get("NAME") or txt(n, "NAME"): txt(n, "PARENT") for n in group_nodes}
    ledger_nodes = await gateway.collection("ExpenseAnalysisLedgers", "Ledger", ["Name", "Parent"])

    def is_expense(parent):
        seen = set()
        while parent and parent not in ROOTS and parent not in seen:
            seen.add(parent)
            parent = groups.get(parent)
        return ROOTS.get(parent) == "expenses"

    return {
        (node.get("NAME") or txt(node, "NAME")).strip().casefold()
        for node in ledger_nodes
        if (node.get("NAME") or txt(node, "NAME")).strip() and is_expense(txt(node, "PARENT"))
    }


async def cash_flow_ledger_chart(client):
    """Read only ledger/group masters needed to classify cash-flow movements."""
    if not client.tally_company:
        raise ValueError("Configure this company's Tally connection before loading cash flow")
    gateway = TallyGateway(client, client.tally_company, date.today(), date.today())
    company = await gateway.object("Company", client.tally_company, ["Name", "GUID"])
    guid = txt(company, "GUID")
    if not guid or guid != (client.tally_setup or {}).get("company_guid"):
        raise ValueError("The selected Tally company identity is not verified")

    return await ledger_chart(gateway)


async def ledger_chart(gateway):
    """Read account groups using an already verified company gateway."""
    group_nodes = await gateway.collection("CashFlowGroups", "Group", ["Name", "Parent"])
    groups = {
        (node.get("NAME") or txt(node, "NAME")): txt(node, "PARENT")
        for node in group_nodes
        if (node.get("NAME") or txt(node, "NAME"))
    }
    if not groups:
        raise ValueError("Tally returned no account groups for cash-flow classification")

    ledger_nodes = await gateway.collection("CashFlowLedgers", "Ledger", ["Name", "Parent"])
    if not ledger_nodes:
        raise ValueError("Tally returned no ledger masters for cash-flow classification")

    ledgers = []
    for node in ledger_nodes:
        name = (node.get("NAME") or txt(node, "NAME")).strip()
        if not name:
            continue
        parent = txt(node, "PARENT")
        try:
            resolved = category(parent, groups)
        except ValueError:
            # Match snapshot behavior: omit accounts whose group ancestry cannot
            # be classified; a voucher using one will be reported as an exception.
            continue
        ancestry = group_ancestry(parent, groups)
        ledgers.append({
            "name": name,
            "parent": parent,
            "groups": ancestry,
            "category": resolved,
            "cash_account": bool(ancestry & {"Bank Accounts", "Cash-in-Hand", "Bank OD A/c", "Bank OCC A/c"}),
            "investing_account": bool(ancestry & {"Fixed Assets", "Investments"}),
        })
    return ledgers


async def stock_summary_nodes(gateway):
    """Use the native item-wise report. Computing ClosingValue over a StockItem
    master collection can keep Tally busy even after the caller disconnects.
    Only fetch static master metadata and reject grouped or partial answers.
    """
    import xml.etree.ElementTree as ET
    masters = await gateway.stock_collection("ReportItems", ["Name", "Parent", "BaseUnits"])
    if not masters:
        return []
    xml = (f'<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST>'
           f'<TYPE>Data</TYPE><ID>Stock Summary</ID></HEADER><BODY><DESC><STATICVARIABLES>'
           f'<SVCURRENTCOMPANY>{escape(gateway.company)}</SVCURRENTCOMPANY>'
           f'<SVFROMDATE TYPE="Date">{gateway.first:%d-%b-%Y}</SVFROMDATE>'
           f'<SVTODATE TYPE="Date">{gateway.last:%d-%b-%Y}</SVTODATE>'
           '<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT><ISITEMWISE>Yes</ISITEMWISE>'
           '<DSPSHOWALLACCOUNTS>Yes</DSPSHOWALLACCOUNTS><DSPSHOWOPENING>Yes</DSPSHOWOPENING>'
           '<DSPSHOWCL>Yes</DSPSHOWCL><DSPSHOWQTY>Yes</DSPSHOWQTY>'
           '</STATICVARIABLES></DESC></BODY></ENVELOPE>')
    root = xml_root(await route_tally_xml(gateway.client, xml))
    seen = set()
    name = None
    for node in root.iter():
        if node.tag in {"DSPACCNAME", "DSPSTKNAME"}:
            name = txt(node, "DSPDISPNAME") or (node.text or "").strip()
        if node.tag != "DSPSTKINFO":
            continue
        if name not in masters or name in seen:
            raise ValueError("Tally returned a grouped or ambiguous Stock Summary. Check the item-wise view.")
        seen.add(name)
        master = masters[name]
        closing = node.find(".//DSPCLQTY")
        amount = node.find(".//DSPCLAMTA")
        if amount is None:
            amount = node.find(".//DSPCLAMT")
        if closing is None or amount is None:
            raise ValueError("Tally Stock Summary omitted quantity or value. Check the report settings.")
        opening = node.find(".//DSPOPAMTA")
        if opening is None:
            opening = node.find(".//DSPOPAMT")
        for target, source in (("OPENINGVALUE", opening), ("CLOSINGBALANCE", closing), ("CLOSINGVALUE", amount),
                               ("OPENINGBALANCE", node.find(".//DSPOPQTY"))):
            if source is not None:
                ET.SubElement(master, target).text = (source.text or "").strip().replace("(-)", "-").strip()
        name = None
    if seen != masters.keys():
        raise ValueError("Incomplete Tally Stock Summary. Check that all items are visible before using these totals.")
    return list(masters.values())


async def verified_point(client, as_of):
    if not client.tally_company:
        raise ValueError("Configure this company's Tally connection first")
    gateway = TallyGateway(client, client.tally_company, as_of, as_of)
    company = await gateway.object("Company", client.tally_company, ["Name", "GUID", "StartingFrom", "BooksFrom"])
    guid = txt(company, "GUID")
    if not guid or guid != (client.tally_setup or {}).get("company_guid"):
        raise ValueError("Verify this company identity in company setup before producing financial reports")
    gateway.first = books_start(company)
    if as_of < gateway.first:
        raise ValueError("Select a date on or after the start of books.")
    return gateway, company


async def snapshot(client, as_of, *, purpose="close"):
    gateway, company = await verified_point(client, as_of)
    guid = txt(company, "GUID")
    if purpose not in {"inventory", "trial", "position", "close"}:
        raise ValueError("Unknown financial snapshot.")
    ledgers = [] if purpose == "inventory" else await financial_ledgers(gateway, position=purpose == "position")
    if purpose == "trial":
        # Trial balance only needs the original opening values, never closing stock.
        items = await dated_collection(gateway, "TrialOpenings", "StockItem", ["Name", "OpeningValue"])
        opening = Decimal(0)
        for item in items:
            raw = item.findtext("OPENINGVALUE")
            if raw is None:
                raise ValueError("Tally omitted an opening inventory value.")
            opening += abs(num(raw or "0"))
        return {"ledgers": ledgers, "company_guid": guid, "opening_stock": opening}
    if purpose in {"inventory", "position"}:
        # Only closing figures are displayed. Avoid a full history of movements.
        gateway.first = as_of
    return await inventory_snapshot(gateway, company, ledgers, require_opening=purpose == "close")


async def financial_ledgers(gateway, *, position=False):
    groups = {n.get("NAME") or txt(n,"NAME"): txt(n,"PARENT")
        for n in await gateway.collection("FinancialGroups", "Group", ["Name", "Parent"])}
    ledgers = []
    names = None
    if position:
        relevant = {"Current Assets", "Current Liabilities", "Bank Accounts", "Cash-in-Hand",
                    "Sundry Debtors", "Sundry Creditors", "Stock-in-Hand"}
        chart = await gateway.collection("PositionLedgers", "Ledger", ["Name", "Parent"])
        if not chart or not groups:
            raise ValueError("Tally omitted the closing position chart.")
        names = [node.get("NAME") or txt(node, "NAME") for node in chart
                 if group_ancestry(txt(node, "PARENT"), groups) & relevant]
        if not names:
            raise ValueError("Tally returned no current accounts for the closing position.")
    for node in await dated_collection(gateway, "FinancialLedgers", "Ledger",
                                       ["Name", "Parent", "ClosingBalance"], names=names):
        raw = node.findtext("CLOSINGBALANCE")
        if raw is None:
            raise ValueError("Tally ledger export omitted a closing balance")
        balance = -num(raw or "0")  # Tally negative is debit; internal positive is debit.
        parent = txt(node, "PARENT")
        if balance or parent in ROOTS or parent in groups:
            # Even zero-balance bank/cash accounts are needed for movement reports.
            try: resolved = category(parent,groups)
            except ValueError:
                if balance: raise
                continue
            ancestry = group_ancestry(parent, groups)
            ledgers.append({"name": node.get("NAME") or txt(node,"NAME"), "parent": parent,
                "category": resolved, "balance": balance, "groups": ancestry,
                "bank_account": bool(ancestry & {"Bank Accounts","Bank OD A/c","Bank OCC A/c"}),
                "cash_account": bool(ancestry & {"Bank Accounts","Cash-in-Hand","Bank OD A/c","Bank OCC A/c"}),
                "investing_account": bool(ancestry & {"Fixed Assets","Investments"})})
    return ledgers


async def inventory_snapshot(gateway, company, ledgers, *, require_opening):
    client, guid = gateway.client, txt(company, "GUID")
    stock_rows = []
    opening_stock = Decimal(0)
    for node in await stock_summary_nodes(gateway):
        from app.services.linked_tally import quantity
        raw = node.findtext("CLOSINGVALUE")
        if raw is None:
            raise ValueError("Tally stock export omitted valuation; financial statements cannot be finalised")
        opening = node.findtext("OPENINGVALUE")
        if require_opening and opening is None:
            raise ValueError("Tally stock export omitted opening valuation")
        opening_stock += abs(num(opening or "0"))
        qty = quantity(txt(node,"CLOSINGBALANCE"))[0] if txt(node,"CLOSINGBALANCE") else Decimal(0)
        if qty < 0 or (qty == 0 and num(raw or "0") != 0):
            raise ValueError("Resolve negative stock or inconsistent stock valuation before final reporting")
        stock_rows.append({"item_name": node.get("NAME") or txt(node,"NAME"), "unit": txt(node,"BASEUNITS"),
            "qty": float(qty), "value": float(abs(num(raw or "0")))})
    stock = sum((Decimal(str(r["value"])) for r in stock_rows), Decimal(0))
    manual_stock = sum((r["balance"] for r in ledgers if r["category"] == "stock"), Decimal(0))
    if manual_stock and abs(manual_stock-stock) > Decimal("0.01"):
        raise ValueError("Stock-in-hand ledger and Tally inventory valuation disagree. Review the accounting stock policy")
    return {"company_guid": guid, "books_begin":txt(company,"BOOKSFROM"), "vat_control_ledgers":(client.tally_setup or {}).get("vat_control_ledgers",[]), "ledgers": ledgers, "stock": stock, "stock_rows": stock_rows, "opening_stock": opening_stock}


def balance_sheet(data):
    result = {"assets": [], "liabilities": [], "equity": []}
    profit = Decimal(0)
    vat_net = Decimal(0)
    for row in data["ledgers"]:
        cat, amount = row["category"], row["balance"]
        if not amount:
            continue
        if cat in ("income", "purchases", "expenses"):
            profit -= amount
            continue
        if cat == "stock":
            continue
        if cat == "suspense":
            raise ValueError("A suspense balance must be resolved before a final balance sheet")
        if cat == "tax":
            if row["name"] in data.get("vat_control_ledgers",[]):
                vat_net += amount
                continue
            cat = "assets" if amount >= 0 else "liabilities"
        result[cat].append({"name": row["name"], "amount": float(amount if cat == "assets" else -amount)})
    if vat_net:
        target = "assets" if vat_net > 0 else "liabilities"
        result[target].append({"name":"VAT control balance (net)","amount":float(abs(vat_net))})
    # Explicit purchases/opening/closing stock bridge; never use a balancing plug.
    if data["stock"]:
        result["assets"].append({"name": "Closing inventory", "amount": float(data["stock"])})
    profit += data["stock"] - data["opening_stock"]
    result["equity"].append({"name": "Current earnings", "amount": float(profit)})
    for key in ("assets", "liabilities", "equity"):
        result[f"total_{key}"] = round(sum(r["amount"] for r in result[key]), 2)
    result["total_liabilities_and_equity"] = round(result["total_liabilities"]+result["total_equity"],2)
    result["balanced"] = abs(result["total_assets"]-result["total_liabilities_and_equity"]) <= .01
    return result
