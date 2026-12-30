"""Read-only setup suggestions. Never send document text to Tally."""
import re
from datetime import date
from types import SimpleNamespace
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from fastapi import HTTPException
from sqlalchemy import select

from app.api.v1.parties import PartyInput, document_party_draft
from app.models.bank_reconciliation import BankReconciliation
from app.models.document import Document
from app.models.party import Party
from app.services import ledger_import as chart
from app.services.company_setup import requirements
from app.services.expense_selection import (SERVICE_ACCOUNTS, SERVICE_INCOME, expense_category,
    is_service_income, nonstock_account, service_category, service_income)
from app.services.linked_tally import TallyGateway, inventory_key as key, txt, _unit_equivalent

from app.services.line_classification import line_kind, canonical_unit, physical_unit, split_stock_description, printed_batch, stock_label
from app.services.party_resolution import classify_invoice_direction
from app.services.source_decisions import equivalent_account, named_cash
from app.services.master_evidence import add_stock_observations, ledger_proofs, proof, statement_fee, stock_summary, explain
from app.services.logistics_extraction import normalize_logistics_locations

AUTO_SCORE = 85

def safe_group(value):
    if not isinstance(value, str):
        return None
    label = " ".join(value.split())
    if (not re.fullmatch(r"[\w][\w &().+/-]{1,63}", label)
            or key(label) == "primary" or not any(c.isalpha() for c in label)):
        return None
    return label


def product_words(label):
    return frozenset(re.findall(r"[^\W\d_]{3,}", label.casefold()))


def catalog_index(catalog):
    groups = {key(g): g for g in catalog["stock_groups"]}
    index = defaultdict(set)
    for row in catalog.get("stock_items", []):
        parent = safe_group(row.get("parent"))
        if parent and key(parent) in groups:
            tokens = product_words(row["name"])
            for token in tokens:
                index[token].add((tokens, key(parent)))
    return groups, index


def group_hint(name, catalog, suggestions=(), indexed=None):
    """Use only this company's catalog and exact product suggestions."""
    groups, index = indexed or catalog_index(catalog)
    tokens = product_words(name)
    nearby = set()
    for other, parent in set().union(*(index.get(t, ()) for t in tokens)):
        if len(tokens & other) >= 2 and len(tokens & other) / len(tokens | other) >= 2/3:
            nearby.add(parent)
    labels = {key(g): g for g in suggestions if safe_group(g)}
    candidates = nearby | labels.keys()
    if len(candidates) == 1:
        k = next(iter(candidates))
        if k in groups:
            return groups[k], "Company stock group"
        if k in labels:
            return labels[k], "Suggested product category"
    return "Primary", "Conflicting stock groups" if candidates else "Confirm stock group"


def category_votes(documents):
    votes = defaultdict(dict)
    for doc in documents:
        data = doc.extracted_data or {}
        if not isinstance(data, dict):
            continue
        checks = data.get("intelligence") or {}
        coverage = data.get("extraction_coverage") or {}
        if (checks.get("blocked") or quality(doc) < AUTO_SCORE
                or data.get("source_evidence_review") or data.get("trn_review") or data.get("invoice_direction_review")
                or (coverage and (not coverage.get("complete") or coverage.get("processed_pages") != coverage.get("total_pages")))):
            continue
        try:
            products = set()
            for i, line in enumerate(data.get("line_items") or []):
                if isinstance(line, dict) and line_kind(split_stock_description(line)) == "stock" and scoped_quality(
                        data, quality(doc), (f"line_items.{i}.description",)) >= AUTO_SCORE:
                    products.add(key(split_stock_description(line).get("description") or ""))
        except ValueError:
            continue
        hints = data.get("inventory_categories")
        if not isinstance(hints, list):
            continue
        for hint in hints[:300]:
            if not isinstance(hint, dict) or hint.get("confidence") != "high":
                continue
            product = key(split_stock_description({"description": hint.get("description")}).get("description") or "")
            group = safe_group(hint.get("group"))
            if product in products and group and key(group) != product:
                votes[product].setdefault(key(group), group)
    return votes


def quality(doc):
    score = getattr(doc, "confidence_score", None)
    if score is None:
        return 60
    return round((score * 100 if score <= 1 else score)) if 0 <= score <= 100 else 0


def scoped_quality(data, base, fields):
    """Apply source-field evidence only to the master that depends on it."""
    checks = data.get("intelligence") or {}
    fields = tuple(fields)
    score = base
    for check in checks.get("fields") or []:
        if not isinstance(check, dict):
            continue
        name = str(check.get("field") or "")
        if any(name == prefix or name.startswith(prefix) for prefix in fields):
            strength = check.get("strength")
            if isinstance(strength, (int, float)):
                score = min(score, max(0, min(100, int(strength))))
    for issue in checks.get("issues") or []:
        match = re.match(r"\s*([\w.]+)\s*:", str(issue))
        if match and any(match[1] == prefix or match[1].startswith(prefix) for prefix in fields):
            # Older extractions may have issues without a matching field record.
            if not any(isinstance(row, dict) and row.get("field") == match[1]
                       for row in checks.get("fields") or []):
                score = min(score, 60)
    return score


def item_code(name):
    """Extract only a visibly delimited alphanumeric SKU from a source label."""
    match = re.match(r"^\s*([A-Z]{1,8}[-_][A-Z0-9]{1,16})(?:\s+|$)", str(name or ""), re.I)
    return match.group(1).replace("_", "-").upper() if match else ""


