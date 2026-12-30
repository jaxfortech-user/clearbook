"""Approval snapshots, admission and last-mile fencing for Tally writes."""
import asyncio
import hashlib
import json
import re
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from datetime import date, datetime, timezone
from decimal import Decimal
from time import monotonic

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from app.core.database import AsyncSessionLocal
from app.models.client import Client
from app.models.company_policy import CompanyPolicy
from app.models.document import Document
from app.models.user import User
from app.models.voucher import Voucher
from app.models.tenant import Tenant
from app.models.subscription import Subscription
from app.services.subscriptions import require_active

_intent = ContextVar("posting_intent", default=None)


# How long one write waits for another Jaxfor task to let go of the same company or entry.
BUSY_WAIT = 8.0


class PostingBusy(Exception):
    """Another task held the record until the wait ran out. Nothing was sent to Tally."""
    def __init__(self):
        super().__init__("Another Jaxfor task is using this company. Nothing was sent to Tally, and it will be tried again.")


def lock_refused(error):
    return isinstance(error, DBAPIError) and (getattr(error.orig, "sqlstate", None) == "55P03" or "LockNotAvailable" in str(error))


def deny(reason):
    raise HTTPException(409, reason)


def require_actor(user, tenant):
    if not user or not user.is_active or not (
        (user.role == "ca_admin" and user.tenant_id == tenant)
        or (user.role == "super_admin" and user.tenant_id in (None, tenant))
    ):
        raise HTTPException(403, "A current authorised administrator is required to post.")


def binding(client):
    return [client.tenant_id, client.id, client.parent_client_id, client.connector_id,
            client.tally_company, (client.tally_setup or {}).get("company_guid"),
            client.tally_host, client.tally_port, client.tally_edu_mode, getattr(client, "tally_direct_mode", False), client.trn]


def stored_value(value):
    """One text form for a moment, whether or not the database column keeps a time zone."""
    if isinstance(value, datetime) and value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return str(value)


def digest(v, client, source, policy, approver):
    fields = ("id tenant_id client_id document_id replaces_voucher_id voucher_type "
              "declared_side voucher_number voucher_date party_name party_address narration "
              "currency ledger_entries approved_entries line_items bill_ref bill_party "
              "reference_invoice invoice_subtype stock_items delivery_notes receipt_notes "
              "logistics_mode dispatch_details accounting_context purchase_jobs created_by "
              "approved_by approved_at").split()
    values = {key: getattr(v, key, None) for key in fields}
    for key in ("amount", "tax_amount"):
        values[key] = str(Decimal(str(getattr(v, key, None) or 0)).quantize(Decimal("0.01")))
    evidence = None
    if source:
        evidence = [source.id, source.content_hash, source.extracted_data, source.corrections,
                    source.declared_side, source.accounting_review, source.source_document_id,
                    source.shared_source_hash]
    payload = [1, approver, values, binding(client), evidence,
               [policy.id, policy.revision, policy.policy] if policy else None]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=stored_value, allow_nan=False).encode()).hexdigest()


async def snapshot(db, v, client, approver, *, fence=False):
    if not client or not (getattr(client, "tally_setup", None) or {}).get("company_guid"):
        return None  # Local approvals without a verified destination cannot be dispatched.
    if (client.tenant_id, client.id) != (v.tenant_id, v.client_id):
        deny("The approved company scope changed.")
    source = None
    if v.document_id:
        query = select(Document).filter_by(id=v.document_id, tenant_id=v.tenant_id, client_id=v.client_id)
        source = (await db.execute(locked(query, fence))).scalar_one_or_none()
        if not source or source.status in ("archived", "failed"):
            deny("The approved source is unavailable.")
        if client.parent_client_id:
            from app.services.tally_workspaces import check_shared_source
            if fence and source.source_document_id:
                parent = select(Document).filter_by(id=source.source_document_id,
                    tenant_id=v.tenant_id, client_id=client.parent_client_id)
                if not (await db.execute(locked(parent, True))).scalar_one_or_none():
                    deny("The shared source is unavailable.")
            await check_shared_source(db, source)
    query = select(CompanyPolicy).filter_by(tenant_id=v.tenant_id, client_id=v.client_id,
                                           company_guid=client.tally_setup["company_guid"])
    policy = (await db.execute(locked(query, fence))).scalar_one_or_none()
    return {"version": 1, "actor": approver, "digest": digest(v, client, source, policy, approver)}


def locked(query, fence):
    return query.with_for_update(read=True, nowait=True) if fence else query


async def periods(db, client, days, fence=False):
    scopes = [client]
    if client.parent_client_id:
        q = select(Client).filter_by(id=client.parent_client_id, tenant_id=client.tenant_id)
        scopes.append((await db.execute(locked(q, fence))).scalar_one_or_none())
    for scope in scopes:
        if not scope or not scope.is_active:
            deny("The company or its parent is unavailable.")
        if scope.period_locked_until and any(day <= scope.period_locked_until for day in days):
            deny("A voucher or related stock date is in a locked period.")


