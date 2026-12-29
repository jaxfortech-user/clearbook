"""Match clear service descriptions to one existing company expense account."""
import re
from datetime import date
from fastapi import HTTPException
from sqlalchemy import select
from app.models.ledger import Ledger
from app.services.line_classification import line_kind, SERVICE_UNITS
from app.services.linked_tally import TallyGateway, txt, inventory_key

SERVICE_ACCOUNTS = {
    "freight": ("Freight & Delivery Expenses", "Indirect Expenses"),
    "repairs": ("Repairs & Maintenance", "Indirect Expenses"),
    "courier": ("Courier Charges", "Indirect Expenses"),
    "rent": ("Rent Expense", "Indirect Expenses"),
    "utilities": ("Utilities Expense", "Indirect Expenses"),
    "labour": ("Service Charges", "Indirect Expenses"),
    "telecom": ("Telephone & Internet Expense", "Indirect Expenses"),
    "insurance": ("Insurance Expense", "Indirect Expenses"),
    "professional": ("Professional Fees", "Indirect Expenses"),
    "advertising": ("Advertising Expense", "Indirect Expenses"),
}

# Only explicit non-stock lines qualify. A seller of office equipment may
# also buy the same goods for resale, so a product name alone is insufficient.
NONSTOCK_ACCOUNTS = {
    "office equipment": ("Office Equipment", "Fixed Assets"),
    "warehouse rent": ("Warehouse Rent", "Indirect Expenses"),
    "advertising expense": ("Advertising Expense", "Indirect Expenses"),
}


SERVICE_INCOME = ("Service Revenue", "Sales Accounts")
INCOME_GROUPS = {"sales accounts", "direct incomes", "indirect incomes"}


def is_service_income(name):
    """A ledger name that says it holds service income. The caller checks its group."""
    label = str(name or "").casefold()
    return bool(re.search(r"\b(?:services?|labou?r|consult(?:ing|ancy|ation)|professional)\b", label)
                and not re.search(r"\b(?:returns?|discounts?|deferred|unearned|advances?|interest)\b", label))


def service_income(chart):
    """Return (account, matches) for service lines from (name, group) pairs.

    The company's own chart wins. A default is offered only while it has no
    income ledger at all, so an existing company is never forced to split sales.
    """
    income = [(name, group) for name, group in chart if inventory_key(group) in INCOME_GROUPS]
    matches = [row for row in income if is_service_income(row[0])]
    if len(matches) > 1:
        exact = [row for row in matches if inventory_key(row[0]) in ("service revenue", "service income")]
        matches = exact if len(exact) == 1 else matches
    if len(matches) == 1:
        return matches[0], matches
    return (None if income else SERVICE_INCOME), matches


def service_income_ledger(client):
    """Name from the verified catalog, or None to keep the company's general sales ledger."""
    setup = getattr(client, "tally_setup", None) or {}
    catalog = setup.get("catalog") or {}
    groups = catalog.get("ledger_groups")
    if (not setup.get("company_guid") or catalog.get("company_guid") != setup["company_guid"]
            or catalog.get("company") != client.tally_company or catalog.get("ledger_names_unavailable")
            or not isinstance(groups, dict) or not catalog.get("ledger_names")):
        return None
    account, _ = service_income((name, groups.get(inventory_key(name))) for name in catalog["ledger_names"])
    return account[0] if account else None


def nonstock_account(line):
    if not isinstance(line, dict) or line.get("batch"):
        return None
    if line_kind(line) == "asset":
        label = inventory_key(line.get("description"))
        for pattern, name in (
            (r"\b(?:workshop bench|workshop equipment|workshop machinery)\b", "Workshop Equipment"),
            (r"\b(?:laptop|desktop computer|computer equipment)\b", "Computer Equipment"),
            (r"\b(?:office furniture|office desk|office chair)\b", "Office Furniture"),
            (r"\b(?:office equipment|photocopier)\b", "Office Equipment"),
            (r"\b(?:motor vehicle|company car|delivery van)\b", "Motor Vehicles"),
        ):
            if re.search(pattern, label):
                return (name, "Fixed Assets")
        return ("Equipment", "Fixed Assets")
    units = {inventory_key(line.get(field)) for field in ("unit", "per")} - {""}
    if not units and inventory_key(line.get("description")) in {"warehouse rent", "advertising expense"}:
        return NONSTOCK_ACCOUNTS[inventory_key(line["description"])]
    if not units or not units <= SERVICE_UNITS:
        return None
    return NONSTOCK_ACCOUNTS.get(inventory_key(line.get("description")))

