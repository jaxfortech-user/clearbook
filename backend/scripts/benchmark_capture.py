"""Prediction-only adapters. Never accept an answer key or call a write API."""
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.benchmark_schema import (Edge, Observation, RESERVED, ROWS, Snapshot,
                                      Voucher, digest, require)


def observe(key, data, doc_type=None):
    if (data.get("extraction_coverage") or {}).get("complete") is False:
        return unavailable(key,"partial_extraction")
    def scalars(record):
        return {k:v for k,v in record.items() if k not in RESERVED and not k.startswith("_")
                and type(v) in (str,int,float,bool)}
    fields=scalars(data)
    if doc_type:
        fields["document_type"]=doc_type
    rows={}
    for name in ROWS:
        items=data.get(name)
        if items is not None:
            require(isinstance(items,list),"Malformed extracted table")
            rows[name]=[scalars(row) for row in items]
    confidence={k:v for k,v in (data.get("confidence_scores") or {}).items()
                if type(v) in (int,float) and 0<=v<=1}
    return Observation(sha256=key,status="captured",fields=fields,rows=rows,confidence=confidence,
                       vouchers=[],original=[],verified=[],issues=[],confirmed=[],suggested=[],exclusions=[])


def unavailable(key,reason,status="failed"):
    result=observe(key,{})
    result.status=status
    result.exclusions.append(reason)
    return result


def freeze(scope,stage,release,model,observations):
    return Snapshot(version=1,scope=digest(scope),stage=stage,release=release,model=model,
                    at=datetime.now(timezone.utc).isoformat(),
                    documents=sorted(observations,key=lambda x:x.sha256))


def files(folder):
    paths={}
    root=Path(folder).resolve(strict=True)
    for path in sorted(root.rglob("*")):
        if path.suffix.lower() not in {".pdf",".png",".jpg",".jpeg",".webp"}:
            continue
        require(path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(root),
                "Invalid source path")
        require(0<path.stat().st_size<=25*1024**2,"Invalid source size")
        key=sha256(path.read_bytes()).hexdigest()
        require(key not in paths,"Duplicate source bytes")
        paths[key]=path
    require(paths,"Empty source directory")
    return paths


def provider(scope,folder,release,extract):
    paths=files(folder)
    require(set(paths)=={x.sha256 for x in scope.sources},"Input folder changed")
    results=[]
    for key,path in paths.items():
        raw=path.read_bytes()
        require(sha256(raw).hexdigest()==key,"Source changed during capture")
        with TemporaryDirectory() as tmp:
            source=Path(tmp)/("source"+path.suffix.lower())
            source.write_bytes(raw)
            try:
                data=extract(str(source))
                require(data.get("document_type") and not data.get("error"),"Incomplete response")
                results.append(observe(key,data))
            except Exception:
                results.append(unavailable(key,"provider_failed"))
    return freeze(scope,"provider",release,"gpt-4o",results)


def journal(v,entries):
    lines=[]
    for row in entries:
        require(type(row["is_debit"]) is bool,"Invalid journal direction")
        lines.append(dict(ledger=row["ledger_name"],side="debit" if row["is_debit"] else "credit",
                          amount=str(row["amount"])))
    return Voucher(kind=v.voucher_type,currency=v.currency,date=v.voucher_date.isoformat(),entries=lines)


def project(doc,stage,proof,release):
    from app.services.benchmark_provenance import extraction_digest
    key,data=doc.content_hash,doc.extracted_data
    if not isinstance(data,dict) or not data or data.get("error") or doc.status in ("processing","uploaded","failed"):
        return unavailable(key,"not_extracted","pending")
    edited=bool(doc.corrections or data.get("corrected_fields"))
    if stage=="first_pass" and (edited or doc.declared_side or proof.get("extraction_release")!=release or
                                proof.get("extraction_digest_v1")!=extraction_digest(doc)):
        return unavailable(key,"no_original_proof","unproven")
    try:
        result=observe(key,data,doc.document_type)
    except (ValueError,TypeError,AttributeError):
        return unavailable(key,"invalid_extraction")
    if edited and not result.exclusions:
        result.status="corrected"
    return result


