"""Read-only accounting checks. All data passed here belongs to one firm and company."""
from collections import Counter, defaultdict
from decimal import Decimal, localcontext
import json

from app.services.batch_review import (
    INVOICES, CREDITS, PAYMENTS, _amount, _doc_data, _key, _line_identity,
    _party, _total, _type, analyze_batch,
)
from app.services.resolution import company_view
from app.services.resolution_actions import corroboration, review_actions, consolidate

POSTED = {"posted_to_tally", "synced_to_tally"}
IGNORED = {"rejected", "voided", "cancelled_in_tally"}
GOODS = {"order_invoice", "order_grn", "receipt_note_invoice", "goods_received_note_invoice",
         "grn_invoice", "delivery_note_invoice", "customer_return_note_invoice",
         "supplier_return_note_invoice", "return_credit"}
MONEY = {"settlement_invoice", "credit_invoice", "refund_credit"}


def journal(entries):
    """Return a signed multiset without dropping malformed rows or netting duplicates."""
    if isinstance(entries, str):
        entries = json.loads(entries)
    if not isinstance(entries, list) or len(entries) < 2:
        raise ValueError("Missing journal")
    result = Counter()
    for item in entries:
        if isinstance(item, str):
            item = json.loads(item)
        if not isinstance(item, dict) or type(item.get("is_debit")) is not bool:
            raise ValueError("Missing direction")
        name = item.get("ledger_name")
        try:
            amount = Decimal(str(item.get("amount")))
        except ArithmeticError:
            raise ValueError("Invalid journal amount") from None
        if not amount.is_finite():
            raise ValueError("Invalid journal amount")
        if not isinstance(name, str) or not name.strip() or amount is None or not 0 < amount < 10**15:
            raise ValueError("Missing ledger or amount")
        if amount.as_tuple().exponent < -10:
            raise ValueError("Unsupported precision")
        result[name.strip().casefold(), amount if item["is_debit"] else -amount] += 1
    with localcontext() as ctx:
        ctx.prec = 45
        if sum(value * count for (_, value), count in result.items()) != 0:
            raise ValueError("Unbalanced journal")
    return result


def inventory(data):
    rows = data.get("line_items")
    if not isinstance(rows, list) or not rows:
        return {}
    totals = Counter()
    for row in rows:
        if not isinstance(row,dict):
            return {}
        identity = _line_identity(row).split("|")[0]
        if identity in ("", "name:"):
            return {}
        unit = _key(row.get("unit") or row.get("per"))
        qty = _amount(row.get("quantity"))
        if not unit or qty is None or qty <= 0:
            return {}
        totals[identity, unit] += qty
    return totals


def analyzable(data):
    """Reject malformed legacy arrays without losing checks on the rest of a company."""
    for key in ("line_items","additional_charges","settlement_allocations","transactions",
                "journal_entries","delivery_notes","receipt_notes","trn_review"):
        if data.get(key) is not None:
            if not isinstance(data[key],list):
                return False
            if key in {"line_items","transactions","settlement_allocations"} and any(
                    not isinstance(row,dict) for row in data[key]):
                return False
    for key in ("intelligence","confidence_scores","source_recovery"):
        if data.get(key) is not None and not isinstance(data[key],dict):
            return False
    return isinstance((data.get("intelligence") or {}).get("fields") or [],list)