def item_match_candidates(name, unit, catalog, aliases, quantity=None):
    """Rank read-only Tally item candidates using code, alias, text and unit evidence."""
    source_key = key(name)
    code = item_code(name)
    words = product_words(re.sub(r"^[A-Z]{1,8}[-_][A-Z0-9]{1,16}\s+", "", str(name or ""), flags=re.I))
    mapped = aliases.get(source_key)
    mapped_name = mapped.get("name") if isinstance(mapped, dict) else mapped
    ranked = []
    for master in catalog.get("stock_items", []):
        target_name = str(master.get("name") or "")
        target_key = key(target_name)
        target_words = product_words(target_name)
        compatible = _unit_equivalent(unit, master.get("unit", ""))
        reasons, score = [], 0
        if mapped_name and target_key == key(mapped_name):
            score += 100
            reasons.append("saved company mapping")
        if code and re.search(r"(?<![A-Z0-9_-])" + re.escape(code) + r"(?![A-Z0-9_-])", target_name.upper()):
            score = max(score, 100)
            reasons.append("exact printed item code")
        if target_key == source_key:
            score = max(score, 100)
            reasons.append("exact item name")
        overlap = len(words & target_words) / len(words | target_words) if words and target_words else 0
        if overlap and (len(words & target_words) >= 2 or overlap == 1):
            score = max(score, round(overlap * 80))
            if overlap >= .5:
                reasons.append(f"description token overlap {overlap:.0%}")
        target_code = item_code(target_name)
        if code and target_code and code != target_code and not mapped_name:
            continue
        if not score:
            continue
        precision = catalog.get("unit_precision", {}).get(master.get("unit"))
        if quantity is not None and precision is not None:
            try:
                places = max(0, -Decimal(str(quantity)).normalize().as_tuple().exponent)
                if places > precision:
                    compatible = False
                    reasons.append("quantity requires more decimal places than this unit permits")
                else:
                    reasons.append(f"quantity {quantity} fits the Tally unit precision")
            except (TypeError, InvalidOperation):
                compatible = False
        if compatible:
            score = min(100, score + 10)
            reasons.append("compatible unit")
        else:
            score = max(0, score - 40)
            reasons.append("unit mismatch")
        if score:
            ranked.append({"name": target_name, "unit": master.get("unit", ""),
                           "confidence": min(score, 100), "reasons": reasons,
                           "compatible": compatible})
    return sorted(ranked, key=lambda row: (-row["confidence"], row["name"].casefold()))[:3]


def identity_conflicts(people, nodes, conflicts, warnings):
    by_trn = defaultdict(set)
    for k, node in nodes.items():
        trn = txt(node, "VATTINNUMBER")
        if trn:
            by_trn[trn].add(k)
    for k, person in people.items():
        trn = person["data"].get("trn")
        if trn:
            by_trn[trn].add(k)
        if k in nodes and (txt(nodes[k], "VATTINNUMBER") or "") != (trn or ""):
            conflicts.add(k)
            warnings.append(f"{person['data']['name']} · Tally and the proposed party have different TRNs.")
    for trn, names in by_trn.items():
        if len(names) > 1 and names.intersection(people):
            conflicts.update(names)
            warnings.append(f"TRN {trn} appears under multiple names: {', '.join(sorted(names))}. Resolve before creating a party.")

STARTERS = {
    "Cash-in-Hand": ["Cash"],
    "Capital Account": ["Owner Capital"],
    "Sales Accounts": ["Sales Account"],
    "Purchase Accounts": ["Purchase Account"],
    "Duties & Taxes": ["Input VAT 5%", "Output VAT 5%"],
    "Indirect Expenses": ["Warehouse Rent", "Delivery Expense", "Advertising Expense",
                          "Bank Charges", "Depreciation Expense", "Utilities Expense"],
    "Fixed Assets": ["Office Equipment", "Accumulated Depreciation"],
    "Current Liabilities": ["Accrued Utilities"],
    "Provisions": ["Provision for Doubtful Debts"],
}
SIDES = {"our_sales_invoice", "supplier_invoice", "our_credit_note", "supplier_credit_note"}
BANK_SIDES = {"our_receipt_voucher", "our_payment_voucher", "cash_payment_voucher", "contra_voucher",
              "bank_charges_voucher", "bank_interest_received_voucher"}
JOURNAL_GROUPS = {key(name): group for group, names in STARTERS.items() for name in names}
JOURNAL_GROUPS.update({"capital account": "Capital Account", "owner's capital": "Capital Account",
    "depreciation": "Indirect Expenses", "bank fees": "Indirect Expenses",
    "drawings": "Capital Account"})