async def require_firm(db, tenant_id, fence):
    firm = (await db.execute(locked(select(Tenant.is_active).filter_by(id=tenant_id), fence))).scalar_one_or_none()
    if not firm:
        raise HTTPException(403, "The posting firm is inactive or unavailable.")
    q = select(Subscription).filter_by(tenant_id=tenant_id).execution_options(populate_existing=True)
    require_active((await db.execute(locked(q, fence))).scalar_one_or_none())


async def require_workspace(db, saved):
    await periods(db, saved, [])
    await require_firm(db, saved.tenant_id, False)


async def admit(db, v, client, actor_id, *, fence=False, recovery=False):
    if not client or (v.tenant_id, v.client_id) != (client.tenant_id, client.id):
        deny("Company scope changed.")
    if not client.tally_company or not (client.tally_setup or {}).get("company_guid"):
        deny("Verify the destination company before posting.")
    days = [v.voucher_date]
    for note in (v.delivery_notes or []) + (v.receipt_notes or []):
        try:
            days.append(date.fromisoformat(str(note["date"])))
        except (KeyError, ValueError, TypeError):
            deny("Review the related stock date before posting.")
    await periods(db, client, days, fence)
    await require_firm(db, v.tenant_id, fence)
    async def account(identity):
        q = select(User).filter_by(id=identity)
        user = (await db.execute(locked(q, fence).execution_options(populate_existing=True))).scalar_one_or_none()
        require_actor(user, v.tenant_id)
    await account(actor_id)
    authority = v.posting_authority or {}
    if recovery and v.logistics_mode != "linked_notes" and not authority:
        if v.tally_company and v.tally_company != client.tally_company:
            deny("The previous posting belongs to a different company.")
        return  # pre-upgrade read-back only
    if not authority.get("actor") or not v.approved_at or not v.approved_entries:
        deny("Withdraw the unposted approval and review it again before dispatch.")
    if actor_id != authority["actor"]:
        await account(authority["actor"])
    if authority != await snapshot(db, v, client, authority["actor"], fence=fence):
        deny("Source, policy, accounting or destination changed. Review the approval again.")


@contextmanager
def intent(kind, identity, actor_id, attempt):
    token = _intent.set((kind, identity, actor_id, attempt))
    try:
        yield
    finally:
        _intent.reset(token)


def guard_master_values(root):
    current = _intent.get()
    if current and current[0] == "opening":
        return
    for node in root.iter():
        tag = node.tag.rsplit("}", 1)[-1].upper()
        if tag in {"BOOKSFROM", "STARTINGFROM"}:
            deny("Changing company dates requires an approved cutover.")
        if tag in {"OPENINGBALANCE", "OPENINGVALUE", "OPENINGRATE"}:
            zero = re.fullmatch(r"[+-]?0+(?:\.0+)?(?:\s+[^\s]+)?", (node.text or "").strip())
            if not zero or any(n.get("ACTION", "").casefold() == "alter" for n in root.iter()):
                deny("Changing opening balances requires an approved opening plan.")


async def opening_evidence(db, client, ids):
    result = {}
    for identity in ids:
        q = select(Document).filter_by(id=identity, tenant_id=client.tenant_id, client_id=client.id)
        doc = (await db.execute(locked(q, True))).scalar_one_or_none()
        if not doc or doc.status in ("failed", "archived"):
            deny("Opening evidence is unavailable.")
        data = [doc.content_hash, doc.extracted_data, doc.corrections, doc.shared_source_hash]
        result[identity] = hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()
    return result


@asynccontextmanager
async def dispatch_fence(client, node):
    """Take short shared locks after waiting for the PC.

    A concurrent task is given a moment to finish. Every try starts again from the saved records, holding nothing while
    it waits, so two tasks can never block each other and a real change is still refused."""
    current = _intent.get()
    if current is None and node is not None:
        deny("Missing financial write authority.")
    if current is None:
        # Independent master workflows can already hold a client lock in the
        # caller's transaction. Read committed state without taking a second lock.
        async with AsyncSessionLocal() as db:
            saved = await db.get(Client, client.id)
            if not saved or not saved.is_active or binding(saved) != binding(client):
                deny("The master destination changed.")
            await require_workspace(db, saved)
        yield
        return
    until = monotonic() + BUSY_WAIT
    while True:
        async with AsyncSessionLocal() as db:
            try:
                await _hold(db, client, node, current)
            except DBAPIError as error:
                if not lock_refused(error):
                    raise
                await db.rollback()
            else:
                yield
                return
        if monotonic() >= until:
            raise PostingBusy()
        await asyncio.sleep(.2)


