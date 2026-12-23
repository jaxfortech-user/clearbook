"""Match clear service descriptions to one existing company expense account."""
import re
from datetime import date
from fastapi import HTTPException
from sqlalchemy import select
from app.models.ledger import Ledger
from app.services.linked_tally import TallyGateway, txt, inventory_key

SERVICE_ACCOUNTS = {
    "freight": ("Freight & Delivery Expenses", "Indirect Expenses"),
    "repairs": ("Repairs & Maintenance", "Indirect Expenses"),
    "courier": ("Courier Charges", "Direct Expenses"),
}

# Only explicit non-stock lines qualify. A seller of office equipment may
# also buy the same goods for resale, so a product name alone is insufficient.
NONSTOCK_ACCOUNTS = {
    "office equipment": ("Office Equipment", "Fixed Assets"),
    "warehouse rent": ("Warehouse Rent", "Indirect Expenses"),
    "advertising expense": ("Advertising Expense", "Indirect Expenses"),
}


def nonstock_account(line):
    if not isinstance(line, dict) or line.get("batch"):
        return None
    units = {inventory_key(line.get(field)) for field in ("unit", "per")} - {""}
    if not units or not units <= {"job", "jobs", "service", "services"}:
        return None
    return NONSTOCK_ACCOUNTS.get(inventory_key(line.get("description")))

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
    return next(iter(categories)) if len(categories) == 1 else None


def service_category(data):
    # Party names, notes and the full document contain unrelated accounting
    # terms. Only use what was actually supplied, and require all lines to agree.
    lines = data.get("line_items") or []
    if data.get("invoice_subtype") == "item_invoice" and data.get("expense_type") != "service":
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
    accounts = {nonstock_account(line) for line in data.get("line_items") or []}
    exact = next(iter(accounts)) if len(accounts) == 1 else None
    category = service_category(data)
    lines = data.get("line_items") or []
    # Service-only invoices may have no unit. Only an exact, unique live expense
    # ledger is eligible. Do not infer an account from party names or free text.
    description = None
    if not category and not exact:
        if not lines or data.get("expense_type") != "service" or any(
                not isinstance(line, dict) or line.get("batch") or
                inventory_key(line.get("unit")) not in {"", "job", "jobs", "service", "services"} or
                inventory_key(line.get("per")) not in {"", "job", "jobs", "service", "services"}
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
    if description:
        matches = [(name, group) for name, group in candidates if inventory_key(name) == description]
        if len(matches) != 1 or inventory_key(matches[0][1]) not in {"direct expenses", "indirect expenses"}:
            return data
        return {**result, "invoice_subtype": "accounting_invoice", "default_expense_ledger": matches[0][0]}
    if exact:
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