async def capture(scope,stage,release,model,factory=None):
    from sqlalchemy import select,text
    from app.core.database import AsyncSessionLocal
    from app.models.client import Client
    from app.models.document import Document
    from app.models.voucher import Voucher as Stored
    from app.models.audit_log import AuditLog
    from app.models.accounting_work import AccountingReview,DocumentRelationship as Link
    from app.services.benchmark_provenance import proposal_digest
    from app.api.v1.accounting_review import _relationship_fingerprint as relationship_fingerprint
    from app.services.batch_review import analyze_batch
    from app.services.review_controls import structured_issues
    from app.api.v1.accounting_review import issue_category

    require(stage in ("first_pass","current"),"Invalid database stage")
    async with (factory or AsyncSessionLocal)() as db:
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        await db.execute(text("SET LOCAL statement_timeout = '60s'"))
        require(await db.scalar(select(Client.id).where(Client.tenant_id==scope.tenant,
                                                        Client.id==scope.company)),"Unknown company")
        async def rows(cls,*filters):
            query=select(cls).where(cls.tenant_id==scope.tenant,cls.client_id==scope.company,*filters)
            return (await db.scalars(query)).all()
        async def proofs(entity,action,ids):
            query=select(AuditLog.entity_id,AuditLog.details).where(
                AuditLog.tenant_id==scope.tenant,AuditLog.client_id==scope.company,
                AuditLog.entity_type==entity,AuditLog.action==action,AuditLog.entity_id.in_(ids)
            ).order_by(AuditLog.created_at,AuditLog.id)
            result={}
            for key,details in await db.execute(query):
                result.setdefault(key,details or {})
            return result
        docs=await rows(Document,Document.status!="archived",
                        Document.content_hash.in_([s.sha256 for s in scope.sources]))
        by_id={d.id:d for d in docs}
        audit=await proofs("document","extraction_complete",list(by_id)) if stage=="first_pass" else {}
        results={d.id:project(d,stage,audit.get(d.id,{}),release) for d in docs}
        if stage=="first_pass":
            return freeze(scope,stage,release,model,results.values())
        vouchers=await rows(Stored,Stored.document_id.in_(list(by_id)))
        originals=await proofs("voucher","created_from_document",[v.id for v in vouchers])
        for v in vouchers:
            result=results[v.document_id]
            proof=originals.get(v.id,{})
            try:
                proposed=journal(v,v.ledger_entries)
                if (proof.get("proposal_release")==release and
                    proof.get("proposal_digest_v1")==proposal_digest(v)):
                    result.original.append(proposed)
                else:
                    result.unproven_proposals+=1
                if v.status not in ("rejected","cancelled_in_tally"):
                    result.vouchers.append(proposed)
                if v.status in ("posted_to_tally","synced_to_tally"):
                    require(v.tally_voucher_id and v.tally_verified_at and
                            (v.tally_verification or {}).get("verified") is True,"Missing verification")
                    result.verified.append(journal(v,v.approved_entries))
            except (TypeError,ValueError,KeyError,AttributeError):
                result.exclusions.append("invalid_journal")
        for review in await rows(AccountingReview,AccountingReview.document_id.in_(list(by_id))):
            issues=structured_issues(review.issues or [],issue_category)
            results[review.document_id].issues=sorted({i["code"] for i in issues})
        for row in await rows(Link,Link.state=="confirmed",Link.source_document_id.in_(list(by_id)),
                              Link.related_document_id.in_(list(by_id))):
            left,right=by_id[row.source_document_id],by_id[row.related_document_id]
            if (relationship_fingerprint(left)==row.source_fingerprint and
                relationship_fingerprint(right)==row.related_fingerprint):
                results[left.id].confirmed.append(Edge(kind=row.kind,target=right.content_hash,
                                                       locator=row.source_locator))
        usable=[d for d in docs if not results[d.id].exclusions]
        for row in analyze_batch(sorted(usable,key=lambda d:d.content_hash))["relationships"]:
            if row["status"]!="conflict":
                left,right=row["documents"]
                results[left["id"]].suggested.append(Edge(kind=row["kind"],locator=row["source_locator"] or "",
                    target=by_id[right["id"]].content_hash))
        return freeze(scope,stage,release,model,results.values())
