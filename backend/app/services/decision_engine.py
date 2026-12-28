"""Company-scoped source proof. A machine decision never grants posting authority."""
import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal

from app.services.batch_review import _doc_data
from app.services.resolution import company_view


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str,
                                     separators=(",", ":")).encode()).hexdigest()


def source_version(doc):
    return digest([doc.tenant_id, doc.client_id, doc.id, getattr(doc, "content_hash", None),
                   doc.status, getattr(doc,"document_type",None), getattr(doc, "declared_side", None),
                   getattr(doc, "confidence_score", None), doc.extracted_data,
                   getattr(doc, "corrections", None), getattr(doc, "accounting_review", None)])


def field_review(data):
    intel = data.get("intelligence") if isinstance(data.get("intelligence"),dict) else {}
    issues = intel.get("issues")
    problems = [str(i)[:140] for i in issues if i][:4] if isinstance(issues,list) else []
    if not isinstance(intel.get("fields"),list):
        intel={}
    fields = [str(f["field"])[:80] for f in intel.get("fields") or [] if isinstance(f, dict)
              and f.get("field") and (not f.get("evidence") or f.get("verified") is False
                  or isinstance(f.get("strength"),(int,float)) and f["strength"]<85)]
    if not problems and not fields:
        fields = [k for k in ("document_type", "document_date", "document_number", "total_amount")
                  if not data.get(k)]
    explanation = " · ".join(problems) or "Confidence is below the automatic review threshold."
    return explanation, list(dict.fromkeys(fields))[:8]


def source_hold(doc, client):
    if doc.tenant_id != client.tenant_id or doc.client_id != client.id:
        return "Company changed. Reopen the original."
    data = _doc_data(company_view(doc, client.trn))
    return data.get("resolution_hold")


def asset_resolved(doc, client, catalog, vouchers):
    from app.services.extended_accounting import reviewed_terms, asset_account, validate_context, prepare_source
    from fastapi import HTTPException
    try:
        terms = reviewed_terms(doc,client)
        if not terms or not terms.asset_treatment or not asset_account(terms,catalog):
            return False
        prepare_source(doc.extracted_data,terms)
        if not vouchers:
            return True
        if len(vouchers)!=1:
            return False
        v = vouchers[0]
        if not getattr(v,"accounting_context",None) or v.stock_items or v.voucher_type!="Purchase":
            return False
        validate_context(doc,client,v)
        return any(e.get("is_debit") is True and e.get("ledger_name")==terms.reviewed_expense_ledger
                   for e in v.approved_entries or v.ledger_entries)
    except (HTTPException,ValueError,TypeError,KeyError,ArithmeticError,AttributeError):
        return False


def asset_reviews(docs, ledgers, catalog, active, flag, checks, client=None):
    from app.services.expense_selection import nonstock_account
    from app.services.linked_tally import inventory_key
    from app.services.line_classification import line_kind
    local = defaultdict(list)
    for ledger in ledgers:
        local[inventory_key(ledger.name)].append(ledger)
    posted = {v.document_id for v in active.values() if v.status in
              {"posted_to_tally","synced_to_tally"} and v.tally_verified_at}
    by_source = defaultdict(list)
    for voucher in active.values():
        by_source[voucher.document_id].append(voucher)
    for key, doc in docs.items():
        data = _doc_data(doc)
        if key in posted or data.get("document_type") not in {"purchase_invoice","supplier_invoice"}:
            continue
        if client and getattr(doc,"accounting_review",None) and asset_resolved(
                doc,client,catalog,by_source[key]):
            checks["asset_decisions_verified"]+=1
            continue
        for i, line in enumerate(data.get("line_items") or []):
            if line_kind(line)!="asset":
                continue
            spec=nonstock_account(line)
            name=line.get("ledger_name") or (spec and spec[0])
            candidates=local.get(inventory_key(name or ""),[])
            ledger=candidates[0] if len(candidates)==1 else None
            if (ledger and ledger.group=="Fixed Assets" and
                (catalog.get("ledger_groups") or {}).get(inventory_key(ledger.tally_name))=="Fixed Assets"):
                checks["asset_accounts_matched"]+=1
                detail="The company ledger is "+ledger.tally_name+"."
            else:
                detail="Verify the fixed asset ledger"+(" for "+str(name) if name else "")+"."
            flag("Accounting","capitalization_review",[key],
                 f"Line {i+1} is marked for internal use. {detail} An administrator can open the document and review asset treatment, company policy and the exact ledger.",
                 [f"line_items.{i}.description",f"line_items.{i}.amount"])


def classify_chain(chain, supported, held):
    key = chain["invoice"]["id"]
    if key in held or chain["status"] == "conflict":
        return "blocked"
    if ("invoice_settlement", key, None) in supported:
        return "source_verified"
    if chain["status"] == "credit_balance":
        return "credit_outstanding"
    if any(not leg["included"] or leg["state"] != "confirmed" for leg in chain["legs"]):
        return "pending_verification"
    if chain["status"] in ("unmatched", "partial") and Decimal(chain["remaining"]) > 0:
        return "outstanding" if not chain["legs"] else "partially_settled"
    return "review"


