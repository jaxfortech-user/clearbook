"""Derived work for one validation snapshot. Never approves journals or master writes."""
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation

from app.services.batch_review import _doc_data, _type
from app.services.decision_engine import digest
from app.services.linked_tally import inventory_key
from app.services.statement_drafts import proposal, printed_proof, statement_status


def prior_treatment(docs, vouchers, verified, catalog):
    """Learn only unanimous precedents from independently verified company postings."""
    groups = catalog.get("ledger_groups") or {}
    history = defaultdict(lambda: defaultdict(set))
    def subject(key):
        data = _doc_data(docs.get(key))
        lines = data.get("line_items")
        if not isinstance(lines,list) or len(lines)!=1 or not isinstance(lines[0],dict):
            return None
        name = inventory_key(lines[0].get("description"))
        currency = inventory_key(data.get("currency"))
        return (name,currency) if name and currency else None
    ids = defaultdict(int)
    for voucher in vouchers.values():
        ids[getattr(voucher,"tally_voucher_id",None)] += 1
    for v in vouchers.values():
        key = v.document_id
        label = subject(key)
        if not label or not getattr(v,"tally_voucher_id",None) or ids[v.tally_voucher_id]!=1 or v.id not in verified or v.voucher_type!="Purchase" or not v.approved_entries:
            continue
        accounts = [entry.get("ledger_name") for entry in v.approved_entries
                    if isinstance(entry,dict) and entry.get("is_debit") is True
                    and groups.get(inventory_key(entry.get("ledger_name"))) in
                    ("Fixed Assets","Direct Expenses","Indirect Expenses")]
        if len(accounts)==1 and isinstance(accounts[0],str):
            history[label][accounts[0]].add(key)
    def advise(key):
        choices = history.get(subject(key),{})
        if len(choices)>1:
            return " Prior verified treatments differ. Check the company policy."
        for account, keys in choices.items():
            if len(keys-{key})>=2:
                return f" {len(keys-{key})} other verified purchases used {account}. Check the current policy before applying it."
        return ""
    return advise


def split_returns(docs, nodes):
    plans = []
    for key,node in nodes.items():
        candidates = [edge for edge in node["edges"] if edge[0]=="return_credit" and edge[3]=="out"]
        if len(candidates)!=1 or candidates[0][2] not in ("suggested","confirmed","source_verified") or node["holds"]:
            continue
        credit = candidates[0][1]
        if nodes[credit]["holds"]:
            continue
        physical, financial = docs[key], docs[credit]
        try:
            movement, adjustment = [date.fromisoformat(_doc_data(d).get("document_date") or
                                                       _doc_data(d).get("invoice_date")) for d in (physical,financial)]
        except (ValueError,TypeError):
            continue
        if movement==adjustment:
            continue
        direction = {"supplier_return_note":"out","customer_return_note":"in"}.get(_type(physical))
        if direction:
            plans.append(dict(physical=physical.file_name,financial=financial.file_name,
                              movement=str(movement),adjustment=str(adjustment),direction=direction,
                              check_order=movement>adjustment))
    return plans


def plan(client, docs, nodes, coverage, banks, results, active, verified, catalog, checks):
    linked = {getattr(b,"source_document_id",None) for b in banks if getattr(b,"status",None)!="archived"}
    statements = {}
    for key,doc in docs.items():
        if _type(doc)!="bank_statement" or key in linked or key not in nodes:
            continue
        draft = None if (nodes[key]["holds"] or getattr(doc,"corrections",None)
                         or not getattr(doc,"content_hash",None)) else proposal(client,doc)
        if draft:
            checks["statement_rows_prepared"]+=draft["count"]
        reason = statement_status(client,doc,draft,coverage,catalog,banks)
        statements[key] = dict(file=doc.file_name, blocker=reason, automatic=False, **(draft or {}))
    accounts = defaultdict(list)
    for key, row in statements.items():
        if row.get("token"):
            accounts[inventory_key(row["account"])].append((key,row))
    conflicts = {d["id"] for r in results if r["severity"]=="conflict" for d in r["documents"]}
    for account, candidates in accounts.items():
        for key, row in candidates:
            if any(other!=key and x["start"]<=row["end"] and x["end"]>=row["start"] for other,x in candidates):
                row["blocker"] = "More than one source covers this bank period. Compare the originals."
            if (not row["blocker"] and key not in conflicts
                    and catalog.get("ledger_groups",{}).get(account) in {"Bank Accounts","Bank OD A/c","Bank OCC A/c"}
                    and printed_proof(client,docs[key])):
                row["automatic"] = True
    advise = prior_treatment(docs,active,verified,catalog)
    for item in results:
        if item["code"]=="capitalization_review" and len(item["documents"])==1:
            item["message"]+=advise(item["documents"][0]["id"])
    blockers = sorted((key for key,n in nodes.items() if n["readiness"]=="master_review"))
    roots = [dict(message=r["message"],documents=len(r["documents"]))
             for r in results if r["area"] in ("Masters","Inventory") and r["severity"]!="info"]
    roots.sort(key=lambda r:(-r["documents"],r["message"]))
    return dict(blocked=len(blockers), priorities=roots[:5], statements=statements,
                returns=split_returns(docs,nodes), mode="refresh" if not coverage["complete"] else
                "empty_inventory" if coverage["inventory"]=="empty" else "existing",
                discovery_key=digest([client.tenant_id,client.id,client.tally_company,
                    (client.tally_setup or {}).get("company_guid"),getattr(client,"connector_id",None),
                    sorted((key,n["source"]) for key,n in nodes.items()),roots,
                    {k:catalog.get(k) for k in ("ledger_names","ledger_groups","stock_items","units",
                                               "unit_precision","stock_groups","godowns")}]))


