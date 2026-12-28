"""Fill in reviewable company settings and accounts from agreeing evidence.

Everything here is a suggestion for a person to confirm. Nothing in this module
approves a policy, grants automation or creates a Tally master.
"""
import re
from decimal import Decimal, InvalidOperation

from app.services.linked_tally import inventory_key

MIN_DOCUMENTS = 2
MIN_EVIDENCE = 85
BANK_GROUPS = {"bank accounts", "bank od a/c", "bank occ a/c", "bank od accounts"}
# Standing prompts on every new bank or tax ledger. Anything else is a real question.
ROUTINE = {"Verify the account and company settings before selection.",
           "Confirm this account and its group against the original source"}

ROUTINE_LEDGER = ROUTINE | {"Confirm this account against the source before selection."}
# A company with only Tally's built-in masters has nothing to match or duplicate.
# These prompts guard existing books, so they do not apply to a new company.
NEW_COMPANY = {
    "Cash-in-Hand": set(),
    "Sales Accounts": {"Confirm how this company records returns"},
    "Purchase Accounts": {"Confirm how this company records returns"},
    "Indirect Expenses": {"Review the indirect expense group before replacing the local courier draft"},
    "Fixed Assets": {"Confirm the asset classification and ledger before creation"},
}
NEW_STOCK = {"Confirm the suggested stock group", "Match the printed warehouse in Tally",
             "Selection capped at 65/100 until the stock group is verified"}
DEFAULTS = dict(ledgers={"cash", "profit & loss a/c"}, godowns={"main location"}, stock_groups={"primary"})


def new_company(catalog, nodes):
    """True only for a completely read company that holds nothing except Tally defaults."""
    names = catalog.get("ledger_names")
    if not all(isinstance(catalog.get(k), list) for k in ("ledger_names", "stock_items", "godowns", "stock_groups")):
        return False
    return ({inventory_key(n) for n in [*names, *nodes]} <= DEFAULTS["ledgers"] and not catalog["stock_items"]
            and {inventory_key(n) for n in catalog["godowns"]} <= DEFAULTS["godowns"]
            and {inventory_key(n) for n in catalog["stock_groups"]} <= DEFAULTS["stock_groups"])


def _asked(proposal, kind, index, label):
    """Decisions recorded for one row. They are not all repeated in its review reasons."""
    found = set()
    for e in proposal["exceptions"]:
        if e["kind"] == kind and e.get("index") == index:
            found.update(e["message"].removeprefix(label + " · ").split(" · "))
    return found


def settings(effective, evidence, blockers, rate=None):
    """Return (candidates, supporting document ids) for currency and registration."""
    issued = [s for s in evidence.get("sources", [])
              if s.get("role") == "issuer" and s.get("rates") and not s.get("issue")]
    values, support = {}, {}
    # A positive rate candidate already needs two distinct, reconciled invoices that
    # print this company's own tax number, one single rate and no conflicting record.
    if effective.get("tax_registered") is None and rate:
        values["tax_registered"] = True
        support["tax_registered"] = [s["document_id"] for s in issued]
    # Different rates say nothing about currency. Every other blocker may hide a
    # document in another currency, so it also holds this suggestion back.
    held = set(blockers) - {"multiple_rates"}
    currencies = evidence.get("currencies") or {}
    if effective.get("currency") is None and not held and len(currencies) == 1:
        code = next(iter(currencies))
        proof = [s["document_id"] for s in issued if s.get("currency") == code]
        if len(proof) >= MIN_DOCUMENTS:
            values["currency"], support["currency"] = code, proof
    return values, support


def _proof(row, fields):
    """Independent files with a printed value at the selection threshold."""
    return sorted({e["file"] for e in row.get("evidence") or []
                   if e.get("text") and e.get("document_id") and e.get("file")
                   and isinstance(e.get("confidence"), (int, float)) and e["confidence"] >= MIN_EVIDENCE
                   and fields(e)})


def _open(row):
    return (row.get("action") == "Create" and not row.get("selected") and row.get("name")
            and row.get("purpose") == "Required by documents"
            and not set(row.get("review_reasons") or []) - ROUTINE)


def _bank_in_tally(nodes):
    from app.services.linked_tally import txt
    for node in nodes.values():
        name = inventory_key(node.get("NAME") or txt(node, "NAME") or "")
        group = inventory_key(txt(node, "PARENT") or "")
        # A custom subgroup hides its real parent, so its name is checked as well.
        if group in BANK_GROUPS or "bank" in group.split():
            return True
        if "bank" in name.split() and group not in ("indirect expenses", "direct expenses",
                                                    "indirect incomes", "direct incomes"):
            return True
    return False