def propose(client, catalog, nodes, saved, parties, documents, banks, pending):
    # Re-evaluate source-backed direction for older extractions as well. This
    # read-only view never changes a stored declaration or bypasses source holds.
    normalized = []
    for doc in documents:
        if (getattr(doc, "client_id", client.id) != client.id or
                getattr(doc, "tenant_id", None) not in (None, getattr(client, "tenant_id", None))):
            continue
        data = doc.extracted_data
        if isinstance(data, dict) and data.get("document_type") in (
                "sales_invoice", "purchase_invoice", "tax_invoice", "credit_note"):
            from app.services.document_intelligence import repair_wrapped_fields
            resolved = classify_invoice_direction(repair_wrapped_fields(data), client.trn, client.tally_company or client.name)
            doc = SimpleNamespace(id=doc.id, client_id=doc.client_id, file_name=doc.file_name,
                declared_side=doc.declared_side, document_type=resolved.get("document_type") or doc.document_type,
                extracted_data=resolved, corrections=getattr(doc, "corrections", None),
                confidence_score=getattr(doc, "confidence_score", None))
        normalized.append(doc)
    documents = normalized
    ledgers, people, stock, warnings = {}, {}, {}, []
    decisions = defaultdict(list)
    observations, ledger_evidence = defaultdict(list), defaultdict(list)
    warehouse_sources = defaultdict(set)
    warehouse_conflicts = set()
    unverified_journals = set()
    inferred_assets = set()
    blocked = set()
    unverified_batches = set()
    verified_batches = set()
    terms = defaultdict(set)
    units = {key(u): u for u in catalog["units"]}
    mappings = (client.tally_inventory_mappings or {}).get(catalog["company_guid"], {})
    aliases = mappings.get("stock_items", {})
    locations = mappings.get("godowns", {})
    limits = defaultdict(list)

    def ledger(name, group, source, selected=True, score=100):
        k = key(name)
        if group in ("Direct Expenses", "Indirect Expenses") and k not in nodes:
            aliases_for_name = [r for r in saved.values() if key(getattr(r,"name",""))==k]
            if len(aliases_for_name)==1:
                target = aliases_for_name[0]
                mapped = nodes.get(key(target.tally_name))
                if (mapped is not None and target.group==group==txt(mapped,"PARENT")
                        and (mapped.get("NAME") or txt(mapped,"NAME"))==target.tally_name):
                    name, k = target.tally_name, key(target.tally_name)
        if source == "Starter suggestion" and any(
                equivalent_account(r["name"]) == equivalent_account(name) for r in ledgers.values()):
            return
        if k in ledgers:
            if source != "Starter suggestion" and source not in ledgers[k]["sources"]:
                ledgers[k]["sources"].append(source)
            if ledgers[k]["group"] != group:
                warnings.append(f"{name} has inconsistent groups. Check Ledger Master and Tally.")
                ledgers[k].update(selected=False, action="Conflict", note="Inconsistent ledger groups")
            elif (selected and score >= AUTO_SCORE and not ledgers[k]["selected"]
                  and ledgers[k]["action"] == "Create" and ledgers[k]["name"] == name):
                ledgers[k].update(selected=True, source=source, confidence=score)
            return
        rate = re.fullmatch(r"(?:Input|Output) VAT (\d{1,2}(?:\.\d{1,2})?)%", name, re.I)
        if group == "Duties & Taxes" and not rate:
            warnings.append(f"Review tax ledger {name} separately.")
            return
        row = dict(name=name, group=group, rate=rate[1] if rate else None)
        action, note = chart.compare(row, nodes, saved)
        ledgers[k] = dict(**row, action=action, note=note, source=source, sources=[source],
                          confidence=score, selected=selected and score >= AUTO_SCORE and action != "Conflict"
                          and group not in chart.PARTIES)

    votes = category_votes(documents)
    indexed = catalog_index(catalog)

    def service_ledger(category, source, score, preferred=None):
        # Reuse a unique company expense account before proposing a new name.
        # Multiple plausible accounts require review, not another duplicate.
        matches, uncertain = {}, []
        for k, node in nodes.items():
            name, group = node.get("NAME") or txt(node, "NAME"), txt(node, "PARENT")
            if preferred and equivalent_account(name)!=equivalent_account(preferred[0]):
                continue
            if expense_category(name) == category and key(group) in {"direct expenses", "indirect expenses"}:
                matches[k] = (name, group)
            elif expense_category(name) == category and group not in chart.GROUPS:
                uncertain.append(name)
        if not matches:
            for k, row in saved.items():
                if chart.provisional_courier(row):
                    continue
                if preferred and equivalent_account(row.tally_name)!=equivalent_account(preferred[0]):
                    continue
                if expense_category(row.tally_name) == category and key(row.group) in {"direct expenses", "indirect expenses"}:
                    matches[k] = (row.tally_name, row.group)
        if uncertain:
            warnings.append(f"{source} · Review the expense group for " + ", ".join(uncertain) +
                            " before creating another matching account.")
        elif len(matches) > 1:
            warnings.append(f"{source} · Choose one of the matching company expense accounts: " +
                            ", ".join(name for name, _ in matches.values()))
        else:
            account = next(iter(matches.values())) if matches else preferred or SERVICE_ACCOUNTS[category]
            ledger(*account, source, score=score)

    def item(name, unit, source, batch=False, quantity=None, score=None):
        k = key(name)
        alias = aliases.get(k)
        if alias:
            k = key(alias.get("name") if isinstance(alias, dict) else alias)
        if not k or not key(unit) or k in blocked:
            warnings.append(f"{source} · Check stock name and unit for {name or 'unnamed line'}.")
            return
        matches = [u for u in units.values() if _unit_equivalent(unit, u)]
        if len(matches) > 1 and key(unit) not in units:
            warnings.append(f"{source} · Ambiguous unit {unit} for {name}. Check Tally units.")
            blocked.add(k)
            if k in stock and not stock[k]["existing"]:
                del stock[k]
            return
        canonical = canonical_unit(unit)
        unit = units.get(key(unit)) or (matches[0] if matches else canonical)
        try:
            value = Decimal(str(quantity or 0))
            places = max(0, -value.normalize().as_tuple().exponent) if value.is_finite() else 7
            if score is not None and (not value.is_finite() or value <= 0 or
                                      not physical_unit(unit)):
                score = min(score, 60)
        except (InvalidOperation, TypeError):
            places = 7
        precision = catalog["unit_precision"].get(unit)
        if places > 6 or (precision is not None and places > precision):
            warnings.append(f"{source} · Quantity precision for {name} exceeds the supported unit decimals.")
            blocked.add(k)
            if k in stock and not stock[k]["existing"]:
                del stock[k]
            return
        if k in stock:
            old = stock[k]
            batch_conflict = score is not None and old["batchwise"] != batch and (batch or not old["existing"])
            if not _unit_equivalent(old["unit"], unit) or batch_conflict:
                warnings.append(f"{source} · Check conflicting unit or batch tracking for {name}.")
                blocked.add(k)
                if not old["existing"]:
                    del stock[k]
            elif not old["existing"]:
                old["decimal_places"] = max(old["decimal_places"], places)
                if score is not None:
                    old["confidence"] = min(old["confidence"], score)
                if source not in old["sources"]:
                    old["sources"].append(source)
            return
        if alias:
            warnings.append(f"{source} · Check the missing Tally mapping for {name}.")
            return
        unit = units.setdefault(key(unit), unit.strip())
        group, reason = group_hint(name, catalog, votes[k].values(), indexed)
        candidates = item_match_candidates(name, unit, catalog, aliases, quantity)
        stock[k] = dict(name=name.strip(), unit=unit, parent_group=group, reason=reason,
                        decimal_places=catalog["unit_precision"].get(unit, places), batchwise=batch,
                        existing=False, source=source, sources=[source],
                        match_candidates=candidates,
                        confidence=min(score if score is not None else 60, 65 if group == "Primary" else 90))

    for _, n in sorted(nodes.items()):
        name, group = n.get("NAME") or txt(n, "NAME"), txt(n, "PARENT")
        if group in chart.GROUPS:
            ledger(name, group, "Tally")
    for k, record in sorted(saved.items()):
        if chart.provisional_courier(record) and (k not in nodes or txt(nodes[k],"PARENT")=="Indirect Expenses"):
            continue
        if record.group in chart.GROUPS:
            ledger(record.tally_name, record.group, "Client ledger", False)
    for bank in banks:
        ledger(bank, "Bank Accounts", "Saved statement")
    for row in catalog["stock_items"]:
        stock[key(row["name"])] = dict(name=row["name"], unit=row["unit"], parent_group=row["parent"],
            batchwise=row["batchwise"], decimal_places=catalog["unit_precision"].get(row["unit"]),
            existing=True, source="Tally", confidence=100, reason="Live Tally item")
    conflicts = set()
    for party in parties:
        if key(party.name) in people:
            conflicts.add(key(party.name))
            warnings.append(f"{party.name} · Multiple saved parties share this name. Verify identity and role.")
            continue
        people[key(party.name)] = dict(data={f: getattr(party, f) for f in PartyInput.model_fields},
                                      source="Saved party", saved=True, sources=[], confidence=90)
    invoices = defaultdict(list)
    for doc in documents:
        data = doc.extracted_data
        if not isinstance(data, dict):
            continue
        from app.services.document_classification import classify_source_heading
        data = normalize_logistics_locations(classify_source_heading(data))
        inferred_side = data.get("verified_declared_side") or {
            "receipt": "our_receipt_voucher", "payment_voucher": "our_payment_voucher",
            "contra_voucher": "contra_voucher", "journal_voucher": "journal_voucher",
            "bank_charges_voucher": "bank_charges_voucher",
            "bank_interest_received_voucher": "bank_interest_received_voucher",
        }.get(data.get("document_type"))
        if not doc.declared_side and inferred_side:
            doc = SimpleNamespace(id=doc.id, client_id=doc.client_id, file_name=doc.file_name,
                declared_side=inferred_side, document_type=data.get("document_type") or doc.document_type,
                extracted_data=data, corrections=getattr(doc, "corrections", None),
                confidence_score=getattr(doc, "confidence_score", None))
        coverage = data.get("extraction_coverage") or {}
        if data.get("source_evidence_review") or data.get("trn_review") or data.get("invoice_direction_review") or (
                coverage and (not coverage.get("complete") or coverage.get("processed_pages") != coverage.get("total_pages"))):
            warnings.append(f"{doc.file_name} · Resolve extraction exceptions in Accounting Review.")
            continue
        if data.get("document_type") == "purchase_order" and not getattr(doc, "corrections", None):
            from app.services.document_intelligence import repair_wrapped_fields
            data = repair_wrapped_fields(data)
        checks = data.get("intelligence") or {}
        if checks.get("blocked"):
            warnings.append(f"{doc.file_name} - Check multiple invoices before generating masters.")
            continue
        score = quality(doc)
        if data.get("document_type") in {"receipt_note","grn","goods_received_note","delivery_note",
                "purchase_order","purchase_invoice","sales_invoice","credit_note","debit_note",
                "supplier_return_note","customer_return_note"}:
            from app.services.logistics_extraction import printed_locations
            from app.services.source_decisions import usable
            if usable(data):
                places = printed_locations(data["source_text"])
                for place in places:
                    warehouse_sources[place].add(doc.file_name)
                    if data.get("location_review") or len(places)>1:
                        warehouse_conflicts.add(key(place))
        add_stock_observations(observations, doc, data, score)
        for account, evidence in ledger_proofs(doc, data, score):
            ledger_evidence[account].append(evidence)
        if checks.get("issues"):
            details = " · ".join(dict.fromkeys(str(issue) for issue in checks["issues"]))
            warnings.append(f"{doc.file_name} - Review source field checks before approving masters. {details}")
        if score < AUTO_SCORE:
            warnings.append(f"{doc.file_name} · Low extraction confidence ({score}/100). Check the source.")
        if data.get('document_type')=='manufacturing_work_order':
            for line in (data.get('manufacturing_inputs') or [])+(data.get('manufacturing_outputs') or []):
                if isinstance(line,dict) and line.get('name') and line.get('unit'):
                    item(line['name'],line['unit'],doc.file_name,line.get('batch') not in (None,'','Primary Batch'),line.get('quantity'),score)
            continue
        statement = doc.document_type == "bank_statement" or data.get("document_type") == "bank_statement"
        if statement or doc.declared_side in BANK_SIDES:
            if data.get("account_review") or data.get("statement_review"):
                warnings.append(f"{doc.file_name} · Check the account and amount against the source.")
                continue
            bank = str(data.get("bank_account") or "").strip()
            cash = str(data.get("cash_account") or "").strip()
            if data.get("document_type") == "contra_voucher" and named_cash(cash) and data.get("account_evidence"):
                ledger(cash, "Cash-in-Hand", doc.file_name, False, score)
            if statement and not bank and data.get("bank_name") and data.get("account_number"):
                bank = f"{data['bank_name']} - {data['account_number']}"
            if not statement and named_cash(bank):
                ledger(bank, "Cash-in-Hand", doc.file_name, False, score)
            elif bank and key(bank) not in {"cash", "bank", "bank account"}:
                if re.search(r"\bbank\b", bank, re.I) or key(bank) in nodes:
                    ledger(bank, "Bank Accounts", doc.file_name, False, score)
                else:
                    warnings.append(f"{doc.file_name} · Confirm the bank ledger for {bank}.")
            if statement and bank and data.get("bank_name") and data.get("account_number") and not named_cash(bank) and key(bank) not in {"bank","bank account"}:
                ledger(bank, "Bank Accounts", doc.file_name, score=score)
            fee = statement_fee(data) if statement else None
            if fee and not any(equivalent_account(r["name"]) == "bank charges" for r in ledgers.values()
                               if r["source"] == "Tally"):
                ledger("Bank Charges", "Indirect Expenses", doc.file_name, score=score)
                ledger_evidence[key("Bank Charges")].append(proof(doc, "transactions", fee[0], fee[1], score))
            from app.services.bookkeeping_policy import capital_receipt
            capital = capital_receipt(data) if doc.declared_side == "our_receipt_voucher" else None
            if capital:
                known = next((r["name"] for r in ledgers.values() if r["group"] == "Capital Account"
                              and equivalent_account(r["name"]) == equivalent_account(capital)), capital)
                ledger(known, "Capital Account", doc.file_name, score=score)
                ledger_evidence[key(known)].append(proof(doc, "offset_ledger", known, capital, score))
            if doc.declared_side == "bank_charges_voucher":
                ledger("Bank Charges", "Indirect Expenses", doc.file_name, score=score)
            if doc.declared_side == "bank_interest_received_voucher":
                ledger("Bank Interest Received", "Indirect Incomes", doc.file_name, score=score)
        if doc.declared_side == "journal_voucher":
            for line in data.get("journal_entries") or []:
                if not isinstance(line, dict):
                    continue
                name = str(line.get("ledger_name") or "").strip()
                group = JOURNAL_GROUPS.get(key(name))
                if not group and named_cash(name):
                    group = "Cash-in-Hand"
                if not group and re.search(r"\bbank\b", name, re.I) and key(name) not in ("bank", "bank account"):
                    group = "Bank Accounts"
                if group:
                    if not any(e["document_id"] == doc.id and e["field"] == "journal_entries"
                               for e in ledger_evidence[key(name)]):
                        unverified_journals.add(key(name))
                    ledger(name, group, doc.file_name, group not in ("Cash-in-Hand", "Bank Accounts"), score)
                elif name and key(name) not in ledgers:
                    warnings.append(f"{doc.file_name} · Confirm the ledger group for {name}.")
        if doc.declared_side not in SIDES:
            if doc.document_type in {"purchase_invoice", "sales_invoice", "credit_note"}:
                warnings.append(f"{doc.file_name} · Select the invoice side in Documents.")
            continue
        try:
            lines = [split_stock_description(line) for line in data.get("line_items") or [] if isinstance(line, dict)]
        except ValueError as exc:
            warnings.append(f"{doc.file_name} · {exc}")
            continue
        try:
            result = document_party_draft(doc, client)
            draft = result["draft"]
            k = key(draft["name"])
            if not k or (draft["trn"] and draft["trn"] == client.trn):
                raise ValueError()
        except (HTTPException, ValueError, TypeError):
            warnings.append(f"{doc.file_name} · Check invoice identity and declared side before setup.")
            continue
        party_prefix = "buyer" if draft["kind"] == "customer" else "vendor"
        party_score = scoped_quality(data, score, (f"{party_prefix}_name", f"{party_prefix}_trn"))
        for field in ("trn", "email", "phone"):
            draft[field] = draft[field] or None
        if doc.declared_side in {"our_sales_invoice", "supplier_invoice"}:
            from app.services.payment_terms import invoice_terms
            terms[k].update(invoice_terms(data))
        invoices[k].append({"id": doc.id, "file": doc.file_name})
        previous = people.get(k)
        if previous:
            old = previous["data"]
            previous["sources"].append(doc.file_name)
            previous["confidence"] = min(previous["confidence"], party_score)
            if old["kind"] != draft["kind"] or old["trn"] != draft["trn"]:
                conflicts.add(k)
                warnings.append(f"{doc.file_name} · Resolve conflicting role or TRN for {draft['name']}.")
                continue
            if not previous["saved"]:
                for field in ("address", "city", "country", "email", "phone"):
                    if not old.get(field) and draft.get(field):
                        old[field] = draft[field]
                    elif draft.get(field) and key(old.get(field)) != key(draft[field]):
                        warnings.append(f"{doc.file_name} · Check differing {field} for {draft['name']}.")
                        previous["confidence"] = min(previous["confidence"], 60)
        else:
            people[k] = dict(data=draft, source=doc.file_name, saved=False,
                             sources=[doc.file_name], confidence=party_score,
                             document_id=doc.id, source_hash=result["source_hash"])
        supplier = draft["kind"] == "supplier"
        if doc.declared_side in ("our_credit_note", "supplier_credit_note"):
            label, parent = (("Purchase Return", "Purchase Accounts") if supplier
                             else ("Sales Return", "Sales Accounts"))
            if not any(equivalent_account(r["name"]) == equivalent_account(label)
                       and r["group"] == parent and r["source"] == "Tally" for r in ledgers.values()):
                ledger(label, parent, doc.file_name, False, score)
        from app.services.setup_closure import tax_rate
        vat = tax_rate(data)
        if vat and (vat=="5" or "vat" in str(data.get("tax_type") or "").lower()
                    or re.search(r"\bVAT\b", str(data.get("source_text") or ""),re.I)):
            tax_score = scoped_quality(data, score, ("vat_rate", "vat_amount", "total_amount", "subtotal"))
            confirmed = bool(re.fullmatch(r"[0-9]{15}", client.trn or "") and
                             re.fullmatch(r"[0-9]{15}", draft["trn"] or "") and
                             re.fullmatch(r"[0-9]+(?:[.][0-9]+)?", str(data.get("vat_amount"))) and
                             Decimal(str(data["vat_amount"])) > 0)
            ledger(("Input" if supplier else "Output")+f" VAT {vat}%", "Duties & Taxes",
                   doc.file_name, confirmed and vat=="5", tax_score)
        goods = any(line_kind(line) == "stock" for line in lines)
        goods_score = min((scoped_quality(data, score, tuple(
            f"line_items.{i}.{field}" for field in ("description", "quantity", "unit_price")
        )) for i, line in enumerate(lines) if line_kind(line) == "stock"), default=score)
        if goods and doc.declared_side in ("our_sales_invoice", "supplier_invoice") and lines and (not supplier or any(not nonstock_account(line) for line in lines)):
            group = "Purchase Accounts" if supplier else "Sales Accounts"
            if not any(r["group"] == group and equivalent_account(r["name"]) not in ("sales return", "purchase return")
                       and key(r["name"]) != key(STARTERS[group][0]) and not (group == "Sales Accounts" and is_service_income(r["name"]))
                       for r in ledgers.values()):
                ledger(STARTERS[group][0], group, doc.file_name, score=goods_score)
        if not goods and draft["kind"] == "supplier" and not any(nonstock_account(line) for line in lines):
            category = service_category(data)
            if category:
                service_ledger(category, doc.file_name, score)
        weak = defaultdict(list)
        for check in checks.get("fields") or []:
            if not isinstance(check,dict) or not isinstance(check.get("strength"),(int,float)) or check["strength"]>=AUTO_SCORE:
                continue
            path = str(check.get("field") or "").split(".")
            if len(path)==3 and path[0]=="line_items" and path[2] in ("description","quantity","unit_price","unit","per"):
                weak[path[1]].append(f"{doc.file_name} · {path[2]} {check['strength']}/100 · {check.get('reason') or 'Review source'}")
        for line_index, line in enumerate(lines):
            label = str(line.get("description") or "").strip()
            line_score = scoped_quality(data, score, tuple(
                f"line_items.{line_index}.{field}" for field in ("description", "quantity", "unit_price")
            ))
            account = nonstock_account(line) if supplier else None
            if account:
                if account[0] == "Warehouse Rent":
                    service_ledger("rent", doc.file_name, line_score, preferred=account)
                    continue
                if line_kind(line) == "asset":
                    inferred_assets.add(key(account[0]))
                ledger(*account, doc.file_name, line_kind(line) != "asset", line_score)
            elif line_kind(line) == "service":
                if supplier:
                    category = service_category({"invoice_subtype": "accounting_invoice", "line_items": [line]})
                    if category:
                        service_ledger(category, doc.file_name, line_score)
                    else:
                        warnings.append(f"{doc.file_name} · Confirm the expense account for {label}.")
                else:
                    account, matches = service_income((n.get("NAME") or txt(n, "NAME"), txt(n, "PARENT")) for n in nodes.values())
                    ledger(*(account or ("Sales Account", "Sales Accounts")), doc.file_name, score=line_score)
                    if len(matches) > 1:
                        warnings.append("Service lines stay in Sales Account. Several service income accounts fit: " +
                                        ", ".join(sorted(name for name, _ in matches)))
                    elif not account:
                        ledger(*SERVICE_INCOME, "Starter suggestion", False)
            elif line_kind(line) == "asset":
                warnings.append(f"{doc.file_name} · Review asset accounting for {label}.")
            elif line_kind(line) == "stock":
                label = stock_label(line, data.get("source_text"))
                if line.get("batch") and not printed_batch(line, " ".join((data.get("source_text") or "").split())):
                    unverified_batches.add(key(label))
                elif line.get("batch"):
                    verified_batches.add(key(label))
                limits[key(label)].extend(f"Line {line_index+1} · {reason}" for reason in weak[str(line_index)])
                item(label, str(line.get("per") or line.get("unit") or ""), doc.file_name,
                     bool(line.get("batch")), line.get("quantity"), line_score)
            elif line_kind(line) == "unknown":
                warnings.append(f"{doc.file_name} · Confirm the unit and accounting classification for {label}.")
    # Pending vouchers corroborate units but have no extraction confidence.
    for row in sorted(pending, key=lambda r: (r["name"], r["unit"])):
        if row["status"] != "matched" and line_kind({"description": row["name"], "unit": row["unit"]}) == "stock" and not nonstock_account({"description": row["name"], "unit": row["unit"]}):
            try:
                line = split_stock_description({"description": row["name"], "unit": row["unit"]})
            except ValueError as exc:
                warnings.append(str(exc))
                continue
            item(line["description"], line["unit"], "Pending voucher", bool(line.get("batch")))
    # Punctuation variants are candidates for review, never proof of identity.
    from unicodedata import normalize
    variants = defaultdict(set)
    for name in sorted(set(nodes) | set(people)):
        compact = "".join(c for c in normalize("NFKC",name) if c.isalnum())
        if compact:
            variants[compact].add(name)
    for names in variants.values():
        affected = names.intersection(people)
        if len(names)>1 and affected:
            conflicts.update(affected)
            warnings.append("Check similar party names before creating a ledger · "+", ".join(sorted(names)))
    identity_conflicts(people, nodes, conflicts, warnings)
    for k, person in people.items():
        person["invoices"] = invoices[k]
        person["existing"] = k in nodes
        person["conflict"] = k in conflicts
        if k in nodes:
            expected = "Sundry Debtors" if person["data"]["kind"] == "customer" else "Sundry Creditors"
            if (txt(nodes[k], "PARENT") != expected or
                    (nodes[k].get("NAME") or txt(nodes[k], "NAME")) != person["data"]["name"]):
                person["conflict"] = True
                warnings.append(f"Check Tally group for {person['data']['name']}.")
        missing = [f for f in ("address", "city", "country", "trn") if not person["data"].get(f)]
        days = terms[k]
        if len(days) == 1 and max(days) <= 3650 and not person["saved"]:
            person["data"]["credit_days"] = next(iter(days))
        elif days and days != {person["data"]["credit_days"]}:
            warnings.append(f"{person['data']['name']} · Check inconsistent payment terms.")
            person["confidence"] = min(person["confidence"], 60)
        person["missing"] = missing
        if missing:
            person["confidence"] = min(person["confidence"], 60)
        try:
            PartyInput.model_validate(person["data"])
        except ValueError:
            person["confidence"] = 0
            warnings.append(f"{person['data']['name']} · Check party details and TRN format.")
        if (k in {key(client.name), key(client.tally_company)} or
                (client.trn and person["data"]["trn"] == client.trn) or
                (k in ledgers and ledgers[k]["group"] not in chart.PARTIES)):
            person["conflict"] = True
            warnings.append(f"{person['data']['name']} · Check company or ledger identity before setup.")
        if person["conflict"]:
            person["confidence"] = 0
            if k in ledgers:
                ledgers[k].update(selected=False, action="Conflict", note="Party identity conflict")
        person["selected"] = bool(person["sources"] and person["confidence"] >= AUTO_SCORE and not person["conflict"])
        if person["sources"] and not person["selected"] and not person["conflict"]:
            detail = "Missing " + ", ".join(missing) if missing else "Check identity and source details"
            warnings.append(f"{person['data']['name']} · {detail}.")
    used = {r["group"] for r in ledgers.values()}
    for group, names in STARTERS.items():
        for name in names:
            if group in used and key(name) not in ledgers and group in {
                    "Capital Account", "Sales Accounts", "Purchase Accounts"}:
                continue
            ledger(name, group, "Starter suggestion", False)
    if "Bank Accounts" not in used:
        ledgers[""] = dict(name="", group="Bank Accounts", source="Enter exact bank ledger name",
                           action="Review", note="No bank account identified", selected=False)
        warnings.append("Bank account pending. Upload the company statement or confirm the exact ledger name.")
    decimals = defaultdict(int)
    for row in stock.values():
        decimals[row["unit"]] = max(decimals[row["unit"]], row["decimal_places"] or 0)
    for k, row in stock.items():
        if not row["existing"]:
            row["decimal_places"] = decimals[row["unit"]]
        batch_ready = not row["batchwise"] or (k in verified_batches and k not in unverified_batches)
        row["selected"] = (not row["existing"] and k not in blocked and row["confidence"] >= AUTO_SCORE
                           and batch_ready and row["parent_group"] != "Primary" and k not in ledgers)
        if not row["existing"] and row.get("match_candidates"):
            best = row["match_candidates"][0]
            if best["confidence"] >= 50 or "exact printed item code" in best["reasons"]:
                # A suggested alias is never silently learned here. The company
                # mapping endpoint records it only after an explicit reviewer action.
                row["selected"] = False
                decisions[id(row)].append(f"Possible Tally item match: {best['name']} ({best['confidence']}/100). Confirm the mapping.")
        if not row["existing"] and not row["selected"]:
            if not batch_ready:
                decisions[id(row)].append("Confirm the batch against the source.")
            if row["confidence"] < AUTO_SCORE and row["parent_group"] != "Primary":
                decisions[id(row)].append("Review the source evidence.")
    equivalents = defaultdict(list)
    from app.services.source_decisions import expense_signature
    similar_expenses = defaultdict(list)
    for row in ledgers.values():
        if row["group"] in {"Direct Expenses","Indirect Expenses"} and expense_signature(row["name"]):
            similar_expenses[(row["group"],expense_signature(row["name"]))].append(row)
        if row["name"] and row["group"] not in chart.PARTIES:
            equivalents[equivalent_account(row["name"])].append(row)
        if row["action"] == "Conflict":
            decisions[id(row)].append(row["note"])
        if key(row["name"]) in stock:
            row["selected"] = False
            warnings.append(f"{row['name']} · Both a ledger and a stock item. Confirm intended use.")
        if row["source"] == "Starter suggestion":
            row["confidence"] = 40
        elif row["action"] in ("Conflict", "Review"):
            row["confidence"] = 0
        elif row["source"] == "Client ledger":
            row["confidence"] = 80
        elif not row["selected"] and row["action"] == "Create" and row["group"] not in ("Bank Accounts","Duties & Taxes"):
            decisions[id(row)].append("Confirm this account against the source before selection.")
    for rows in similar_expenses.values():
        if len({equivalent_account(r["name"]) for r in rows}) > 1:
            for row in rows:
                row["selected"] = False
                row["similar_accounts"] = sorted(r["name"] for r in rows if r is not row)
            warnings.append("Review similar expense accounts in this company: " +
                            ", ".join(r["name"] for r in rows))
    for rows in equivalents.values():
        if len(rows) > 1:
            for row in rows:
                row["selected"] = False
            warnings.append("Possible equivalent ledgers. Choose one after review: " +
                            ", ".join(r["name"] for r in rows))
    from app.services.batch_review import field_evidence
    sources = defaultdict(list)
    for doc in documents:
        if isinstance(doc.extracted_data, dict):
            sources[doc.file_name].append(doc)

    def attach(row, fields, label, live=False, required=()):
        evidence = []
        if live:
            evidence.append(dict(file="Connected Tally", field="company_guid", value=catalog["company_guid"],
                                 text=label, confidence=100))
        for source in dict.fromkeys(row.get("sources") or [row.get("source")]):
            for doc in sources.get(source, []):
                data = doc.extracted_data
                evidence.extend(field_evidence(doc, data, fields(data) if callable(fields) else fields))
            if len(sources.get(source, [])) > 1 and not live:
                row["selected"] = False
                warnings.append(f"{source} - Multiple files share this name. Verify the source for {label}.")
        if "group" in row:
            evidence.extend(ledger_evidence.get(key(row["name"]), []))
        row["evidence"] = evidence
        matched = defaultdict(set)
        for e in evidence:
            if e.get("text") and (e.get("confidence") or 0) >= AUTO_SCORE:
                parts = e["field"].split(".")
                group_key = (e["file"], tuple(parts[:-1]))
                matched[group_key].add("unit" if parts[-1]=="per" else parts[-1])
        if row["selected"] and not live and not any(set(required) <= names for names in matched.values()):
            row["selected"] = False
            decisions[id(row)].append("No independent source match at the selection threshold.")

    for person in people.values():
        prefix = "vendor" if person["data"]["kind"] == "supplier" else "buyer"
        attach(person, [prefix + "_name", prefix + "_trn"], person["data"]["name"], person.get("existing"), [prefix+"_name", prefix+"_trn"])
        explain(person)
    from app.services.warehouse_review import proposals
    warehouses = proposals(warehouse_sources, catalog, locations, warehouse_conflicts)
    verified = {w["source"]: w["target"] for w in warehouses if w["target"]}
    for row in stock.values():
        def relevant(data):
            return [f"line_items.{i}.{field}" for i,line in enumerate(data.get("line_items") or [])
                    if isinstance(line,dict) and (key(line.get("description") or "") == key(row["name"]) or
                        item_code(row["name"]) and (item_code(line.get("description")) or
                            item_code(line.get("item_code") or line.get("sku"))) == item_code(row["name"]))
                    for field in ("description","quantity","unit","per","sku","item_code")]
        attach(row, relevant, f"{row['name']} / {row['unit']} / {row['parent_group']}", row["existing"], ["description","quantity","unit"])
        reasons = stock_summary(row, observations, catalog, verified)
        reasons.extend(limits[key(row["name"])])
        if limits[key(row["name"])]:
            row["selected"] = False
        if not row["existing"] and row["confidence"] == 65 and (row["parent_group"]=="Primary" or
                "Confirm the suggested stock group" in reasons):
            reasons.append("Selection capped at 65/100 until the stock group is verified")
        if row["parent_group"] == "Primary" and not row["existing"]:
            reasons.append(row["reason"])
        if key(row["name"]) in unverified_batches:
            reasons.append("Confirm the lot identifier against the source row")
        explain(row, reasons)
    for row in ledgers.values():
        group = row["group"]
        row["purpose"] = ("Optional starter" if row["source"]=="Starter suggestion" else
            "Required by documents" if any(s in sources for s in row.get("sources",[])) else
            "Existing account" if row["action"]=="Verify" else "Review account")
        live = row["source"] == "Tally" and row["action"] == "Verify"
        if group in ("Bank Accounts", "Duties & Taxes") and (not live or group=="Duties & Taxes" and not row.get("rate")):
            row["selected"] = False
            if row["name"]:
                decisions[id(row)].append("Verify the account and company settings before selection.")
        def ledger_fields(data):
            if group in ("Bank Accounts", "Cash-in-Hand"):
                return [field for field in ("cash_account","bank_account","bank_name","bank_ledger","account_number","payment_account")
                        if key(data.get(field)) and key(data[field]) in key(row["name"])]
            if data.get("document_type") == "journal_voucher":
                return [f"journal_entries.{i}.{field}" for i,line in enumerate(data.get("journal_entries") or [])
                        if isinstance(line,dict) and key(line.get("ledger_name")) == key(row["name"])
                        for field in ("ledger_name", "debit", "credit")]
            if group == "Duties & Taxes":
                return ["vat_amount","vat_rate","buyer_trn","vendor_trn"]
            return ["account_name","ledger_name","expense_account",
                    *(f"line_items.{i}.description" for i in range(len(data.get("line_items") or []))),
                    *(f"journal_entries.{i}.ledger_name" for i in range(len(data.get("journal_entries") or [])))]
        attach(row, ledger_fields, f"{row['name']} / {group}", live)
        reasons = []
        if key(row["name"]) in stock:
            reasons.append("A stock item has the same name. Confirm the intended use")
        if not live and key(row["name"]) in inferred_assets:
            row["selected"] = False
            reasons.append("Confirm the asset classification and ledger before creation")
        if (not live and chart.provisional_courier(saved.get(key(row["name"])))
                and group == "Indirect Expenses"):
            row["selected"] = False
            reasons.append("Review the indirect expense group before replacing the local courier draft")
        if not live and key(row["name"]) in unverified_journals:
            row["selected"] = False
            reasons.append("Check the printed journal lines, currency and debit and credit totals")
        if not live and group == "Cash-in-Hand":
            row["selected"] = False
            if row["action"] == "Create" and not ledger_evidence.get(key(row["name"])):
                row.update(action="Conflict", note="Verify the printed cash ledger name before creating it.")
        if not live and equivalent_account(row["name"]) in ("sales return", "purchase return"):
            row["selected"] = False
            reasons.append("Confirm how this company records returns")
        if len(equivalents.get(equivalent_account(row["name"]), [])) > 1:
            reasons.append("Review equivalent account names and select only one")
        if row.get("similar_accounts"):
            reasons.append("Same expense group and matching terms: " + ", ".join(row["similar_accounts"]))
        explain(row, reasons)

    exceptions = [dict(kind="source", message=w) for w in dict.fromkeys(warnings)]
    for i, w in enumerate(warehouses):
        if not w["target"]:
            action = ("Resolve conflicting warehouse evidence" if w["conflict"] else
                      f"Review possible match to {w['suggestion']}" if w["suggestion"] else
                      "Match or approve creation" if w["can_create"] else "Match in Tally Setup")
            exceptions.append(dict(kind="warehouses", index=i, message=f"{w['source']} · {action}"))
    for kind, collection in (("items", stock), ("ledgers", ledgers), ("parties", people)):
        for i, row in enumerate(collection.values()):
            if row["selected"] or row.get("purpose") == "Optional starter":
                continue
            reasons = decisions[id(row)]
            if kind == "items" and not row["existing"]:
                reasons.extend(r for r in row["review_reasons"] if r != "Match the printed warehouse in Tally"
                               and not r.startswith("Selection capped"))
            if kind == "ledgers" and row["purpose"] == "Required by documents" and not reasons:
                reasons.extend(row["review_reasons"])
            if reasons:
                label = row["data"]["name"] if kind == "parties" else row["name"]
                exceptions.append(dict(kind=kind, index=i, message=label+" · "+" · ".join(dict.fromkeys(reasons))))
    return dict(company=client.tally_company, company_guid=catalog["company_guid"], client_id=client.id,
                warehouses=warehouses, stock_groups=sorted(catalog.get("stock_groups", [])),
                godowns=sorted(catalog.get("godowns",[])),
                ledgers=list(ledgers.values()), parties=list(people.values()), items=list(stock.values()),
                exceptions=exceptions, warnings=[e["message"] for e in exceptions], documents=len(documents))


