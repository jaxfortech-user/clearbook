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


def books_start(company):
    raw = txt(company, "BOOKSFROM") or txt(company, "STARTINGFROM")
    try:
        return datetime.strptime(raw, "%Y%m%d").date()
    except ValueError as exc:
        raise ValueError("Tally did not return a valid start of books.") from exc


def _key(name):
    return " ".join(name.split()).casefold()


async def balance_catalog(gateway):
    """Only static identities and parents. Never calculate balances in a collection."""
    groups = {}
    for node in await gateway.collection("FinancialGroups", "Group", ["Name", "Parent"]):
        name = node.get("NAME") or txt(node, "NAME")
        if not _key(name) or name in groups:
            raise ValueError("Missing or ambiguous Tally account group.")
        groups[name] = txt(node, "PARENT")
    ledgers = {}
    for node in await gateway.collection("ReportLedgers", "Ledger", ["Name", "Parent"]):
        name = node.get("NAME") or txt(node, "NAME")
        key = _key(name)
        if not key or key in ledgers or not txt(node, "PARENT"):
            raise ValueError("Missing or ambiguous Tally ledger identity.")
        ledgers[key] = (name, txt(node, "PARENT"))
    if not groups or not ledgers:
        raise ValueError("Tally did not return the account chart.")
    return groups, ledgers


async def _expand_collapsed_groups(gateway, cutoff, catalog, totals, balances):
    """Only expand a fully collapsed leaf group with independent control totals."""
    groups, ledgers = catalog
    parents = {_key(parent) for parent in groups.values()}
    missing = {}
    for key, (name, parent) in ledgers.items():
        if key not in balances:
            missing.setdefault(_key(parent), []).append((key, name))
    visible = {_key(ledgers[key][1]) for key in balances}
    if any(group not in totals or group in parents or group in visible for group in missing):
        raise ValueError("Tally omitted ledger balances without a complete group total.")
    point = TallyGateway(gateway.client, gateway.company, gateway.first, cutoff)
    for group, members in missing.items():
        debit = credit = Decimal(0)
        for key, name in members:
            node = await point.object("Ledger", name, ["Name", "Parent", "ClosingBalance"])
            cells = node.findall("CLOSINGBALANCE")
            if len(cells) != 1 or len(cells[0]) or _key(txt(node, "PARENT")) != group:
                raise ValueError("Tally omitted a ledger balance or its group changed during the read.")
            amount = -num((cells[0].text or "").strip() or "0")
            if not amount.is_finite():
                raise ValueError("Invalid closing balance in Tally.")
            balances[key] = amount
            debit += max(amount, 0)
            credit += max(-amount, 0)
        if (debit, credit) != totals[group]:
            raise ValueError(f"Ledger balances do not match the detailed Trial Balance for {group} on {cutoff}.")


