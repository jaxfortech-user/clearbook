"""Durable change processing. Worker and HTTP never initiate Tally or AI requests."""
import asyncio
import json
import uuid
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select, text
from sqlalchemy.orm import load_only

from app.core.config import settings
from app.core.database import AsyncSessionLocal, get_db
from app.core.deps import get_current_user
from app.models.accounting_work import AccountingReview, DocumentRelationship
from app.models.bank_reconciliation import BankReconciliation, BankTransaction
from app.models.client import Client
from app.models.ledger import Ledger
from app.models.party import Party
from app.models.tally_setup_job import TallySetupJob
from app.models.document import Document
from app.models.voucher import Voucher
from app.services.continuous_checks import assess, IGNORED

log = logging.getLogger(__name__)
router = APIRouter()
SCOPE = "tenant_id=:tid AND client_id=:cid"


async def collect(db, client):
    async def rows(model, *criteria, columns=(), order=None):
        stmt = select(model).where(model.tenant_id==client.tenant_id,model.client_id==client.id,*criteria)
        if columns:
            stmt = stmt.options(load_only(*columns))
        if order:
            stmt = stmt.order_by(*order)
        return (await db.scalars(stmt)).all()

    docs = await rows(Document, Document.status!="archived",order=(Document.created_at.desc(),Document.id))
    vouchers = await rows(Voucher, Voucher.status.notin_(IGNORED),columns=(
        Voucher.id,Voucher.document_id,Voucher.client_id,Voucher.tenant_id,Voucher.status,
        Voucher.approved_entries,Voucher.ledger_entries,Voucher.tally_voucher_id,Voucher.tally_company,
        Voucher.tally_verification,Voucher.tally_verified_at,Voucher.stock_items,Voucher.voucher_type,
        Voucher.amount,Voucher.currency,Voucher.tax_amount,Voucher.accounting_context,
        Voucher.receipt_notes,Voucher.delivery_notes))
    links = await rows(DocumentRelationship,DocumentRelationship.state.in_(["confirmed","rejected","stale"]),columns=(
        DocumentRelationship.tenant_id,DocumentRelationship.client_id,DocumentRelationship.source_document_id,
        DocumentRelationship.related_document_id,DocumentRelationship.kind,DocumentRelationship.state,
        DocumentRelationship.source_locator,DocumentRelationship.source_fingerprint,DocumentRelationship.related_fingerprint,
        DocumentRelationship.reviewed_at))
    links = [link for link in links if link.state!="stale" or link.reviewed_at]
    reviews = await rows(AccountingReview,columns=(AccountingReview.tenant_id,AccountingReview.client_id,
                         AccountingReview.document_id,AccountingReview.issues,AccountingReview.state,AccountingReview.updated_at,
                         AccountingReview.reviewed_by,AccountingReview.source_reviewed_by,AccountingReview.confirmed_source_hash))
    banks = await rows(BankReconciliation,BankReconciliation.status!="archived")
    transactions = (await db.scalars(select(BankTransaction).join(BankReconciliation).where(
        BankTransaction.tenant_id==client.tenant_id,BankReconciliation.tenant_id==client.tenant_id,
        BankReconciliation.client_id==client.id,BankReconciliation.status!="archived"))).all()
    ledgers = await rows(Ledger,Ledger.is_active.is_(True))
    parties = await rows(Party)
    jobs = await rows(TallySetupJob,TallySetupJob.state!="verified",
                      TallySetupJob.company_guid==(client.tally_setup or {}).get("company_guid"))
    return client,docs,vouchers,links,reviews,banks,transactions,ledgers,parties,jobs