async def generate(db, client, user, *, discovery=False):
    guid = (client.tally_setup or {}).get("company_guid")
    if discovery:
        chart.check_identity(client, guid)
    else:
        chart.guard(client, user, guid)
    gateway = TallyGateway(client, client.tally_company, date.today(), date.today())
    catalog = await gateway.inventory_masters()
    if catalog.get("company_guid") != guid or catalog.get("company") != client.tally_company or catalog.get("master_warnings"):
        raise HTTPException(409, "Refresh the connected company and resolve inventory warnings first.")
    from app.services.master_catalog import read_chart
    nodes = await read_chart(client, catalog)

    async def scoped(model, *conditions):
        result = await db.execute(select(model).where(model.tenant_id == client.tenant_id,
            model.client_id == client.id, *conditions).order_by(model.id).limit(501))
        rows = result.scalars().all()
        if len(rows) > 500:
            raise HTTPException(413, "Automatic setup supports up to 500 records per source. Use smaller reviewed imports.")
        return rows

    parties = await scoped(Party)
    documents = await scoped(Document, Document.status.in_(["extracted", "needs_review", "reviewed", "verified",
                                                           "voucher_created", "approved"]))
    banks = await scoped(BankReconciliation, BankReconciliation.status != "archived")
    saved = await chart.local(db, client, lock=not discovery)
    proposal = propose(client, catalog, nodes, saved, parties, documents,
                       [b.bank_account for b in banks], await requirements(db, client, catalog))
    # Do not export the company's entire voucher history on every setup preview.
    # Unknown lots still need transaction-level verification at allocation.
    names = {row["name"] for row in proposal["items"]
             if row["existing"] and row["batchwise"] and row.get("batches")}
    if names:
        opening = await gateway.batch_masters(names, openings_only=True)
        for row in proposal["items"]:
            if row["name"] in names:
                known = {key(s) for s in opening.get(row["name"], [])}
                for batch in row["batches"]:
                    if key(batch["name"]) in known:
                        batch["verified"] = True
    proposal["source_versions"] = {d.id: d.updated_at.isoformat() for d in documents}
    proposal["source_files"] = {d.id: d.file_name for d in documents}
    from app.services.company_readiness import readiness
    from app.models.company_policy import CompanyPolicy
    policy = (await db.execute(select(CompanyPolicy).where(CompanyPolicy.tenant_id == client.tenant_id,
        CompanyPolicy.client_id == client.id, CompanyPolicy.company_guid == guid))).scalar_one_or_none()
    proposal["policy"] = {"revision": policy.revision, "values": policy.policy} if policy else {"revision": 0, "values": {}}
    from app.services.autonomous_setup import eligible
    from app.services.autonomous_policy import effective_policy, conflicts
    approved = proposal["policy"]["values"]
    facts = catalog.get("policy_facts") or {}
    verified = effective_policy(approved,facts) if not conflicts(approved,facts) else {}
    from app.services.prefill import accounts
    accounts(proposal, verified, nodes, catalog)
    for row in proposal["ledgers"]:
        row["automation_eligible"] = bool(policy and eligible(row,policy.policy))
    proposal["readiness"] = readiness({**proposal,"policy":{"values":verified}}, catalog)
    return {**proposal, "generation_key": chart.fingerprint(proposal)}, catalog, nodes, saved