def capacities(docs, confirmed, flag):
    consumed = defaultdict(list)
    slots = defaultdict(list)
    for r in confirmed:
        a, b, kind = r.source_document_id, r.related_document_id, r.kind
        left, right = _doc_data(docs[a]), _doc_data(docs[b])
        if kind in MONEY:
            slots[a, r.source_locator].append(b)
            parts = left.get("settlement_allocations")
            amount = _total(left)
            if parts or r.source_locator:
                if not isinstance(parts, list) or not parts or not all(isinstance(p,dict) for p in parts):
                    amount = None
                else:
                    amounts = {f"settlement_allocations.{i}": _amount(p.get("amount")) for i,p in enumerate(parts)}
                    amount = (amounts.get(r.source_locator) if all(x and x>0 for x in amounts.values())
                              and sum(amounts.values()) == amount else None)
            currency = _key(left.get("currency"))
            if not currency or currency != _key(right.get("currency")):
                flag("Settlement", "currency_check", [a,b], "Verify the currency on both originals.", ["currency"])
            elif not amount or amount <= 0 or not _total(right) or _total(right) <= 0:
                flag("Settlement", "allocation_invalid", [a,b], "Check the split, payment and original total.", ["settlement_allocations"])
            else:
                consumed[kind,b,currency].append((a,amount,_total(right)))
        if kind in GOODS:
            parent, child = (a,b) if kind.startswith("order_") else (b,a)
            base, applied = [inventory(_doc_data(docs[i])) for i in (parent,child)]
            if not applied or not base or not applied.keys() <= base.keys():
                flag("Inventory", "item_identity", [a,b], "Check item codes, positive quantities and matching units.", ["line_items"])
                continue
            family = "receipt_note_invoice" if kind in {"grn_invoice","goods_received_note_invoice"} else kind
            for item, qty in applied.items():
                consumed[family,parent," ".join(item)].append((child,qty,base[item]))
    for (source,_), targets in slots.items():
        if len(targets)>1:
            flag("Settlement","duplicate_allocation",[source,*targets],"The same payment split was confirmed twice.")
    for (kind,parent,key), rows in consumed.items():
        used, limit = sum(row[1] for row in rows), rows[0][2]
        if used > limit:
            flag("Settlement" if kind in MONEY else "Inventory","capacity_exceeded",
                 [parent,*[row[0] for row in rows]],f"{kind.replace('_',' ')} · {key} allocated {used}, available {limit}.",
                 ["total_amount" if kind in MONEY else "line_items"],"conflict")