async def reuse_standard_account(db, client, suggestion, data):
    """Resolve generated defaults only, using a company chart verified against live Tally."""
    from app.services import ledger_import
    from app.services.source_decisions import equivalent_account
    spec = {
        "Sales": ("Sales Account", "Sales Accounts", False),
        "Purchase": ("Purchase Account", "Purchase Accounts", True),
        "Credit Note": ("Sales Return", "Sales Accounts", True),
        "Debit Note": ("Purchase Return", "Purchase Accounts", False),
        "Payment": ("Bank Charges", "Indirect Expenses", True),
    }.get(suggestion.get("voucher_type"))
    guid = (getattr(client, "tally_setup", None) or {}).get("company_guid")
    if not spec or not guid or data.get("default_expense_ledger") or any(
            isinstance(line, dict) and line.get("ledger_name") for line in data.get("line_items") or []):
        return
    default, group, debit = spec
    if default == "Bank Charges" and data.get("document_type") != "bank_charges_voucher":
        return
    entries = [row for row in suggestion.get("entries", []) if row.get("ledger_name") == default
               and row.get("is_debit") is debit and not row.get("bill_ref")]
    if not entries or inventory_key(default) in {inventory_key(data.get(k)) for k in ("vendor_name", "buyer_name")}:
        return
    alias = equivalent_account(default)
    saved = await ledger_import.local(db, client, lock=False)
    explicit = {k for k,r in saved.items() if inventory_key(getattr(r,"name",""))==inventory_key(default)}
    options = [k for k in saved if equivalent_account(k) == alias or k in explicit]
    if not options or options == [inventory_key(default)]:
        return
    live = await ledger_import.live(client, guid)
    matches = [k for k in live if equivalent_account(k) == alias or k in explicit]
    if len(options) != 1 or options != matches:
        raise HTTPException(409, f"Review equivalent ledgers for {default} in company setup.")
    node = live[matches[0]]
    name = node.get("NAME") or txt(node, "NAME")
    if (txt(node, "PARENT") != group or saved[matches[0]].group != group
            or saved[matches[0]].tally_name != name or
            any(inventory_key(r.get("ledger_name")) == matches[0] for r in suggestion["entries"])):
        raise HTTPException(409, f"Check the company ledger name and group for {default}.")
    for row in entries:
        row["ledger_name"] = name
    for row in suggestion.get("stock_items") or []:
        if (row.get("ledger_name") or row.get("ledger") or default) == default:
            row["ledger_name"] = name


def expense_groups_compatible(name, saved_group, live_group):
    """An existing company's expense classification wins over setup defaults."""
    expense_groups = {"direct expenses", "indirect expenses"}
    return (name in {item[0] for item in SERVICE_ACCOUNTS.values()}
            and inventory_key(saved_group) in expense_groups
            and inventory_key(live_group) in expense_groups)


def expense_category(text):
    text = str(text or "").casefold()
    categories = set()
    if re.search(r"\b(courier|parcel)\b", text):
        categories.add("courier")
    if re.search(r"\b(freight|transport|transportation|unloading|haulage|forwarding|delivery)\b", text):
        categories.add("freight")
    if re.search(r"\b(repair|repairs|maintenance|servicing)\b", text):
        categories.add("repairs")
    if re.search(r"\b(?:rent|rental)\b", text):
        categories.add("rent")
    if re.search(r"\b(?:utilities|electricity|water bill|utility)\b", text):
        categories.add("utilities")
    if re.search(r"\b(?:labou?r|service charges?)\b", text):
        categories.add("labour")
    if re.search(r"\b(?:telephone|internet|telecom|mobile bill|broadband)\b", text):
        categories.add("telecom")
    if re.search(r"\b(?:insurance|policy premium)\b", text):
        categories.add("insurance")
    if re.search(r"\b(?:consulting|consultation|professional fees?|legal fees?|audit fees?)\b", text):
        categories.add("professional")
    if re.search(r"\b(?:advertising|advertisement|marketing campaign)\b", text):
        categories.add("advertising")
    return next(iter(categories)) if len(categories) == 1 else None