def lifecycle(batch, docs, supported, blocked, checks):
    states = {}
    for chain in batch.get("settlement_chains", []):
        key = chain["invoice"]["id"]
        state = classify_chain(chain, supported, blocked)
        if state in ("outstanding", "partially_settled"):
            data = _doc_data(docs[key])
            if not data.get("currency") or not (data.get("document_number") or data.get("invoice_number")):
                state = "review"
            elif data.get("due_date"):
                try:
                    if date.fromisoformat(str(data["due_date"])) < date.today():
                        state = "past_due"
                except ValueError:
                    state = "review"
        states[key] = state
        checks["invoices_" + state] += 1
    return states


def graph(client, documents, active, batch, findings, supported, states, catalog):
    """Persist identifiers and versions only. Never duplicate original text in history."""
    docs = {d.id: d for d in documents if d.tenant_id == client.tenant_id and d.client_id == client.id}
    vouchers = defaultdict(list)
    for v in active.values():
        vouchers[v.document_id].append(digest([getattr(v,k,None) for k in (
            "id","status","ledger_entries","approved_entries","tally_verified_at","tally_verification","stock_items",
            "amount","currency","tally_voucher_id","tally_company","voucher_type")]))
    versions = {k: source_version(d) for k, d in docs.items()}
    evidence = {k: digest([versions[k], sorted(vouchers[k])]) for k in docs}
    edges = defaultdict(list)
    holds = defaultdict(set)
    for item in findings:
        if item["severity"] == "conflict" or item["code"] in {
            "duplicate_reference", "changed_source", "trn_review", "company_trn", "party_trn",
            "invalid_source", "extraction_incomplete", "page_gap", "invalid_journal", "invalid_amount",
            "header_total_mismatch","missing_total","missing_header","line_evidence"
        }:
            for src in item["documents"]:
                holds[src["id"]].add(item["code"])
    verified = set()
    for chain in batch.get("settlement_chains", []):
        if states.get(chain["invoice"]["id"]) == "source_verified":
            for leg in chain["legs"]:
                verified.add((leg["source"]["id"], leg["target"]["id"]))
    for code, a, b in supported:
        if code == "bank_movement":
            verified.add((a, b))
    links = [r for r in batch.get("relationships", []) if len(r.get("documents", [])) == 2]
    def slot(r):
        return r["documents"][0]["id"], r["kind"], r.get("source_locator") or ""
    counts = Counter(slot(r) for r in links if r["review_status"] != "rejected")
    for link in links:
        a, kind, locator = slot(link)
        if kind in {"credit_invoice","refund_credit","settlement_invoice","return_credit"}:
            if link["review_status"] in ("rejected","stale") or link["status"]=="conflict" or counts[slot(link)]>1:
                holds[a].add("relationship_review")
    # Do not let a verified payment for one allocation promote a different row
    # referencing the same document. Require one active edge per pair.
    pairs = Counter((r["kind"],r["documents"][0]["id"],r["documents"][1]["id"])
                    for r in links if r["review_status"]!="rejected")
    for link in links:
        a, kind, locator = slot(link)
        b = link["documents"][1]["id"]
        if a not in docs or b not in docs or a == b:
            continue
        state = link["review_status"]
        if state in ("suggested", "confirmed"):
            if link["status"] == "conflict" or counts[slot(link)] != 1 or holds[a] or holds[b]:
                state = "blocked"
            elif (pairs[kind,a,b]==1 and (a, b) in verified and kind in {"settlement_invoice", "credit_invoice",
                                                   "refund_credit", "bank_transaction"}):
                state = "source_verified"
        for src, dst, direction in ((a, b, "out"), (b, a, "in")):
            edges[src].append([kind, dst, state, direction, locator, evidence[dst]])
    context = digest([client.tenant_id, client.id, client.trn, client.tally_company,
                      getattr(client, "tally_inventory_mappings", {}),
                      getattr(client,"connector_id",None),
                      {k: v for k, v in catalog.items() if k not in {"synced_at","checked_at","section_times","last_verified"}}])
    # A refund depends on both the credit and the invoice behind that credit.
    # Do not transitively connect all payments through a shared bank statement.
    downstream = {k:digest(sorted(e for e in edges[k] if e[3]=="out" and e[0]!="bank_transaction"))
                  for k in docs}
    nodes = {}
    for key, doc in docs.items():
        links = sorted(edges[key])
        codes = sorted(holds[key])
        ancestors=[downstream[e[1]] for e in links if e[0]!="bank_transaction" and e[3]=="out"]
        nodes[key] = dict(source=versions[key], edges=links, holds=codes, lifecycle=states.get(key),
                          version=digest([context,evidence[key],links,codes,states.get(key),ancestors]))
    return nodes