async def process_one(factory=AsyncSessionLocal):
    async with factory() as db, db.begin():
        # Claim a queue marker, then serialize relationship changes on the client.
        # Concurrent document edits use independent markers.
        row = (await db.execute(text("""
            SELECT q.tenant_id,q.client_id FROM validation_changes q
            LEFT JOIN company_validation v USING (tenant_id,client_id)
            WHERE (v.retry_at IS NULL OR v.retry_at<=now())
              AND q.change_id=(SELECT first.change_id FROM validation_changes first
                   WHERE (first.tenant_id,first.client_id)=(q.tenant_id,q.client_id)
                   ORDER BY first.created_at, first.change_id LIMIT 1)
            ORDER BY q.created_at LIMIT 1 FOR UPDATE OF q SKIP LOCKED
        """))).first()
        if not row:
            return False
        scope = dict(tid=row.tenant_id,cid=row.client_id)
        if not await db.scalar(text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 73))"),
                               {"key":str(tuple(row))}):
            return False
        await db.execute(text("""INSERT INTO company_validation(tenant_id,client_id)
                              VALUES (:tid,:cid) ON CONFLICT DO NOTHING"""),scope)
        try:
            async with db.begin_nested():
                # Delete before reading inputs. A rollback restores every marker.
                # Use NOWAIT to avoid waiting on another worker's candidate.
                await db.execute(text("SELECT change_id FROM validation_changes WHERE "+SCOPE+
                                      " FOR UPDATE NOWAIT"),scope)
                await db.execute(text("DELETE FROM validation_changes WHERE "+SCOPE),scope)
                client = await db.scalar(select(Client).where(Client.tenant_id==row.tenant_id,Client.id==row.client_id)
                                         .with_for_update(key_share=True,nowait=True))
                if not client or not client.is_active:
                    await db.execute(text("DELETE FROM company_validation WHERE "+SCOPE),scope)
                    return True
                inputs = await collect(db,client)
                from app.services.relationship_sync import synchronize
                batch = await synchronize(db,client,sorted(inputs[1],key=lambda d:(d.created_at,d.id)))
                await db.flush()
                # Only our own suggestion writes. Concurrent source edits have independent XIDs.
                await db.execute(text("DELETE FROM validation_changes WHERE "+SCOPE+
                                      " AND change_id=txid_current()"),scope)
                result = await asyncio.to_thread(assess,*inputs,batch=batch)
                from app.services.decision_jobs import schedule
                from app.services.policy_evidence import recheck
                result["policy_discovery"] = await recheck(db,client,inputs[1])
                result["resolution_version"]=5
                result["generation"]=uuid.uuid4().hex
                await schedule(db,client,inputs[1],inputs[4],inputs[2],result)
                await db.execute(text("""UPDATE company_validation SET result=cast(:result AS jsonb),
                    checked_at=clock_timestamp(), release=:release, failures=0, retry_at=NULL WHERE """+SCOPE),
                    dict(**scope,result=json.dumps(result,allow_nan=False),release=settings.RELEASE_SHA))
        except Exception as exc:
            log.error("Continuous validation deferred for %s (%s)",row.client_id,type(exc).__name__)
            await db.execute(text("""UPDATE company_validation SET failures=failures+1, result=NULL,
                retry_at=clock_timestamp()+make_interval(secs=>least(900,5*power(2,least(failures,8)))::int)
                WHERE """+SCOPE),scope)
        return True


async def queue_legacy_reports(factory=AsyncSessionLocal):
    # An old API instance may have consumed migration markers before shutdown.
    # Refresh old summaries on startup without duplicating pending work.
    async with factory() as db, db.begin():
        await db.execute(text("""
            INSERT INTO validation_changes(tenant_id,client_id)
            SELECT c.tenant_id,c.id FROM clients c
            LEFT JOIN company_validation v ON v.tenant_id=c.tenant_id AND v.client_id=c.id
            WHERE c.is_active AND c.tenant_id IS NOT NULL
              AND ((v.result->>'resolution_version') IS DISTINCT FROM '5' OR (v.result->'policy_discovery'->>'discovery_version') IS DISTINCT FROM '15')
              AND NOT EXISTS (SELECT 1 FROM validation_changes q
                              WHERE q.tenant_id=c.tenant_id AND q.client_id=c.id)
            ON CONFLICT DO NOTHING
        """))


async def due_checks(factory=AsyncSessionLocal):
    """Age balances and retry stale catalogs even in quiet workspaces."""
    async with factory() as db, db.begin():
        await db.execute(text("""
            INSERT INTO validation_changes(tenant_id,client_id)
            SELECT c.tenant_id,c.id FROM clients c
            JOIN company_validation v ON v.tenant_id=c.tenant_id AND v.client_id=c.id
            WHERE c.is_active AND (v.checked_at < now()-interval '6 hours'
              OR (c.tally_company IS NOT NULL AND v.checked_at < now()-interval '30 minutes'
                  AND (v.result->'master_health'->>'complete')='false')
              OR (v.checked_at < now()-interval '5 minutes'
                  AND (v.result->'master_health'->>'complete')='true'
                  AND (c.tally_last_sync IS NULL OR c.tally_last_sync < now()-interval '6 hours')))
            AND NOT EXISTS (SELECT 1 FROM validation_changes q
                            WHERE q.tenant_id=c.tenant_id AND q.client_id=c.id)
            ORDER BY v.checked_at LIMIT 100 ON CONFLICT DO NOTHING
        """))


async def worker():
    initialized=False
    next_check=0
    while True:
        try:
            if not initialized:
                await queue_legacy_reports()
                initialized=True
            now=asyncio.get_running_loop().time()
            if now>=next_check:
                await due_checks()
                next_check=now+300
            if await process_one():
                continue
        except Exception as exc:
            log.error("Continuous validation queue unavailable (%s)",type(exc).__name__)
        await asyncio.sleep(4)