def service_category(data):
    # Party names, notes and the full document contain unrelated accounting
    # terms. Only use what was actually supplied, and require all lines to agree.
    lines = data.get("line_items") or []
    if (data.get("invoice_subtype") == "item_invoice" and data.get("expense_type") != "service"
            and (not lines or any(line_kind(line) != "service" for line in lines))):
        return None
    descriptions = [line.get("description") for line in lines if isinstance(line, dict)]
    if not descriptions:
        descriptions = [data.get("description")]
    categories = [expense_category(value) for value in descriptions]
    if not categories or None in categories or len(set(categories)) != 1:
        return None
    return categories[0]


async def select_service_expense(db, client, data):
    if data.get("document_type") != "purchase_invoice" or data.get("default_expense_ledger"):
        return data
    lines = data.get("line_items") or []
    if any(line_kind(line) == "stock" for line in lines) and any(line_kind(line) != "stock" for line in lines):
        selected = []
        for line in lines:
            if line_kind(line) in {"service", "asset"}:
                candidate = await select_service_expense(db, client, {**data, "invoice_subtype": "accounting_invoice",
                    "expense_type": "service", "line_items": [line]})
                line = {**line, "ledger_name": candidate.get("default_expense_ledger")}
            selected.append(line)
        return {**data, "line_items": selected}
    if lines and all(line_kind(line) == "stock" for line in lines):
        return data
    accounts = {nonstock_account(line) for line in lines}
    exact = next(iter(accounts)) if len(accounts) == 1 else None
    category = service_category(data)
    lines = data.get("line_items") or []
    # Service-only invoices may have no unit. Only an exact, unique live expense
    # ledger is eligible. Do not infer an account from party names or free text.
    description = None
    if not category and not exact:
        if not lines or data.get("expense_type") != "service" or any(
                not isinstance(line, dict) or line.get("batch") or
                inventory_key(line.get("unit")) not in (SERVICE_UNITS | {""}) or
                inventory_key(line.get("per")) not in (SERVICE_UNITS | {""})
                for line in lines):
            return data
        names = {inventory_key(line.get("description")) for line in lines}
        if len(names) != 1 or not next(iter(names)):
            return data
        description = next(iter(names))
    result = {**data, "expense_type": "service"}
    if not client or not client.tally_company or not (client.tally_setup or {}).get("company_guid"):
        raise HTTPException(409, "Verify the connected Tally company before automatic expense selection")
    gateway = TallyGateway(client, client.tally_company, date.today(), date.today())
    company = await gateway.object("Company", client.tally_company, ["Name", "GUID"])
    if txt(company, "GUID") != client.tally_setup["company_guid"]:
        raise HTTPException(409, "The connected Tally company changed. Refresh company setup before expense selection")
    nodes = await gateway.collection("ServiceExpenseAccounts", "Ledger", ["Name", "Parent"])
    candidates = [(txt(node, "NAME") or node.get("NAME", ""), txt(node, "PARENT"))
                  for node in nodes]
    # A no-unit service description that exactly names an existing account
    # must not bypass duplicate names or the existing account's group.
    if not description and not exact and len(lines) == 1 and not lines[0].get("unit") and not lines[0].get("per"):
        exact_name = inventory_key(lines[0].get("description"))
        named = [(name, group) for name, group in candidates if inventory_key(name) == exact_name]
        if named:
            if len(named) != 1 or inventory_key(named[0][1]) not in {"direct expenses", "indirect expenses"}:
                return data
            return {**result, "invoice_subtype": "accounting_invoice", "default_expense_ledger": named[0][0]}
    if description:
        matches = [(name, group) for name, group in candidates if inventory_key(name) == description]
        if len(matches) != 1 or inventory_key(matches[0][1]) not in {"direct expenses", "indirect expenses"}:
            return data
        return {**result, "invoice_subtype": "accounting_invoice", "default_expense_ledger": matches[0][0]}
    if exact:
        # A company may label the platform account differently in Tally.
        # Restrict reuse to one saved mapping, one live name and the same group.
        catalog=client.tally_setup.get("catalog") or {}
        if (catalog.get("company_guid")==client.tally_setup["company_guid"]
                and catalog.get("company")==client.tally_company and catalog.get("ledger_groups")):
            mapped=(await db.scalars(select(Ledger).where(
                Ledger.client_id==client.id,Ledger.tenant_id==client.tenant_id,Ledger.is_active.is_(True)
            ))).all()
            label=inventory_key(exact[0])
            rows=[r for r in mapped if inventory_key(r.name)==label]
            if len(rows)>1:
                raise HTTPException(409,"Resolve duplicate company ledger mappings for "+exact[0])
            if rows and inventory_key(rows[0].tally_name)!=label:
                row=rows[0]
                target=inventory_key(row.tally_name)
                names=[(name,group) for name,group in candidates if inventory_key(name) in {target,label}]
                if (not target or row.group!=exact[1] or names!=[(row.tally_name,exact[1])]
                        or catalog["ledger_groups"].get(target)!=exact[1]
                        or sum(inventory_key(r.tally_name)==target for r in mapped)!=1):
                    raise HTTPException(409,"Check the saved alias, live name and group for "+exact[0])
                return {**result,"invoice_subtype":"accounting_invoice","default_expense_ledger":row.tally_name}
        if exact == NONSTOCK_ACCOUNTS["warehouse rent"]:
            from app.services.source_decisions import equivalent_account
            rents = [(name, group) for name,group in candidates if equivalent_account(name) == equivalent_account(exact[0])]
            if len(rents)==1 and rents[0][1]==exact[1]:
                return {**result, "invoice_subtype":"accounting_invoice", "default_expense_ledger":rents[0][0]}
            raise HTTPException(422, "Verify one warehouse rent ledger under Indirect Expenses.")
        matches = [pair for pair in candidates if inventory_key(pair[0]) == inventory_key(exact[0])]
        if matches != [exact]:
            raise HTTPException(422, f"Confirm {exact[0]} under {exact[1]} in company master setup.")
        return {**result, "invoice_subtype": "accounting_invoice", "default_expense_ledger": exact[0]}
    candidates = [(name, group) for name, group in candidates if expense_category(name) == category]
    expense_roots = {"direct expenses", "indirect expenses"}
    parents = {}
    if any(inventory_key(group) not in expense_roots for _, group in candidates):
        groups = await gateway.collection("ServiceExpenseGroups", "Group", ["Name", "Parent"])
        for node in groups:
            key = inventory_key(txt(node, "NAME") or node.get("NAME", ""))
            if not key:
                continue
            if key in parents:
                raise HTTPException(409, "Tally returned ambiguous expense groups. Refresh company setup")
            parents[key] = inventory_key(txt(node, "PARENT"))

    def is_expense(group):
        key, seen = inventory_key(group), set()
        while key and key not in seen:
            if key in expense_roots:
                return True
            seen.add(key)
            key = parents.get(key, "")
        return False

    matches = []
    conflicting = []
    default_name = SERVICE_ACCOUNTS[category][0]
    for name, group in candidates:
        if is_expense(group):
            matches.append((name, group))
        elif inventory_key(name) == inventory_key(default_name):
            # Only an exact collision with the account we would prepare blocks
            # creation. Unrelated parties/assets with service words are ignored.
            conflicting.append(name)
    if len(matches) > 1 or conflicting:
        raise HTTPException(422, "Choose the correct expense ledger for this service invoice: " +
                            ("more than one matching expense account exists in Tally." if len(matches) > 1 else
                             f"account '{conflicting[0]}' is in a non-expense group in Tally."))
    # Prepare an allowlisted definition locally. Tally is changed only after the
    # invoice is approved, by the normal verified master-creation workflow.
    name, group = matches[0] if matches else SERVICE_ACCOUNTS[category]
    rows = (await db.execute(select(Ledger).where(
        Ledger.tenant_id == client.tenant_id, Ledger.client_id == client.id, Ledger.tally_name == name))).scalars().all()
    if rows and (len(rows) != 1 or not rows[0].is_active or
                 (inventory_key(rows[0].group) != inventory_key(group) and
                  not expense_groups_compatible(name, rows[0].group, group))):
        raise HTTPException(409, "The saved expense account conflicts with Tally. Review Ledger Master before continuing")
    if not rows:
        db.add(Ledger(tenant_id=client.tenant_id, client_id=client.id, name=name, tally_name=name, group=group,
                      description=("Verified from connected Tally company for service expense selection" if matches
                                   else "Prepared service expense account for verified creation on approved posting")))
        await db.flush()
    result["default_expense_ledger"] = name
    return result