def assess(client, documents, vouchers, links, reviews, banks, transactions, ledgers=(), parties=(), jobs=(), *, batch=None):
    from app.services.review_controls import _relationship_fingerprint
    from app.services.linked_tally import inventory_key, _unit_equivalent, _quantity_fits
    from app.services.trading_details import normalize_stock_items

    for rows in (documents, vouchers, links, reviews, banks, ledgers, parties, jobs):
        if any((r.tenant_id,r.client_id)!=(client.tenant_id,client.id) for r in rows):
            raise ValueError("Invalid company scope")
    docs = {d.id:d for d in documents}
    bank_ids = {b.id for b in banks}
    if any(t.tenant_id!=client.tenant_id or t.reconciliation_id not in bank_ids for t in transactions):
        raise ValueError("Invalid statement scope")
    findings = {}
    checks = Counter()
    positions = {d.id:i for i,d in enumerate(documents)}

    def flag(area, code, ids, message, fields=(), severity="review", voucher=None, **metadata):
        keys = sorted({i for i in ids if i in docs})
        paths = sorted(set(map(str,fields or [])))
        identity = (code,tuple(keys),tuple(paths),str(message),voucher)
        findings[identity] = dict(**metadata,area=area,code=code,severity=severity,message=str(message)[:500],
            fields=paths[:12],voucher=voucher,documents=[dict(id=i,name=docs[i].file_name,position=positions[i]) for i in keys])

    identities = defaultdict(list)
    party_ids = defaultdict(set)
    for party in parties:
        if party.trn:
            party_ids[_key(party.name)].add(_key(party.trn))
    for job in jobs:
        if job.state not in {"cancelled","rejected","superseded"}:
            flag("Masters","setup_pending",[],f"Tally setup is {job.state}. Check the company master review before relying on mappings.")
    versions, eligible = {}, {}
    for d in documents:
        data, kind = _doc_data(d), _type(d)
        if not data or d.status in ("uploaded","processing","failed") or not kind:
            flag("Source","extraction_incomplete",[d.id],"Wait for extraction or inspect the original file.")
            continue
        if not analyzable(data):
            flag("Source","invalid_source",[d.id],"Re-extract malformed document rows before relying on this file.")
            continue
        versions[d.id] = _relationship_fingerprint(d)
        d = company_view(d,client.trn)
        data, kind = _doc_data(d), _type(d)
        if data.get("resolution_hold"):
            flag("Tax","identity_hold",[d.id],data["resolution_hold"],["party_name","party_trn"],"conflict")
        eligible[d.id] = d
        checks["extracted"] += 1
        coverage = data.get("extraction_coverage")
        if coverage is not None and (not isinstance(coverage,dict) or coverage.get("complete") is not True
            or not coverage.get("total_pages") or coverage.get("processed_pages")!=coverage.get("total_pages")):
            flag("Source","page_gap",[d.id],"Check page coverage before relying on totals.",["extraction_coverage"])
        if kind in INVOICES | CREDITS | PAYMENTS | {"debit_note","petty_cash"}:
            ref = _key(data.get("document_number") or data.get("invoice_number"))
            name,trn = _party(d)
            if name and trn and party_ids.get(name) and party_ids[name]!={trn}:
                flag("Tax","party_trn",[d.id],"Counterparty tax ID conflicts with the company's saved party record.",["vendor_trn","buyer_trn"])
            if ref and (name or trn):
                for party in filter(None,(name,trn)):
                    identities[kind,party,ref,str(data.get("document_date") or "")[:4]].append(d.id)
            if _total(data) is None:
                flag("Source","missing_total",[d.id],"Check the printed total.",["total_amount"])
            if not data.get("currency") or not data.get("document_date") or not ref:
                flag("Source","missing_header",[d.id],"Verify reference, date and currency.",["document_number","document_date","currency"])
        if kind in INVOICES | CREDITS:
            lines = data.get("line_items")
            if not lines or any(not isinstance(x,dict) or _amount(x.get("amount")) is None for x in lines):
                flag("Source","line_evidence",[d.id],"Line amounts are missing. Check the original.",["line_items"])
            for field in ("subtotal","discount_amount","vat_amount","gst_amount","total_amount"):
                if data.get(field) is not None and _amount(data[field]) is None:
                    flag("Source","invalid_amount",[d.id],"Check the printed amount.",[field])
            if data.get("vat_amount") is not None and not any(
                    x.get("vat_amount") is not None or x.get("vat_rate") is not None
                    for x in lines or [] if isinstance(x,dict)):
                flag("Tax","vat_unproven",[d.id],"No line tax or rate to independently check header VAT.",["vat_amount"])
        if data.get("trn_review"):
            flag("Tax","trn_review",[d.id],"Verify flagged tax identifiers against the original.",["buyer_trn","vendor_trn"])
        side = {"purchase_invoice":"buyer","sales_invoice":"vendor","supplier_credit_note":"buyer","our_credit_note":"vendor"}.get(kind)
        if side and client.trn:
            field = side+"_trn"
            if not data.get(field) or _key(data[field])!=_key(client.trn):
                flag("Tax","company_trn",[d.id],"Company tax ID missing or different from the company record.",[field])
            else:
                checks["company_ids"] += 1
    for ids in identities.values():
        if len(set(ids))>1:
            flag("Source","duplicate_reference",ids,"Same party, document type, year and reference. Check for duplicates.",["document_number"])

    states, confirmed = {}, []
    for r in links:
        a,b = r.source_document_id,r.related_document_id
        valid = a in versions and b in versions and versions[a]==r.source_fingerprint and versions[b]==r.related_fingerprint
        states[r.kind,a,b,r.source_locator] = r.state if valid else "stale"
        if r.state=="stale":
            flag("Evidence","changed_source",[a,b],"A reviewed link changed. Review both originals again.")
        if r.state=="confirmed":
            if valid:
                confirmed.append(r)
            else:
                flag("Evidence","changed_source",[a,b],"A confirmed original changed. Review the relationship again.")
    capacities(eligible,confirmed,flag)
    if batch is None:
        batch = analyze_batch(list(eligible.values()),states,compact=True)
    blocked={d["id"] for entry in findings.values() for d in entry["documents"]
             if entry["severity"]=="conflict" or entry["code"] in {
                 "duplicate_reference","changed_source","party_trn","company_trn","trn_review","page_gap"}}
    supported = corroboration(batch,eligible,checks,blocked)
    from app.services.decision_engine import graph, lifecycle, explain, group_actions
    states = lifecycle(batch,eligible,supported,blocked,checks)
    checks["confirmed_links"] = len(confirmed)
    for f in batch["findings"]:
        code,status = f["code"],f["status"]
        if code=="line_vat":
            checks["vat_comparisons"] += 1
        if status=="matched" and not (code=="invoice_settlement" and f["message"].startswith("Provisional")):
            checks["matched_checks"] += 1
            continue
        area = {"extraction_evidence":"Source","bank_reconciliation":"Bank","accounting_decision":"Settlement"}.get(f["category"],"Evidence")
        source=f["document"]["id"]
        if code=="invoice_settlement" and states.get(source) in {"outstanding","partially_settled","past_due"}:
            state=states[source]
            flag(area,state,[source],state.replace("_"," ").capitalize()+" · "+f["message"],
                 severity="open" if state=="past_due" else "info")
            continue
        related=f.get("related_documents") or []
        other=related[0]["id"] if code=="bank_movement" and len(related)==1 else None
        if (code,source,other) in supported and status in {"pending","matched"}:
            message=("Bank movement corroborated by independent source evidence. Review before reconciling."
                     if code=="bank_movement" else "Settlement supported by source evidence. "+f["message"])
            flag(area,code,[source,*[d["id"] for d in related]],message,severity="info")
            continue
        flag(area,code,[f["document"]["id"],*[x["id"] for x in f.get("related_documents",[])]],
             f["message"],[e["field"] for e in f.get("evidence",[])],
             "conflict" if status=="conflict" else "open" if status in ("unmatched","partial","credit_balance") else "review")
    for move in batch["bank_movements"]:
        if move["status"]=="matched" and not move["corroborated"]:
            flag("Bank","unproven_movement",[move["statement"]["id"]],"Confirmed movement lacks independent evidence.",[move["locator"]])
    active = {v.id:v for v in vouchers if v.status not in IGNORED}
    posted = defaultdict(list)
    setup = client.tally_setup or {}
    catalog = setup.get("catalog") or {}
    bound = bool(client.tally_company and setup.get("company_guid") and catalog.get("company_guid")==setup["company_guid"]
                 and catalog.get("company")==client.tally_company)
    from app.services.master_catalog import health
    coverage = health(client)
    # A partial catalog can still prove an independent section. Never use a stale
    # chart to dismiss a live error or to recommend a duplicate account.
    ledger_ok = bound and "ledger_names" in coverage["fresh"] and not setup.get("refresh_requested")
    if not coverage["bound"] and (getattr(client,"connector_id",None) or "connector_id" in catalog):
        catalog = {}
        bound = False
    if not ledger_ok:
        catalog = {k:v for k,v in catalog.items() if k not in {"ledger_names","ledger_groups"}}
    review_actions(reviews,docs,active,flag,checks,
                   catalog if ledger_ok else {"_ledger_state":"unavailable"})
    if bound and not ledger_ok and not any(f["code"]=="ledger_unavailable" for f in findings.values()):
        flag("Masters","ledger_unavailable",[],
             "Verify the current Tally ledger list before deciding which accounts need creation.",["ledger_name"])
    from app.services.decision_engine import asset_reviews
    # Decisions bind to the exact retained source, never the normalized matching projection.
    asset_reviews({key:docs[key] for key in eligible},ledgers,catalog if ledger_ok else {},active,flag,checks,client)
    if active and not bound and not any(f["code"]=="ledger_unavailable" for f in findings.values()):
        flag("Masters","catalog_unavailable",[],"Refresh the connected company's Tally masters. Master coverage is incomplete.")
    stock = defaultdict(list)
    if bound:
        if catalog.get("master_warnings"):
            flag("Masters","catalog_partial",[],"Some Tally master lists were unavailable. Refresh the catalog.")
        for item in catalog.get("stock_items") or []:
            stock[inventory_key(item["name"])].append(item)
    warehouses = Counter(inventory_key(name) for name in catalog.get("godowns",[]))
    mapped = defaultdict(set)
    for ledger in ledgers:
        mapped[inventory_key(ledger.name)].add(inventory_key(ledger.tally_name))
    mappings = (client.tally_inventory_mappings or {}).get(setup.get("company_guid"),{})
    aliases = mappings.get("stock_items",{})
    live_names = {inventory_key(n) for n in catalog.get("ledger_names",[])}
    journal_gaps = defaultdict(set)
    display = {}
    def remember(label):
        if isinstance(label,str) and label.strip():
            key = inventory_key(label)
            if key not in display or (display[key].islower() and not label.islower()):
                display[key] = " ".join(label.split())
    for ledger in ledgers:
        remember(ledger.tally_name)
        remember(ledger.name)
    journals = {}
    verified = set()
    for v in active.values():
        ids = [v.document_id]
        inventory_ready = not getattr(client,"connector_id",None) or {"units","stock_items","godowns","stock_groups"}.issubset(coverage["fresh"])
        if bound and v.stock_items and not inventory_ready:
            flag("Masters","inventory_unavailable",ids,"Verify the inventory lists before matching items, units and warehouses.",voucher=v.id)
        if bound and v.stock_items and inventory_ready:
            try:
                items = normalize_stock_items(v.stock_items,v.voucher_type)
            except (TypeError,KeyError,ValueError,ArithmeticError):
                items = []
            if not items:
                flag("Inventory","invalid_stock",ids,"Check stock line amounts and units.",voucher=v.id)
            # A linked invoice keeps its warehouse on the receipt or delivery note.
            note_places = defaultdict(set)
            for note in [*(v.receipt_notes or []),*(v.delivery_notes or [])]:
                for row in (note.get("allocations") or [] if isinstance(note,dict) else []):
                    if isinstance(row,dict):
                        note_places[str(row.get("stock_line_index"))].add(row.get("godown") or None)
            for line_index,item in enumerate(items):
                if not isinstance(item,dict) or not item.get("name") or not item.get("per"):
                    flag("Inventory","invalid_stock",ids,"Check the stock name and unit.",voucher=v.id)
                    continue
                places = {item["godown"]} if item.get("godown") else note_places[str(line_index)] or {None}
                def known_place(place):
                    target = mappings.get("godowns",{}).get(inventory_key(place or ""),place)
                    return warehouses[inventory_key(target)]==1 if place else len(warehouses)<=1
                location = next((p for p in sorted(places,key=str) if not known_place(p)),None)
                location_ok = all(map(known_place,places))
                target = aliases.get(inventory_key(item["name"]))
                name = target.get("name") if isinstance(target,dict) else target
                matches = stock[inventory_key(name or item["name"])]
                unit = mappings.get("units",{}).get(inventory_key(item["per"])) or item["per"]
                if isinstance(target,dict):
                    unit = target.get("unit") or unit
                precision=catalog.get("unit_precision",{}).get(matches[0].get("unit")) if len(matches)==1 else None
                if (len(matches)!=1 or not _unit_equivalent(matches[0].get("unit"),unit)
                        or not _quantity_fits(item.get("quantity"),precision) or not location_ok):
                    place=location or "unassigned"
                    flag("Masters","stock_master",ids,
                         f"Verify {item['name']}, unit {item['per']}, quantity precision and warehouse ({place}) together.",
                         ["stock_items","godown"],voucher=v.id,
                         stock_context=[item["name"],item["per"],location])
                else:
                    checks["stock_matches"] += 1
        if v.document_id and v.document_id not in docs:
            flag("Evidence","missing_document",ids,"The voucher original is no longer active.",voucher=v.id)
        try:
            lines = journal(v.approved_entries if v.approved_entries is not None else v.ledger_entries)
            for entry in (v.approved_entries if v.approved_entries is not None else v.ledger_entries):
                remember(entry["ledger_name"])
            for name,_ in lines:
                targets = mapped.get(inventory_key(name))
                if targets and (len(targets)!=1 or "" in targets):
                    flag("Masters","ledger_mapping",ids,f"Check ambiguous saved ledger mapping for {display.get(inventory_key(name),name)}.",["ledger_name"],voucher=v.id)
                elif ledger_ok and v.status=="draft" and v.document_id in docs:
                    target = next(iter(targets)) if targets else inventory_key(name)
                    if target not in live_names:
                        journal_gaps[target].add(v.document_id)
            source = eligible.get(v.document_id)
            if source and _type(source) in INVOICES | CREDITS | PAYMENTS:
                data = _doc_data(source)
                if _key(data.get("currency")) and _key(data.get("currency"))!=_key(v.currency):
                    flag("Journal","voucher_currency",ids,"Verify the source currency and voucher conversion.",["currency"],voucher=v.id)
                elif _total(data) is not None and _amount(v.amount)!=_total(data):
                    flag("Journal","voucher_total",ids,"Voucher amount differs from the original total.",["total_amount"],voucher=v.id)
            if v.approved_entries is not None and v.ledger_entries and journal(v.ledger_entries)!=lines:
                flag("Journal","changed_journal",ids,"Compare the current journal with the approved entries.",voucher=v.id)
            else:
                journals[v.id] = lines
                checks["balanced"] += 1
        except ValueError:
            flag("Journal","invalid_journal",ids,"Check ledger, debit and credit directions and exact amounts. Journal missing or unbalanced.",
                 ["ledger_entries"],"conflict",v.id)
        if v.status in POSTED:
            checks["posted"] += 1
            proof = v.tally_verification or {}
            posted["source",v.document_id].append(v)
            if v.tally_voucher_id:
                posted["tally",v.tally_voucher_id].append(v)
            if (v.id not in journals or not v.tally_verified_at or not isinstance(proof,dict)
                    or proof.get("verified") is not True or not v.approved_entries
                    or not v.tally_company or v.tally_company!=client.tally_company
                    or not isinstance(proof.get("checks",{}),dict)
                    or any(x is not True for x in proof.get("checks",{}).values())):
                flag("Posting","unverified_posting",ids,"Review the posted voucher and verify the Tally company and read-back.",severity="conflict",voucher=v.id)
            else:
                checks["readbacks"] += 1
                verified.add(v.id)
        elif v.status=="verification_failed":
            flag("Posting","posting_uncertain",ids,"Check Tally before retrying this posting.",severity="conflict",voucher=v.id)
    for (_,key), rows in posted.items():
        if key and len(rows)>1:
            flag("Posting","duplicate_posting",[v.document_id for v in rows],"Multiple postings share an original or Tally ID.",severity="conflict")

    for finding in findings.values():
        if finding["code"]=="ledger_missing":
            label = finding["message"].removeprefix("Review the mapping for ").removesuffix(" in Tally Setup.")
            remember(label)
            journal_gaps[inventory_key(label)].difference_update(d["id"] for d in finding["documents"])
    for target, waiting in journal_gaps.items():
        if waiting:
            flag("Masters","ledger_missing",waiting,
                 f"Review the mapping for {display.get(target,target)} in Tally Setup.",["ledger_name"])
    for finding in findings.values():
        if finding["code"]=="ledger_missing":
            name = finding["message"].removeprefix("Review the mapping for ").removesuffix(" in Tally Setup.")
            finding["message"] = f"Review the mapping for {display.get(inventory_key(name),name)} in Tally Setup."
    totals, seen = Counter(),set()
    for tx in transactions:
        totals[tx.reconciliation_id] += tx.credit-tx.debit
    for bank in banks:
        ids = [bank.source_document_id]
        if bank.opening_balance is None or bank.statement_balance is None:
            flag("Bank","missing_balance",ids,f"{bank.bank_account} · verify statement opening and closing balances.")
        elif bank.opening_balance+totals[bank.id]!=bank.statement_balance:
            flag("Bank","statement_difference",ids,f"{bank.bank_account} · opening plus movements differs from closing.",severity="conflict")
    accounts = {b.id:b for b in banks}
    duplicates=Counter((_key(accounts[t.reconciliation_id].bank_account),t.transaction_date,
                        _key(t.reference),t.credit,t.debit) for t in transactions if t.reference)
    inconsistent={b.id for b in banks if b.opening_balance is None or b.statement_balance is None or
                  b.opening_balance+totals[b.id]!=b.statement_balance}
    assignments = Counter((accounts[t.reconciliation_id].bank_account.strip().casefold(),t.suggested_voucher_id)
                          for t in transactions if t.is_matched and t.suggested_voucher_id)
    for tx in transactions:
        bank = accounts[tx.reconciliation_id]
        ids = [bank.source_document_id]
        label = f"{bank.bank_account} · {tx.transaction_date} · {tx.reference or tx.id}"
        if tx.reference:
            key = (_key(bank.bank_account),tx.transaction_date,_key(tx.reference),tx.credit,tx.debit)
            if key in seen:
                flag("Bank","repeated_movement",ids,label+" · possible overlapping statement movement.")
            seen.add(key)
        if min(tx.debit,tx.credit)<0 or bool(tx.debit)==bool(tx.credit) or tx.amount!=tx.credit-tx.debit:
            flag("Bank","invalid_bank_leg",ids,label+" · check debit, credit and signed movement.",severity="conflict")
            continue
        if not tx.is_matched:
            flag("Bank","unmatched_movement",ids,label+" · find the supporting voucher.",severity="open")
            continue
        voucher = active.get(tx.suggested_voucher_id)
        signed = sum(value*n for (name,value),n in journals.get(tx.suggested_voucher_id,{}).items()
                     if name==bank.bank_account.strip().casefold())
        if assignments[bank.bank_account.strip().casefold(),tx.suggested_voucher_id]>1:
            flag("Bank","reused_bank_leg",ids,label+" · multiple movements use the same bank entry.",severity="conflict")
        elif not voucher or voucher.id not in verified or not signed or signed!=tx.credit-tx.debit:
            flag("Bank","bank_voucher_mismatch",ids,label+" · verify posting, account and signed amount.",severity="conflict")
        elif bank.id in inconsistent or (tx.reference and duplicates[key]>1):
            checks["bank_held"] += 1
        else:
            checks["bank_matches"] += 1
    from app.services.setup_closure import inventory_actions, missing_drafts
    actions = inventory_actions(list(findings.values()))
    nodes = graph(client,docs.values(),active,batch,actions,supported,states,catalog if bound else {})
    from app.services.decision_engine import readiness
    readiness(nodes, actions, active, reviews, coverage, checks, verified)
    checks["verified_dependencies"] = sum(1 for node in nodes.values() for edge in node["edges"]
                                           if edge[3]=="out" and edge[2]=="source_verified")
    checks["bank_unmatched"] = len(transactions)-checks["bank_matches"]
    checks["bank_transactions"] = len(transactions)
    results = group_actions(consolidate(explain(actions,nodes,docs,catalog if bound else {})))
    from app.services.setup_closure import grouped_findings, plan
    missing = missing_drafts(results)
    results = grouped_findings(results)
    setup_plan = plan(client, docs, nodes, coverage, banks, results, active, verified, catalog, checks)
    setup_plan["missing_drafts"] = missing
    return dict(setup_plan=setup_plan,documents=len(docs),vouchers=len(active),checks=dict(checks),findings=results,
                decision_graph=nodes,master_health=coverage,
                counts=dict(Counter(x["severity"] for x in results)),catalog_checked=setup.get("checked_at") if bound else None)