def _new_masters(proposal, chosen):
    """Propose what the documents name in an empty company. One approval still covers all of it."""
    for i, row in enumerate(proposal["ledgers"]):
        allowed = NEW_COMPANY.get(row.get("group"))
        if (allowed is None or row.get("action") != "Create" or row.get("selected") or not row.get("name")
                or row.get("purpose") != "Required by documents" or (row.get("confidence") or 0) < MIN_EVIDENCE
                or row.get("similar_accounts")
                or (set(row.get("review_reasons") or []) | _asked(proposal, "ledgers", i, row["name"])) - ROUTINE_LEDGER - allowed):
            continue
        named = row["group"] == "Cash-in-Hand"
        files = _proof(row, lambda e: not named or inventory_key(str(e.get("value") or "")) == inventory_key(row["name"]))
        if files:
            reason = ("Creates the account only. How each purchase is recorded is still reviewed."
                      if row["group"] == "Fixed Assets" else "Named in the documents. Tally has no accounts of its own yet.")
            chosen[i] = files, reason
    places = proposal.get("warehouses") or []
    ready = {w["source"] for w in places if w.get("target")}
    waiting = [w for w in places if not w.get("target")]
    # Two new names can be one building, so only a single new warehouse is proposed.
    if len(places) == 1 and waiting and waiting[0].get("can_create") and not waiting[0].get("conflict"):
        w = waiting[0]
        w["choice"] = dict(source=w["source"], target=w["source"], create=True)
        w["prefilled"] = dict(reason="The only warehouse named in the documents.", files=list(w.get("files") or []))
        ready.add(w["source"])
    ledgers = {inventory_key(r["name"]) for r in proposal["ledgers"] if r.get("name")}
    items = set()
    for i, row in enumerate(proposal["items"]):
        reasons = set(row.get("review_reasons") or []) | _asked(proposal, "items", i, row["name"])
        if (row.get("existing") or row.get("selected") or row.get("match_candidates") or row.get("group_candidates")
                or inventory_key(row.get("parent_group") or "") in ("", "primary")
                or (row.get("evidence_score") or 0) < MIN_EVIDENCE or reasons - NEW_STOCK
                or inventory_key(row["name"]) in ledgers
                or any(not p["verified"] and p["name"] not in ready for p in row.get("warehouses") or [])):
            continue
        files = _proof(row, lambda e: str(e.get("field") or "").rsplit(".", 1)[-1] in ("quantity", "unit", "per"))
        if files:
            row.update(selected=True, review_reasons=[], prefilled=dict(
                reason=f"Code, quantity and unit agree across the documents. Suggested group {row['parent_group']}.", files=files))
            items.add(i)
    return items


def accounts(proposal, policy, nodes, catalog=None):
    """Tick accounts that the documents settle. The reviewer still approves them."""
    rows = proposal["ledgers"]
    chosen = {}
    items = _new_masters(proposal, chosen) if catalog and new_company(catalog, nodes) else set()
    banks = [i for i, r in enumerate(rows) if r.get("group") == "Bank Accounts" and r.get("name")]
    # One bank in the documents and none in Tally. Otherwise it may be the same
    # account under another name, which only a person can tell.
    if len(banks) == 1 and _open(rows[banks[0]]) and not _bank_in_tally(nodes):
        row = rows[banks[0]]
        files = _proof(row, lambda e: inventory_key(str(e.get("value") or "")) == inventory_key(row["name"]))
        if files:
            chosen[banks[0]] = files, "The only bank account named in the documents. Tally has none yet."
    for i, row in enumerate(rows):
        match = re.fullmatch(r"(Input|Output) VAT (\d{1,2}(?:\.\d{1,2})?)%", row.get("name") or "", re.I)
        if row.get("group") != "Duties & Taxes" or not match or not _open(row):
            continue
        try:
            agreed = (policy.get("tax_registered") is True and policy.get("vat_rate") is not None
                      and Decimal(match[2]) == Decimal(str(policy["vat_rate"])))
        except InvalidOperation:
            agreed = False
        files = _proof(row, lambda e: e.get("field") == "vat_amount")
        if agreed and files:
            chosen[i] = files, "Matches the company VAT rate and the VAT printed on the documents."
    for i, (files, reason) in chosen.items():
        rows[i].update(selected=True, review_reasons=[], prefilled=dict(reason=reason, files=files))
    placed = {i for i, w in enumerate(proposal.get("warehouses") or []) if w.get("prefilled")}
    settled = dict(ledgers=chosen, items=items, warehouses=placed)
    if chosen or items or placed:
        proposal["exceptions"] = [e for e in proposal["exceptions"]
                                  if e.get("index") not in settled.get(e["kind"], ())]
        proposal["warnings"] = [e["message"] for e in proposal["exceptions"]]
    return proposal
