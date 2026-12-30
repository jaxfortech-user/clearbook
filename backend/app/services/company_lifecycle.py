"""Archive, restore and permanently erase one company.

Archiving hides a company and keeps everything. Erasing removes one archived company's rows and files. A real company
cannot be erased while its records must be kept, and a legal hold stops both kinds.
"""
from datetime import date, datetime
from graphlib import TopologicalSorter
import asyncio
import logging

from fastapi import HTTPException
from sqlalchemy import MetaData, String, and_, cast, delete, func, literal, or_, select

from app.core.config import settings
from app.models.client import Client
from app.models.company_erasure import CompanyErasure
from app.models.document import Document
from app.models.voucher import Voucher
from app.services.audit_service import log

logger = logging.getLogger(__name__)
KEEP_YEARS = 7  # after the tax period ends, which can be up to a year after the entry


def live(column, tenant_id=None):
    """Rows of companies that are not archived. Rows with no company stay visible."""
    companies = select(Client.id).where(Client.is_active.is_(True))
    if tenant_id:
        companies = companies.where(Client.tenant_id == tenant_id)
    return or_(column.is_(None), column.in_(companies))


def file_key(tenant_id, client, name):
    """Test companies keep files in their own folder, so storage can allow permanent removal there only."""
    folder = "documents/test" if getattr(client, "is_test", None) else "documents"
    return f"{folder}/{tenant_id}/{client.id if client else 'unassigned'}/{name}"


def require_admin(user, client):
    if user.role != "ca_admin" or not user.tenant_id:
        raise HTTPException(403, "Only a CA admin can archive, restore or erase a company.")
    if not client or client.tenant_id != user.tenant_id or client.parent_client_id:
        raise HTTPException(404, "Company not found")