async def _hold(db, client, node, current):
    kind, identity, actor, attempt = current
    q = select(Client).filter_by(id=client.id, tenant_id=client.tenant_id)
    saved = (await db.execute(locked(q, True))).scalar_one_or_none()
    if not saved or binding(saved) != binding(client):
        deny("The posting destination changed.")
    if kind == "opening":
        from app.models.tally_setup_job import TallySetupJob
        q = select(TallySetupJob).filter_by(id=identity, tenant_id=client.tenant_id,
            client_id=client.id, company_guid=saved.tally_setup["company_guid"])
        job = (await db.execute(locked(q, True))).scalar_one_or_none()
        if not job or job.state not in {"prepared", "running", "needs_attention"} or node is not None or job.payload != attempt:
            deny("Opening approval changed. Review the current opening plan.")
        data = job.payload
        if data.get("kind") == "company_opening":
            day = date.fromisoformat(data["cutover_date"])
            sources = data["source_document_ids"]
            reviewer = data.get("approved_by")
        elif data.get("kind") == "inventory_opening":
            day = date.fromisoformat(data["books_begin"])
            sources = [data["source_document_id"]]
            reviewer = data.get("approved_by")
        else:
            deny("Unknown opening operation.")
        await periods(db, saved, [day], True)
        await require_firm(db, saved.tenant_id, True)
        for email in {reviewer, actor}:
            if not email:
                deny("No opening approver recorded.")
            user = (await db.execute(locked(select(User).filter_by(email=email), True))).scalar_one_or_none()
            require_actor(user, saved.tenant_id)
        if not sources or data.get("opening_evidence") != await opening_evidence(db, saved, sources):
            deny("Review the opening evidence again before sending.")
    elif kind == "prepare":
        q = select(Voucher).filter_by(id=identity, tenant_id=client.tenant_id, client_id=client.id,
                                        updated_at=attempt)
        row = (await db.execute(locked(q, True))).scalar_one_or_none()
        if not row or row.status not in ("approved", "queued_for_tally") or node is not None:
            deny("The master preparation was superseded.")
        await admit(db, row, saved, actor, fence=True)
    elif kind == "voucher":
        q = select(Voucher).filter_by(id=identity, tenant_id=client.tenant_id, client_id=client.id,
                                    status="posting_to_tally", tally_post_attempt_id=attempt)
        row = (await db.execute(locked(q, True))).scalar_one_or_none()
        if not row or not attempt:
            deny("The posting claim is no longer current.")
        await admit(db, row, saved, actor, fence=True)
        if node is None and row.logistics_mode != "linked_notes":
            deny("Unexpected master import during posting.")
        if node is not None:
            if node.get("REMOTEID") == row.id and node.findtext("DATE") != row.voucher_date.strftime("%Y%m%d"):
                deny("The posting date changed.")
            remote = node.get("REMOTEID")
            steps = (row.tally_linked_posting or {}).get("steps", {})
            if row.logistics_mode == "linked_notes":
                if (steps.get(remote, {}).get("state") != "sending"
                        or steps[remote].get("date", "").replace("-", "") != node.findtext("DATE")):
                    deny("The linked step was not reserved.")
            elif remote != row.id:
                deny("The remote voucher identity changed.")
    elif kind == "inventory":
        from app.models.tally_setup_job import TallySetupJob
        from app.services.inventory_transformations import fingerprint, source_hash
        q = select(TallySetupJob).filter_by(id=identity, tenant_id=client.tenant_id,
            client_id=client.id, state="writing", company_guid=saved.tally_setup["company_guid"])
        job = (await db.execute(locked(q, True))).scalar_one_or_none()
        if (not job or job.request_key != attempt or fingerprint(job.payload) != attempt
                or job.payload["actor_id"] != actor or node is None or node.get("REMOTEID") != identity
                or node.findtext("DATE") != str(job.payload["plan"]["day"]).replace("-", "")):
            deny("The inventory approval changed.")
        user = (await db.execute(locked(select(User).filter_by(id=actor), True))).scalar_one_or_none()
        require_actor(user, client.tenant_id)
        await require_firm(db, client.tenant_id, True)
        q = select(Document).filter_by(id=job.payload["document_id"], tenant_id=client.tenant_id, client_id=client.id)
        doc = (await db.execute(locked(q, True))).scalar_one_or_none()
        if not doc or doc.status in ("failed", "archived") or source_hash(doc) != job.payload["source_hash"]:
            deny("The inventory source changed.")
    else:
        deny("Unknown write operation.")
    if node is not None:
        if (not node.get("REMOTEID") or [g.text for g in node.findall("GUID")] != [node.get("REMOTEID")]
                or len(node.findall("DATE")) != 1 or len(node.findall("EFFECTIVEDATE")) > 1):
            deny("Incomplete remote identity or ambiguous date.")
        days = [datetime.strptime(n.text or "", "%Y%m%d").date()
                for n in node if n.tag in ("DATE", "EFFECTIVEDATE")]
        if len(set(days)) != 1:
            deny("Effective date differs from the authorised date.")
        await periods(db, saved, days, True)