def return_candidate(doc, original, node):
    """Draft-only stock preview. Actual returns still require verified posted stock."""
    if not node or node.get("holds") or node.get("source") != node.get("locked_source",source_version(doc)):
        return False
    refs = [e[1] for e in node["edges"] if e[0] == "credit_invoice" and e[3] == "out"
            and e[2] == "source_verified"]
    return (refs == [original.document_id] and original.status == "draft"
            and original.tenant_id == doc.tenant_id and original.client_id == doc.client_id
            and not original.tally_verified_at and bool(original.stock_items))


def explain(items, nodes, docs, catalog):
    from app.services.source_decisions import equivalent_account
    aliases = defaultdict(list)
    for name in catalog.get("ledger_names") or []:
        if isinstance(name,str):
            aliases[equivalent_account(name)].append(name)
    for item in items:
        key = item["documents"][0]["id"] if len(item["documents"])==1 else None
        node = nodes.get(key, {})
        code = item["code"]
        if key and code in {"source_quality","extraction_evidence_review"}:
            why, fields = field_review(_doc_data(docs[key]))
            if "field review" in item["message"] and why not in item["message"]:
                item["message"] += " · " + why
            item["fields"] = sorted(set(item["fields"] + fields))
        if code in {"missing_support","supporting_evidence_review"}:
            verified = [e for e in node.get("edges",[]) if e[2]=="source_verified" and e[3]=="out"
                        and e[0] in {"credit_invoice","refund_credit","settlement_invoice"}]
            if len(verified)==1:
                target = docs[verified[0][1]]
                item["message"] = ("Source matched to "+target.file_name+
                                   ". Check the original posting and available balance in Tally before approval.")
                item["area"]="Settlement"
        if code=="ledger_missing":
            match=re.search(r"(?:whether |mapping for )(.+?)(?: exists before| in Tally Setup\.)",item["message"])
            if match:
                options=aliases[equivalent_account(match[1])]
                if options:
                    item["message"] += " Check existing names before creating another ledger. " + ", ".join(options[:4])
        yield item


def group_actions(items):
    """Collapse matching item decisions only when there is a single compatible inventory finding."""
    stock = defaultdict(list)
    for row in items:
        if row["code"]=="stock_master":
            name = row["message"].removeprefix("Verify ").split(", unit ",1)[0]
            stock[name.casefold()].append(row)
    result = []
    for row in items:
        match = re.fullmatch(r"(?:Match or create (.+) in company Tally Setup|Choose a verified Tally godown for (.+))",
                             row["message"])
        matches = stock.get((match[1] or match[2]).casefold(),[]) if match else []
        if len(matches)>1:
            ids = {d["id"] for d in row["documents"]}
            matches = [option for option in matches if ids and ids.issubset({d["id"] for d in option["documents"]})]
        if len(matches)==1 and row["severity"]=="review" and row["area"]=="Masters":
            root=matches[0]
            root["occurrences"]+=row["occurrences"]
            root["fields"]=sorted(set(root["fields"]+row["fields"]))
            root["vouchers"]=sorted(set(root["vouchers"]+row["vouchers"]))
            root["documents"]=list({d["id"]:d for d in root["documents"]+row["documents"]}.values())
            root.setdefault("related_reasons",[]).append(row["message"])
        else:
            result.append(row)
    return result


def readiness(nodes, findings, active, reviews, coverage, checks, verified):
    """A master blocker prevents readiness, never the local work needed to resolve it."""
    issues = defaultdict(set)
    masters = defaultdict(set)
    for f in findings:
        if f["severity"]=="info":
            continue
        target = masters if f["area"] in ("Masters","Inventory") or f["code"]=="inventory_decision_review" else issues
        for d in f["documents"]:
            target[d["id"]].add(f.get("dependency_code", f["code"]))
    workflow = {r.document_id:r.state for r in reviews}
    vouchers = defaultdict(list)
    for v in active.values():
        vouchers[v.document_id].append(v)
    for key,node in nodes.items():
        rows = vouchers[key]
        v = rows[0] if len(rows)==1 else None
        if v:
            if "ledger_names" not in coverage["fresh"]:
                masters[key].add("ledger_unavailable")
            if v.stock_items and not {"stock_items","godowns","units","stock_groups"}.issubset(coverage["fresh"]):
                masters[key].add("inventory_unavailable")
        if v and v.id in verified:
            stage = "posting_verified"
        elif node["holds"]:
            stage = "source_review"
        elif workflow.get(key)=="supporting_document" and not rows:
            stage = "supporting"
        elif masters[key]:
            stage = "master_review"
        elif issues[key] or len(rows)>1:
            stage = "accounting_review"
        elif not v:
            stage = "awaiting_draft"
        elif v.status=="draft" and workflow.get(key)=="ready_for_review" and coverage["complete"]:
            stage = "ready_for_review"
        else:
            stage = "voucher_"+v.status
        node.update(master_holds=sorted(masters[key]), accounting_holds=sorted(issues[key]), readiness=stage)
        checks["stage_"+stage]+=1