def inventory_actions(rows):
    """Combine the same requested item/unit, retaining each location and document.
    Keep ambiguous identities, independent shortages and evidence conflicts separate.
    """
    groups = defaultdict(list)
    covered = set()
    for row in rows:
        if row["code"]=="stock_master" and row.get("stock_context"):
            name, unit, place = row["stock_context"]
            groups[inventory_key(name),inventory_key(unit)].append(row)
            covered.update(d["id"] for d in row["documents"])
    for group in groups.values():
        name, unit, _ = group[0]["stock_context"]
        places = sorted({r["stock_context"][2] or "unassigned" for r in group})
        for row in group:
            row["message"] = f"Verify {name}, unit {unit}, quantity precision and warehouse ({', '.join(places)}) together."
            row["locations"] = places
            del row["stock_context"]
    result = []
    subjects = defaultdict(set)
    for (item,unit), group in groups.items():
        for r in group:
            for d in r["documents"]:
                subjects[item,d["id"]].add(unit)
    for row in rows:
        for prefix,suffix in (("Match or create "," in company Tally Setup"),("Choose a verified Tally godown for ","")):
            if row.get("area")=="Masters" and row["severity"]=="review" and row["message"].startswith(prefix) and row["message"].endswith(suffix):
                item = inventory_key(row["message"].removeprefix(prefix).removesuffix(suffix))
                if row["documents"] and all(len(subjects[item,d["id"]])==1 for d in row["documents"]):
                    row["dependency_code"]="stock_master"
        if row["code"]=="stock_unit_mapping" and row["severity"]=="review" and row["documents"]:
            row = {**row, "documents":[d for d in row["documents"] if d["id"] not in covered]}
            if not row["documents"]:
                continue
        result.append(row)
    return result


def missing_drafts(rows):
    causes = defaultdict(list)
    for row in rows:
        if row["severity"] in ("review","conflict"):
            for doc in row["documents"]:
                causes[doc["id"]].append(row["message"])
    return [{**d,"reasons":list(dict.fromkeys(causes[d["id"]])) or [row["message"]]}
            for row in rows if row["code"]=="no_voucher" for d in row["documents"]]


def grouped_findings(rows):
    """Fold symptoms into an actionable finding without dropping a document or a safety hold."""
    by_doc = defaultdict(list)
    for row in rows:
        row["events"] = row.get("occurrences",1)
        if row["severity"]=="review":
            for doc in row["documents"]:
                by_doc[doc["id"]].append(row)
    output = []
    for row in rows:
        if row["code"]=="no_voucher" and row["documents"]:
            pending = []
            for doc in row["documents"]:
                causes = by_doc[doc["id"]]
                if causes:
                    causes[0].setdefault("missing_drafts",[]).append(doc["name"])
                else:
                    pending.append(doc)
            if not pending:
                continue
            row.update(documents=pending,occurrences=len(pending))
        if row["message"].startswith("Different return and credit dates"):
            row.update(code="split_return",message="Review the dated stock movement and financial credit separately. Check for an existing stock entry before recording any quantity.")
        row["documents"] = list({d["id"]:d for d in row["documents"]}.values())
        row["occurrences"] = len(row["documents"]) or row["events"]
        output.append(row)
    return output


def tax_rate(data):
    try:
        rate = Decimal(str(data.get("vat_rate","")).strip().removesuffix("%"))
        if not rate.is_finite() or not 0<rate<100 or rate!=rate.quantize(Decimal(".01")):
            return None
        return format(rate.normalize(),"f")
    except (InvalidOperation,ValueError):
        return None

def confirmable(row, analysis, version):
    """A previous confidence score cannot authorize a stale or conflicting allocation."""
    links = analysis["relationships"]
    current = [r for r in links if r.get("review_id")==row.id]
    if len(current)!=1 or row.state=="stale":
        return False
    link = current[0]
    if link["review_version"]!=version or link["status"]=="conflict" or link["confidence"]<=0:
        return False
    if row.kind not in {"credit_invoice","settlement_invoice","refund_credit","return_credit",
                        "debit_note_invoice","bank_transaction"}:
        return True
    for other in links:
        if (other is not link and other["kind"]==row.kind and other["review_status"]!="rejected"
                and other["documents"][0]["id"]==row.source_document_id
                and (other.get("source_locator") or "")==(row.source_locator or "")):
            return False
    affected = {row.source_document_id,row.related_document_id}
    return not any(f["status"]=="conflict" and f["document"]["id"] in affected
                   for f in analysis["findings"])
