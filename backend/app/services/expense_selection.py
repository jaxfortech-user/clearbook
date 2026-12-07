"""Match clear service descriptions to one existing company expense account."""
import re
from datetime import date
from fastapi import HTTPException
from sqlalchemy import select
from app.models.ledger import Ledger
from app.services.linked_tally import TallyGateway, txt, inventory_key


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
    category = service_category(data)
    if not category:
        return data
    result = {**data, "expense_type": "service"}
    if not client or not client.tally_company or not (client.tally_setup or {}).get("company_guid"):
        raise HTTPException(409, "Verify the connected Tally company before automatic expense selection")
    gateway = TallyGateway(client, client.tally_company, date.today(), date.today())
    company = await gateway.object("Company", client.tally_company, ["Name", "GUID"])
    if txt(company, "GUID") != client.tally_setup["company_guid"]:
        raise HTTPException(409, "The connected Tally company changed. Refresh company setup before expense selection")
    nodes = await gateway.collection("ServiceExpenseAccounts", "Ledger", ["Name", "Parent"])
    matches = []
    for node in nodes:
        name = txt(node, "NAME") or node.get("NAME", "")
        group = txt(node, "PARENT")
        if inventory_key(group) in ("direct expenses", "indirect expenses") and expense_category(name) == category:
            matches.append((name, group))
    if len(matches) != 1:
        raise HTTPException(422, "Choose the correct expense ledger for this service invoice: " +
                            ("more than one matching account exists in Tally." if matches else
                             "no matching expense account exists in Tally."))
    name, group = matches[0]
    rows = (await db.execute(select(Ledger).where(
        Ledger.tenant_id == client.tenant_id, Ledger.tally_name == name))).scalars().all()
    if rows and (len(rows) != 1 or not rows[0].is_active or inventory_key(rows[0].group) != inventory_key(group)):
        raise HTTPException(409, "The saved expense account conflicts with Tally. Review Ledger Master before continuing")
    if not rows:
        db.add(Ledger(tenant_id=client.tenant_id, name=name, tally_name=name, group=group,
                      description="Verified from connected Tally company for service expense selection"))
        await db.flush()
    result["default_expense_ledger"] = name
    return result
