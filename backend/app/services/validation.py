"""Validation contracts shared by the HTTP layer and worker."""
from datetime import datetime
from fastapi import HTTPException
from sqlalchemy import select
from app.models.client import Client
from app.models.document import Document
from scripts.benchmark_schema import Scope, Labels, digest
from scripts.accounting_benchmark import template

PAID = {"provider", "full"}
STAGES = {
    "current": ["current"],
    "first_pass": ["first_pass"],
    "provider": ["provider"],
    "accounting": ["accounting"],
    "tally": ["tally"],
    "full": ["current", "first_pass", "tally", "provider"],
}


def check(condition, message, status=409):
    if not condition:
        raise HTTPException(status, message)


def event(run, actor, action, note=""):
    run.updated = datetime.utcnow()
    run.version += 1
    run.events = [*run.events, dict(at=run.updated.isoformat()+"Z", actor=actor,
                  action=action, note=note, version=run.version)]


def manifest(run, group):
    return Scope(version=1, tenant=run.tenant_id, company=group["id"], dataset=run.id,
                 catalog=group["catalog"], sources=[dict(sha256=d["hash"], layout=d["layout"])
                                                    for d in group["documents"]])


def approval(run):
    return digest([run.id, run.tenant_id, run.author, run.reviewer, run.mode, run.sources, run.answers])


def key_for(run, group, stage, partial=False):
    scope = manifest(run, group)
    raw = template(scope, stage if stage in ("provider","first_pass") else "current", run.author)
    raw.update(journal_stage="proposal", status="reviewed" if run.reviewer else "draft",
               reviewer=run.reviewer or "")
    for d in group["documents"]:
        entry = run.answers.get(d["id"])
        if not entry and partial:
            entry = dict(fields=dict.fromkeys(raw["fields"]),rows={k:[] for k in raw["rows"]},
                         links=[], issues=[], vouchers=[])
            entry["fields"]["document_type"]="unlabelled"
        check(entry, "Complete each document before submitting.")
        if stage in ("first_pass","provider"):
            entry = dict(entry, links=[], issues=[], vouchers=[])
        raw["documents"][d["hash"]] = entry
    labels = Labels.model_validate(raw)
    labels.validate_scope(scope)
    return labels


async def originals(db, tenant, group):
    cid = group["id"]
    client = await db.scalar(select(Client).where(Client.id==cid, Client.tenant_id==tenant))
    check(client, "Company unavailable.", 404)
    if group.get("binding"):
        check(group["binding"]==digest([client.tally_company,(client.tally_setup or {}).get("company_guid")]),
              "The connected Tally workspace changed. Start a new selection.")
    docs = (await db.scalars(select(Document).where(Document.tenant_id==tenant, Document.client_id==cid,
            Document.id.in_([d["id"] for d in group["documents"]]), Document.status!="archived"))).all()
    found = {d.id:d for d in docs}
    for d in group["documents"]:
        check(d["id"] in found and found[d["id"]].content_hash==d["hash"],
              "An original has changed or is unavailable. Create a new selection.")
    return client, found