@router.get("/{client_id}/continuous-validation")
async def dashboard(client_id:str, response:Response, offset:int=Query(0,ge=0),
                    db=Depends(get_db),user=Depends(get_current_user)):
    response.headers["Cache-Control"]="private, no-store"
    if not user.tenant_id or user.role not in ("ca_admin","ca_staff"):
        raise HTTPException(403,"Use a firm accounting account.")
    scope = dict(tid=user.tenant_id,cid=client_id)
    # One statement for access, freshness and data. Never return an outdated pass.
    row = (await db.execute(text("""
        SELECT v.checked_at,v.failures,v.retry_at,v.release,c.connector_id,c.tally_company,
          (SELECT jsonb_object_agg(action,info) FROM (
              SELECT DISTINCT ON (action) action,jsonb_build_object('state',state,'at',updated_at,
                'wait',result->>'wait_reason','attempts',attempts) info
              FROM accounting_jobs j WHERE tenant_id=:tid AND client_id=:cid AND action IN ('catalog_read','master_discovery','master_setup')
                AND (action!='master_setup' OR EXISTS (
                    SELECT 1 FROM tally_setup_jobs b WHERE b.tenant_id=c.tenant_id AND b.client_id=c.id
                    AND b.company_guid=c.tally_setup->>'company_guid' AND b.id=j.target_id
                    AND b.payload->>'company'=c.tally_company))
              ORDER BY action,created_at DESC,id DESC
          ) recent) AS jobs,
          (SELECT jsonb_build_object('state',s.state,'at',s.updated_at,
                   'steps',jsonb_array_length(s.payload::jsonb->'children'),
                   'verified',(SELECT count(*) FROM tally_setup_jobs child
                     WHERE child.client_id=c.id AND child.tenant_id=c.tenant_id
                     AND child.company_guid=s.company_guid AND child.state='verified'
                     AND s.payload::jsonb->'children' ? child.id))
           FROM tally_setup_jobs s WHERE s.tenant_id=c.tenant_id AND s.client_id=c.id
             AND s.company_guid=c.tally_setup->>'company_guid'
             AND s.payload->>'kind'='automatic_setup' AND s.payload->>'company'=c.tally_company
           ORDER BY s.created_at DESC,s.id DESC LIMIT 1) AS batch,
          (SELECT jsonb_object_agg(target_id,state) FROM accounting_jobs a
           WHERE a.tenant_id=c.tenant_id AND a.client_id=c.id AND action='statement_draft'
           AND a.request_key='statement:'||(v.result->'setup_plan'->'statements'->a.target_id->>'token')
          ) AS statement_jobs,
          (SELECT count(*) FROM accounting_jobs WHERE tenant_id=:tid AND client_id=:cid
             AND action='decision_prepare' AND state IN ('queued','running','retry')) AS preparing,
          EXISTS(SELECT 1 FROM validation_changes WHERE tenant_id=:tid AND client_id=:cid) AS dirty,
          v.result - 'findings' - 'decision_graph' - 'generation' - 'policy_discovery' AS summary,jsonb_array_length(v.result->'findings') AS total,
          (SELECT jsonb_agg(f.item ORDER BY f.idx) FROM jsonb_array_elements(v.result->'findings')
           WITH ORDINALITY f(item,idx) WHERE idx>:offset AND idx<=:offset+20) AS findings
        FROM clients c LEFT JOIN company_validation v ON (c.tenant_id,c.id)=(v.tenant_id,v.client_id)
        WHERE c.tenant_id=:tid AND c.id=:cid AND c.is_active
    """),dict(**scope,offset=offset))).first()
    if not row:
        raise HTTPException(404,"Company unavailable.")
    if row.failures:
        return dict(state="retrying",retry_at=row.retry_at)
    if row.dirty or not row.summary or row.summary.get("resolution_version")!=5:
        return dict(state="pending")
    for key,statement in row.summary.get("setup_plan",{}).get("statements",{}).items():
        state = (row.statement_jobs or {}).get(key)
        statement["queued"] = state in ("queued","running","retry")
        statement["attention"] = state=="needs_attention"
    from app.core.tally_tunnel import tunnel_manager
    pc = bool(row.connector_id and tunnel_manager.is_connected(row.connector_id))
    alive = pc and tunnel_manager.tally_alive(row.connector_id)
    connection = dict(pc=pc, tally=alive, assigned=bool(row.connector_id),
                      company=tunnel_manager.company_open(row.connector_id,row.tally_company) if alive else None,
                      batch=row.batch,discovery=(row.jobs or {}).get("master_discovery"),
                      execution=(row.jobs or {}).get("master_setup"),refresh=(row.jobs or {}).get("catalog_read"),preparing=row.preparing)
    return dict(state="checked",checked_at=row.checked_at,release=row.release,connection=connection,
                total=row.total,findings=row.findings or [],**row.summary)

@router.post("/{client_id}/continuous-validation/statements/{document_id}/{token}")
async def create_statement_draft(client_id:str, document_id:str, token:str,
                                 db=Depends(get_db), user=Depends(get_current_user)):
    from app.services.statement_drafts import save_statement
    client = await db.scalar(select(Client).filter_by(id=client_id,tenant_id=user.tenant_id,
                                                      is_active=True).with_for_update())
    if not client or not user.tenant_id:
        raise HTTPException(404,"Company unavailable.")
    return await save_statement(db,client,user,document_id,token)