async def locked(db, client_id, user):
    client = (await db.execute(select(Client).where(Client.id == client_id)
        .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    require_admin(user, client)
    return client


async def family(db, client):
    """The company and its workspaces on other Tally PCs."""
    return [client, *(await db.execute(select(Client).where(Client.tenant_id == client.tenant_id,
                                                           Client.parent_client_id == client.id))).scalars().all()]


async def stop_if_busy(db, ids):
    """Never pull a company out from under a posting run or a running job."""
    from app.models.accounting_work import AccountingJob
    from app.models.posting_run import PostingRun
    if (await db.execute(select(PostingRun.id).where(PostingRun.client_id.in_(ids), PostingRun.state == "running").limit(1))).first():
        raise HTTPException(409, "This company is posting to Tally. Wait until it finishes.")
    if (await db.execute(select(Voucher.id).where(Voucher.client_id.in_(ids), Voucher.status.in_(
            ("queued_for_tally", "posting_to_tally"))).limit(1))).first():
        raise HTTPException(409, "An entry of this company is on its way to Tally. Wait until it finishes.")
    jobs = (await db.execute(select(AccountingJob).where(AccountingJob.client_id.in_(ids),
        AccountingJob.state.in_(("queued", "running", "retry"))).with_for_update())).scalars().all()
    now = datetime.utcnow()
    if any(job.state == "running" and job.lease_until and job.lease_until > now for job in jobs):
        raise HTTPException(409, "Jaxfor is still working on this company's documents. Try again in a minute.")


async def archive(db, client_id, user):
    client = await locked(db, client_id, user)
    if client.is_active:
        members = await family(db, client)
        await stop_if_busy(db, [c.id for c in members])
        for member in members:
            member.is_active, member.updated_at = False, datetime.utcnow()
        await log(db, "client", client.id, "client_archived", client_id=client.id, actor=user.email, tenant_id=client.tenant_id,
                  details={"name": client.name, "records_retained": True})
        await db.commit()
    return client


async def trn_in_use(db, tenant_id, trn, exclude=None):
    if not trn:
        return None
    query = select(Client.name).where(Client.tenant_id == tenant_id, Client.trn == trn, Client.is_active.is_(True),
                                      Client.parent_client_id.is_(None))
    return (await db.execute(query.where(Client.id != exclude) if exclude else query)).scalars().first()


async def restore(db, client_id, user):
    from app.services.subscriptions import check_capacity
    client = await locked(db, client_id, user)
    if not client.is_active:
        other = await trn_in_use(db, client.tenant_id, client.trn, client.id)
        if other:
            raise HTTPException(409, f"{other} already uses this TRN. Archive it first, then restore this company.")
        await check_capacity(db, client.tenant_id, Client)
        for member in await family(db, client):
            member.is_active, member.updated_at = True, datetime.utcnow()
        await log(db, "client", client.id, "client_restored", client_id=client.id, actor=user.email,
                  tenant_id=client.tenant_id, details={"name": client.name})
        await db.commit()
    return client


def same_name(client, typed):
    return " ".join(str(typed or "").split()) == " ".join(client.name.split())


async def mark_test(db, client_id, name, user):
    """One time only, for a company added before Jaxfor asked."""
    client = await locked(db, client_id, user)
    if client.is_test is not None:
        raise HTTPException(409, "This company was already marked when it was added, and that cannot be changed.")
    if not same_name(client, name):
        raise HTTPException(422, "Type the company name exactly as shown.")
    client.is_test = True
    await log(db, "client", client.id, "client_marked_test", client_id=client.id, actor=user.email,
              tenant_id=client.tenant_id, details={"name": client.name})
    await db.commit()
    return client


async def preview(db, client):
    """What erasing would remove, and every reason it may not happen."""
    from app.models.party import Party
    ids = [c.id for c in await family(db, client)]
    async def count(model, *where):
        return (await db.execute(select(func.count()).select_from(model).where(model.client_id.in_(ids), *where))).scalar_one()
    sent = or_(Voucher.tally_verified_at.is_not(None), Voucher.status.in_(("synced_to_tally", "posted_to_tally", "approved")))
    counts = dict(documents=await count(Document), vouchers=await count(Voucher), parties=await count(Party))
    in_tally = await count(Voucher, Voucher.tally_verified_at.is_not(None))
    holds = await count(Document, Document.legal_hold.is_(True))
    blocked = []
    if client.is_active:
        blocked.append("Archive this company first.")
    if holds:
        blocked.append(f"{holds} document{'s are' if holds != 1 else ' is'} on legal hold.")
    keep = None
    if not client.is_test:
        documents = (await db.execute(select(func.max(Document.retention_until)).where(Document.client_id.in_(ids)))).scalar_one()
        entry = (await db.execute(select(func.max(Voucher.voucher_date)).where(Voucher.client_id.in_(ids), sent))).scalar_one()
        dates = [d for d in (documents, date(entry.year + KEEP_YEARS + 1, 12, 31) if entry else None) if d]
        keep = max(dates) if dates else None
        if keep and keep >= date.today():
            blocked.append(f"Its records must be kept until {keep.day} {keep:%B %Y}.")
    return dict(id=client.id, name=client.name, trn=client.trn or "", is_test=client.is_test, archived=not client.is_active,
                counts=counts, in_tally=in_tally, blocked=blocked, keep_until=keep.isoformat() if keep else None)


def delete_order(metadata):
    parents = {t.name: {fk.column.table.name for fk in t.foreign_keys} - {t.name} for t in metadata.tables.values()}
    return [metadata.tables[k] for name in reversed(list(TopologicalSorter(parents).static_order()))
            for k in metadata.tables if metadata.tables[k].name == name]


def company_rows(metadata, ids):
    """A condition for every table that holds this company's rows, read from the live database.

    A table added later is covered as soon as it has a client_id or points to a table that has one."""
    found = {}
    for table in reversed(delete_order(metadata)):
        if table.name == "company_erasures":
            continue
        if table.name == "clients":
            found[table] = table.c.id.in_(ids)
        elif "client_id" in table.c:
            found[table] = table.c.client_id.in_(ids)
        else:
            links = []
            for constraint in table.foreign_key_constraints:
                parent = constraint.elements[0].column.table
                if parent in found:
                    match = and_(*[e.column == table.c[e.parent.name] for e in constraint.elements])
                    links.append(select(literal(1)).select_from(parent).where(match, found[parent]).correlate(table).exists())
            if links:
                found[table] = or_(*links)
    return found


async def erase(db, client_id, name, user):
    client = await locked(db, client_id, user)
    plan = await preview(db, client)
    if plan["blocked"]:
        raise HTTPException(409, "This company cannot be erased. " + " ".join(plan["blocked"]))
    if not same_name(client, name):
        raise HTTPException(422, "Type the company name exactly as shown.")
    ids = [c.id for c in await family(db, client)]
    await stop_if_busy(db, ids)
    documents = (await db.execute(select(Document.id, Document.s3_key).where(Document.client_id.in_(ids)))).all()
    shared = set((await db.execute(select(Document.s3_key).where(Document.s3_key.in_([k for _, k in documents if k]),
        or_(Document.client_id.is_(None), Document.client_id.not_in(ids))))).scalars().all())
    record = CompanyErasure(tenant_id=client.tenant_id, company_id=client.id, company_name=client.name, was_test=bool(client.is_test),
                            actor=user.email, counts={**plan["counts"], "in_tally": plan["in_tally"]},
                            files=sorted({k for _, k in documents if k} - shared))
    record.files_state = "pending" if record.files else "removed"
    tenant = client.tenant_id
    metadata = MetaData()
    connection = await db.connection()
    await connection.run_sync(lambda sync: metadata.reflect(bind=sync))
    rows = company_rows(metadata, ids)
    # Accuracy test runs keep copies of the documents they used, and belong to the firm, not the company.
    runs = next((t for t in metadata.tables.values() if t.name == "validation_runs"), None)
    if runs is not None and documents:
        mine = {d for d, _ in documents}
        for key, sources in (await db.execute(select(runs.c.id, cast(runs.c.sources, String)).where(runs.c.tenant_id == tenant))).all():
            if any(d in (sources or "") for d in mine):
                await db.execute(delete(runs).where(runs.c.id == key))
    db.expunge_all()
    db.add(record)
    await db.flush()
    for table in delete_order(metadata):
        if table in rows:
            await db.execute(delete(table).where(rows[table]))
    # Delete triggers leave work notes behind. Clear them, then prove that nothing of this company remains.
    for table in delete_order(metadata):
        if table in rows:
            await db.execute(delete(table).where(rows[table]))
    left = [t.name for t, where in rows.items() if (await db.execute(select(func.count()).select_from(t).where(where))).scalar_one()
            and t.name != "validation_changes"]
    if left:
        await db.rollback()
        logger.error("Company erase stopped, rows remain in %s", ", ".join(left))
        raise HTTPException(409, "Nothing was erased, because some records could not be removed. Contact support.")
    await log(db, "client", record.id, "company_erased", actor=user.email, tenant_id=tenant,
              details={"name": record.company_name, "test": record.was_test, "counts": record.counts})
    await db.commit()
    return await remove_files(db, record)


def _s3():
    from app.api.v1.documents import _s3_client
    return _s3_client()


def _remove(keys):
    """(keys not removed, keys whose earlier versions remain). Storage permissions decide what is possible."""
    s3, bucket = _s3(), settings.S3_BUCKET_NAME
    failed, versioned = set(), set()
    for start in range(0, len(keys), 1000):
        part = keys[start:start + 1000]
        answer = s3.delete_objects(Bucket=bucket, Delete={"Objects": [{"Key": k} for k in part]})
        failed |= {e["Key"] for e in answer.get("Errors", [])}
        versioned |= {d["Key"] for d in answer.get("Deleted", []) if d.get("DeleteMarker") or d.get("DeleteMarkerVersionId")}
    versioned -= failed
    for folder in sorted({k.rsplit("/", 1)[0] + "/" for k in versioned}):
        try:
            for page in s3.get_paginator("list_object_versions").paginate(Bucket=bucket, Prefix=folder):
                old = [dict(Key=r["Key"], VersionId=r["VersionId"]) for r in page.get("Versions", []) + page.get("DeleteMarkers", [])
                       if r["Key"] in versioned]
                if old:
                    errors = s3.delete_objects(Bucket=bucket, Delete={"Objects": old}).get("Errors", [])
                    if errors:
                        raise PermissionError(errors[0].get("Code"))
        except Exception as error:
            logger.warning("Earlier file versions remain under one company folder: %s", type(error).__name__)
        else:
            versioned = {k for k in versioned if not k.startswith(folder)}
    return failed, versioned


async def remove_files(db, record):
    """Runs after the records are gone, and can be repeated. A storage fault never brings the company back."""
    if record.files:
        try:
            failed, remaining = await asyncio.to_thread(_remove, list(record.files))
        except Exception as error:
            logger.warning("Company files were not removed: %s", type(error).__name__)
            failed, remaining = set(record.files), set()
        record.files = sorted(failed | remaining)
        record.files_state = "pending" if failed else "recoverable" if remaining else "removed"
        record.updated_at = datetime.utcnow()
        await db.commit()
    return record


FILES = {"removed": "Its files are gone for good.",
         "recoverable": "Its files are gone from Jaxfor, but AWS still keeps an earlier copy of {n}. The server is not allowed to remove those.",
         "pending": "{n} could not be removed from storage yet. Try again, or ask your AWS administrator."}


def erasure_view(record):
    n = len(record.files or [])
    return dict(id=record.id, name=record.company_name, was_test=record.was_test, by=record.actor, at=record.created_at.isoformat(),
                counts=record.counts, files_state=record.files_state, files_left=n,
                files_message=FILES[record.files_state].format(n=f"{n} file{'' if n == 1 else 's'}"))
