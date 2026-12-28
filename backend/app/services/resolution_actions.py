"""Classify corroboration separately from signed decisions. Group only shared work."""
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
import re
from app.services.source_decisions import usable, amount, TABLE_MONEY
from app.services.resolution import printed_pair
from app.services.batch_review import _type, _key, _party, _party_trn_reliable, _doc_data, LOGISTICS, RETURNS
from app.services.review_controls import structured_issues, issue_category


def printed(data,reference):
    return bool(reference and re.search(r"(?<![\w/-])"+re.escape(str(reference).strip())+
                                       r"(?![\w/-])",data.get("source_text") or "",re.I))


def proven(doc):
    from app.services.batch_review import _total
    data=_doc_data(doc)
    if not usable(data) or getattr(doc,"corrections",None):
        return False
    names=printed_pair(data["source_text"])
    if not names or any(_key(names.get(str(data.get(side+"_trn"))))!=_key(data.get(side+"_name"))
                        for side in ("vendor","buyer")):
        return False
    values=re.findall(r"(?<![\w.,/-])"+TABLE_MONEY.pattern+r"(?![\w.,/-])",data["source_text"])
    return (printed(data,data.get("document_number") or data.get("invoice_number"))
            and printed(data,data.get("currency")) and any(amount(v)==_total(data) for v in values))


def corroboration(batch,docs,checks,holds=()):
    supported = set()
    blocked = set(holds)
    for f in batch["findings"]:
        if f["status"] in ("conflict","missing","ambiguous","pending") and f["code"]!="bank_movement":
            blocked.update(d["id"] for d in [f["document"],*f.get("related_documents",[])])
    for movement in batch["bank_movements"]:
        if (movement["corroborated"] and movement["source"] and movement["status"] in ("pending","matched")
                and movement["source"]["id"] not in blocked and movement["statement"]["id"] not in blocked):
            supported.add(("bank_movement",movement["statement"]["id"],movement["source"]["id"]))
            checks["bank_corroborated"]+=1
    proof={}
    for chain in batch["settlement_chains"]:
        base=chain["invoice"]["id"]
        if chain["status"]!="matched" or Decimal(chain["remaining"])!=0 or not chain["legs"]:
            continue
        parties=set()
        valid=True
        for leg in chain["legs"]:
            if not leg["included"] or leg["state"] not in {"confirmed","suggested"}:
                valid=False
                break
            target=_doc_data(docs[leg["target"]["id"]])
            source=_doc_data(docs[leg["source"]["id"]])
            if (not printed(source,target.get("document_number") or target.get("invoice_number"))
                    or source.get("settlement_allocations") and len(source["settlement_allocations"])>1):
                valid=False
                break
            for key in ("source","target"):
                doc=docs[leg[key]["id"]]
                data=_doc_data(doc)
                parties.add(_party(doc)[1])
                if doc.id not in proof:
                    proof[doc.id]=proven(doc)
                if (not proof[doc.id] or doc.id in blocked or not _party_trn_reliable(doc) or not data.get("currency")
                        or not data.get("resolved_party_field") or data.get("source_text_method")!="pdf_text"
                        or any(data.get(k) for k in ("trn_review","source_evidence_review","resolution_hold",
                             "invoice_direction_review","settlement_reference_review"))
                        or _party(doc)[1] not in _key(data.get("source_text"))):
                    valid=False
        if valid and len(parties)==1:
            supported.add(("invoice_settlement",base,None))
            checks["supported_chains"]+=1
    return supported


def later(timestamp,review):
    if not timestamp or not review:
        return False
    try:
        dt=datetime.fromisoformat(timestamp)
        def utc(d):
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        return utc(dt)>utc(review)
    except (ValueError,TypeError):
        return False


def review_actions(reviews,docs,active,flag,checks,catalog):
    reasons={}
    blockers={}
    names=Counter(" ".join(n.casefold().split()) for n in catalog.get("ledger_names",[]) if isinstance(n,str))
    for r in reviews:
        if r.document_id not in docs:
            continue
        reasons[r.document_id]=str(r.state or "").replace("_"," ")
        for issue in structured_issues([x for x in r.issues or [] if isinstance(x,dict)],issue_category):
            code=issue["code"]
            message=issue["message"]
            if code=="supporting_only":
                reasons[r.document_id]="supporting record"
                continue
            area="Masters" if issue["category"]=="tally_setup" else "Accounting"
            if code=="ledger_missing" and issue.get("subject"):
                name=str(issue["subject"])
                if catalog.get("_ledger_state") == "unavailable":
                    blockers[r.document_id]="Masters"
                    flag("Masters","ledger_unavailable",[r.document_id],
                         "Verify the current Tally ledger list before deciding which accounts need creation.",["ledger_name"])
                    continue
                fresh=names and later(catalog.get("section_times",{}).get("ledger_names",catalog.get("synced_at")),r.updated_at)
                if fresh and names[" ".join(name.casefold().split())]==1:
                    checks["ledger_rechecked"]+=1
                    continue
                if names[" ".join(name.casefold().split())]:
                    code="ledger_mapping"
                    message=f"Check the live ledger and company mapping for {name}. The saved list conflicts with this review."
                else:
                    message=f"Review the mapping for {name} in Tally Setup."
                area="Masters"
            if message.startswith(("Choose a verified Tally godown","Match or create ")):
                area="Masters"
            blockers.setdefault(r.document_id,area)
            flag(area,code,[r.document_id],message,issue["fields"])
    linked={v.document_id for v in active.values()}
    for key,d in docs.items():
        if key in linked:
            continue
        kind=_type(d)
        reason=reasons.get(key)
        if (kind in LOGISTICS | RETURNS | {"bank_statement"} and d.status not in ("uploaded","processing","failed")
                or reason in {"supporting record","supporting document"}):
            checks["supporting"]+=1
            msg="Retained for matching or reconciliation. Check the linked transaction."
            flag("Workflow","supporting_record",[key],msg,severity="info")
        else:
            checks["without_voucher"]+=1
            stage=reason or d.status.replace("_"," ")
            guidance={
                "uploaded":"Waiting for extraction.",
                "processing":"Extraction is still in progress.",
                "failed":"Retry extraction before preparing a voucher.",
                "voucher created":"Check whether the previous voucher was voided or rejected.",
                "awaiting purchase":"Verify the related purchase and stock availability.",
                "preparing":"Preparation is still in progress.",
            }.get(stage,"Review the source and preparation queue.")
            if key in blockers:
                guidance=f"Check the related {blockers[key].lower()} finding before preparing this voucher."
            msg=f"No active voucher. Current stage is {stage}. {guidance}"
            flag("Workflow","no_voucher",[key],msg,severity="open")


def consolidate(rows):
    actions={}
    for item in rows:
        group=item["code"]=="inventory_decision_review" or item["area"] in {"Masters","Workflow"} or item["code"]=="bank_movement" and item["severity"]=="info"
        key=(item["code"],item["severity"],item["message"].casefold(),tuple(item["fields"])) if group else len(actions)
        if key not in actions:
            actions[key]={**item,"occurrences":1,"vouchers":[item["voucher"]] if item["voucher"] else []}
            continue
        action=actions[key]
        action["occurrences"]+=1
        if item["voucher"] and item["voucher"] not in action["vouchers"]:
            action["vouchers"].append(item["voucher"])
        known={d["id"] for d in action["documents"]}
        action["documents"].extend(d for d in item["documents"] if d["id"] not in known)
    return sorted(actions.values(),key=lambda x:(["conflict","review","open","info"].index(x["severity"]),
                                                x["area"],x["code"],x["message"]))
