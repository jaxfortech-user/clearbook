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


def accounts(proposal, policy, nodes):
    """Tick bank and VAT accounts that the documents settle. The reviewer still approves them."""
    rows = proposal["ledgers"]
    chosen = {}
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
    if chosen:
        proposal["exceptions"] = [e for e in proposal["exceptions"]
                                  if e["kind"] != "ledgers" or e.get("index") not in chosen]
        proposal["warnings"] = [e["message"] for e in proposal["exceptions"]]
    return proposal
