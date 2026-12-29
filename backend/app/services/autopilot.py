"""Shared, read-only decision projection. No model calls, Tally writes or approval state."""
from collections import Counter
from hashlib import sha256
import json

from sqlalchemy import select

from app.models.accounting_work import AccountingReview
from app.models.audit_log import AuditLog
from app.models.document import Document
from app.models.voucher import Voucher
from app.services.review_controls import structured_issues


def digest(parts):
    return sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


def describe(issue):
    subject = issue.get("subject")
    if issue["code"] == "ledger_missing" and subject:
        return (f"Which Tally account should represent {subject}?",
                "Check the company’s existing accounts first. Propose a new ledger only if there is no suitable match.")
    if issue["code"] == "company_policy":
        if subject == "tax_registration":
            return ("Is this company registered for VAT?",
                    "Confirm it once in the company accounting policy. The answer applies to every document listed here.")
        return ("Do the Tally settings or the company policy need correcting?",
                "Compare them once in the company accounting policy. The answer applies to every document listed here.")
    return {
        "extraction_evidence": ("Check the original document",
            "Compare the flagged value with the original page. Correct it only when the source supports the change."),
        "tally_setup": ("Check company setup",
            "Compare the proposed master with the connected company before making a change."),
        "inventory_decision": ("Check the stock item and location",
            "Compare the product code, unit and warehouse with the company catalog."),
        "bank_reconciliation": ("Match the statement",
            "Compare the account, direction, date and amount. Check for duplicate movements."),
        "accounting_decision": ("Check the accounting treatment",
            "Compare the proposed accounts and amounts with the source and company policy."),
        "supporting_evidence": ("Find the supporting record",
            "Check the related source and reference before using this document."),
    }.get(issue["category"], ("Review the latest check", "Open the document to see what needs attention."))


async def project(db, client, selection, state, category):
    # Keep the queue's state expression, destination and sort order, across all pages.
    query = selection.with_only_columns(
        Document.id, Document.file_name, Document.updated_at, state.label("state"),
        AccountingReview.issues, AccountingReview.state.label("review_state"), Document.status,
        Voucher.updated_at.label("voucher_time"), Voucher.status.label("voucher_status"),
        maintain_column_froms=True
    ).order_by(Document.created_at.desc(), Document.id)
    groups, counts, source_versions = {}, Counter(), []
    for position, row in enumerate((await db.execute(query)).all()):
        counts[row.state] += 1
        source_versions.append((row.id, row.updated_at))
        if row.state != "needs_attention":
            continue
        issues = structured_issues([i for i in row.issues or [] if isinstance(i, dict)], category)
        if row.status in ("failed", "uploaded", "processing"):
            issues = [dict(code="source_failed", category="extraction_evidence",
                           message="Extraction stopped. Check the original file and the latest processing result.")]
        elif row.review_state in ("ready_for_review", "awaiting_purchase"):
            issues = [dict(code="proposal_changed", category="workflow_review",
                           message="Refresh checks before reviewing this proposal again.")]
        if row.voucher_status in ("verification_failed","posted_to_tally","synced_to_tally","approved","posting_to_tally","queued_for_tally"):
            issues = [dict(code="verification_failed", category="workflow_review",
                           message="Check the existing Tally entry before retrying.")]
        if not issues:
            issues = [dict(code="check_latest", category="workflow_review",
                           message="The latest check needs review. Inspect the source and job result.")]
        for issue in issues:
            # Never infer shared identity from similar prose, filenames, totals or field names.
            subject = issue.get("subject")
            shared = (issue["code"] in ("ledger_missing", "company_policy") and isinstance(subject, str)
                      and subject.strip() and issue["category"] == "tally_setup")
            identity = [client.tenant_id, client.id, issue["category"], issue["code"],
                        issue.get("fields"), subject, issue.get("purchase_documents")]
            if not shared:
                identity.extend([row.id, issue["message"]])
            key = digest(identity)
            title, guidance = describe(issue)
            task = groups.setdefault(key, dict(id=key, code=issue["code"], category=issue["category"],
                title=title, guidance=guidance, message=issue["message"], documents={}, revisions=[]))
            task["documents"][row.id] = dict(id=row.id, file=row.file_name, position=position)
            task["revisions"].append((row.id, row.updated_at, issue, row.voucher_time))
    for task in groups.values():
        task["documents"] = list(task["documents"].values())
        task["version"] = digest([task["id"], client.updated_at, task.pop("revisions")])
    priority = {"extraction_evidence": 0, "tally_setup": 1, "inventory_decision": 2}
    tasks = sorted(groups.values(), key=lambda t: (priority.get(t["category"], 3), -len(t["documents"]), t["id"]))
    return dict(company_id=client.id, counts={**counts, "all": len(source_versions)},
                source_version=digest(source_versions), tasks=tasks)


def audit_scope(client):
    return select(AuditLog).where(AuditLog.tenant_id == client.tenant_id, AuditLog.client_id == client.id)


async def annotate(db, client, tasks):
    if not tasks:
        return
    # Threads are advisory. Never suppress a blocker, rewrite a review or grant posting rights.
    rows = (await db.execute(audit_scope(client).where(
        AuditLog.entity_type == "review_question",
        AuditLog.action.in_(("review_requested", "review_answered"))
    ).order_by(AuditLog.created_at.desc(), AuditLog.id.desc()))).scalars()
    by_key = {t["id"]: t for t in tasks}
    for row in rows:
        data = row.details or {}
        task = by_key.get(data.get("task"))
        if task and task["version"] == data.get("version") and "thread" not in task:
            task["thread"] = dict(id=row.id, question=data["question"], requested_by=data["requested_by"],
                                  answer=data.get("answer"), answered_by=row.actor if data.get("answer") else None)