async def ledger_point(gateway, catalog, cutoff):
    """Read independent ledger totals from the built-in detailed Trial Balance."""
    from app.services.native_trial_balance import _closing

    groups, ledgers = catalog
    group_keys = {_key(name) for name in groups}
    if group_keys.intersection(ledgers):
        raise ValueError("A Tally ledger and group share a name. Cannot distinguish their balances.")
    balances = {}
    if cutoff < gateway.first:
        # Before trading begins only original book openings are meaningful.
        nodes = await gateway.collection("BookOpenings", "Ledger", ["Name", "OpeningBalance"])
        for node in nodes:
            key = _key(node.get("NAME") or txt(node, "NAME"))
            cells = node.findall("OPENINGBALANCE")
            if key not in ledgers or key in balances or len(cells) != 1 or len(cells[0]):
                raise ValueError("Incomplete or ambiguous opening ledger balance.")
            balances[key] = -num((cells[0].text or "").strip() or "0")
    else:
        xml = (
            '<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST>'
            '<TYPE>Data</TYPE><ID>Trial Balance</ID></HEADER><BODY><DESC><STATICVARIABLES>'
            f'<SVCURRENTCOMPANY>{escape(gateway.company)}</SVCURRENTCOMPANY>'
            f'<SVFROMDATE TYPE="Date">{gateway.first:%d-%b-%Y}</SVFROMDATE>'
            f'<SVTODATE TYPE="Date">{cutoff:%d-%b-%Y}</SVTODATE>'
            '<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT><EXPLODEFLAG>Yes</EXPLODEFLAG>'
            '<DSPSHOWALLACCOUNTS>Yes</DSPSHOWALLACCOUNTS>'
            '</STATICVARIABLES></DESC></BODY></ENVELOPE>'
        )
        root = xml_root(await route_tally_xml(gateway.client, xml))
        if root.tag != "ENVELOPE" or root.findtext(".//STATUS") == "0":
            raise ValueError("Tally did not return a valid detailed Trial Balance.")
        key = None
        totals = {}
        seen = set()
        for node in root.iter():
            if node.tag == "DSPACCNAME":
                if key is not None or len(node.findall("DSPDISPNAME")) != 1:
                    raise ValueError("Missing detailed Trial Balance amount.")
                key = _key(txt(node, "DSPDISPNAME"))
            elif node.tag == "DSPACCINFO":
                if not key or key in seen:
                    raise ValueError("Ambiguous detailed Trial Balance row.")
                seen.add(key)
                debit = _closing(node, "DR") or Decimal(0)
                credit = _closing(node, "CR") or Decimal(0)
                if key in ledgers:
                    balances[key] = debit - credit
                elif key in group_keys:
                    totals[key] = (debit, credit)
                elif key not in {"opening stock", "sales bills to make", "purchase bills to come"} or debit or credit:
                    raise ValueError(f"Unmapped detailed Trial Balance row '{key[:80]}'. Check the company chart.")
                key = None
        if key is not None:
            raise ValueError("Incomplete detailed Trial Balance row.")
        await _expand_collapsed_groups(gateway, cutoff, catalog, totals, balances)
    if balances.keys() != ledgers.keys() or any(not v.is_finite() for v in balances.values()):
        raise ValueError("Tally omitted ledger balances. Check the detailed Trial Balance with all accounts visible.")
    return {name: (parent, balances[key]) for key, (name, parent) in ledgers.items()}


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
    if purpose not in {"inventory", "position", "close"}:
        raise ValueError("Unknown financial snapshot.")
    ledgers = [] if purpose == "inventory" else await financial_ledgers(gateway, position=purpose == "position")
    if purpose in {"inventory", "position"}:
        # Only closing figures are displayed. Avoid a full history of movements.
        gateway.first = as_of
    return await inventory_snapshot(gateway, company, ledgers, require_opening=purpose == "close")


async def financial_ledgers(gateway, *, position=False):
    catalog = await balance_catalog(gateway)
    groups, _ = catalog
    ledgers = []
    relevant = {"Current Assets", "Current Liabilities", "Bank Accounts", "Cash-in-Hand",
                "Sundry Debtors", "Sundry Creditors", "Stock-in-Hand"}
    balances = await ledger_point(gateway, catalog, gateway.last)
    for name, (parent, balance) in balances.items():
        if position and not group_ancestry(parent, groups) & relevant:
            continue
        if balance or parent in ROOTS or parent in groups:
            # Even zero-balance bank/cash accounts are needed for movement reports.
            try: resolved = category(parent,groups)
            except ValueError:
                if balance: raise
                continue
            ancestry = group_ancestry(parent, groups)
            ledgers.append({"name": name, "parent": parent,
                "category": resolved, "balance": balance, "groups": ancestry,
                "bank_account": bool(ancestry & {"Bank Accounts","Bank OD A/c","Bank OCC A/c"}),
                "cash_account": bool(ancestry & {"Bank Accounts","Cash-in-Hand","Bank OD A/c","Bank OCC A/c"}),
                "investing_account": bool(ancestry & {"Fixed Assets","Investments"})})
    if position and not ledgers:
        raise ValueError("Tally returned no current accounts for the closing position.")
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
