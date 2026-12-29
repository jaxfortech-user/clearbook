"""Project selected receipts for review only. Tally remains authoritative at posting."""
from collections import defaultdict
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import select

from app.models.accounting_work import AccountingJob, AccountingReview
from app.models.client import Client
from app.models.document import Document
from app.models.voucher import Voucher
from app.services.trading_details import linked_note_plan


def purchase_dependencies(purchases, sales):
    """Return required voucher IDs per sale, or reject the entire insufficient plan."""
    from app.services.linked_tally import details_for
    receipts = defaultdict(list)
    for purchase in purchases:
        for note in linked_note_plan(purchase.id, details_for(purchase)):
            day = note['details']['date'].replace('-', '')
            for line in note['items']:
                key = (line['name'], line['godown'], line.get('batch') or 'Primary Batch', line['per'])
                receipts[key].append((day, purchase.id, Decimal(line['quantity'])))
    for rows in receipts.values():
        rows.sort()

    demand = defaultdict(Decimal)
    available = {}
    events = []
    required = {sale_id: set() for sale_id in sales}
    for sale_id, snapshot in sales.items():
        if not snapshot:
            raise HTTPException(409, 'Refresh stock checks before approving these sales.')
        for row in snapshot:
            day, key = row['day'], tuple(row['key'])
            balance = Decimal(row['available'])
            available[day, key] = min(balance, available.get((day, key), balance))
            events.append((day, key, sale_id, Decimal(row['quantity'])))
    for day, key, sale_id, quantity in sorted(events):
        demand[key] += quantity
        missing = demand[key] - available[day, key]
        for receipt_day, purchase_id, received in receipts[key]:
            if receipt_day > day or missing <= 0:
                break
            missing -= received
            required[sale_id].add(purchase_id)
        if missing > 0:
            raise HTTPException(409, f"Short by {missing} {key[3]} of {key[0]} at {key[1]} "
                f"on {day[:4]}-{day[4:6]}-{day[6:]}. Include the matching earlier purchases or review stock.")
    return required


async def pending_receipts(db, client):
    from app.services.accounting_pipeline import proposal_fingerprint
    rows = (await db.execute(select(Voucher, Document, AccountingReview)
        .join(Document, Document.id == Voucher.document_id)
        .join(AccountingReview, AccountingReview.document_id == Document.id)
        .where(Voucher.tenant_id == client.tenant_id, Voucher.client_id == client.id,
               Document.tenant_id == client.tenant_id, Document.client_id == client.id,
               AccountingReview.tenant_id == client.tenant_id, AccountingReview.client_id == client.id,
               AccountingReview.voucher_id == Voucher.id, AccountingReview.state == 'ready_for_review',
               Document.status != 'archived', Voucher.voucher_type == 'Purchase',
               Voucher.logistics_mode == 'linked_notes', Voucher.status.in_(['draft','pending_approval'])))).all()
    return [v for v, doc, review in rows if review.fingerprint == proposal_fingerprint(doc, v, client)]


async def purchase_wait_message(db, voucher):
    """A withdrawn or failed prerequisite cannot authorize a sale. Retries keep the same IDs."""
    ids = getattr(voucher, 'purchase_jobs', None)
    if not ids:
        return None
    rows = (await db.execute(select(AccountingJob, Voucher, Client)
        .join(Voucher, Voucher.id == AccountingJob.target_id)
        .join(Client, Client.id == Voucher.client_id)
        .where(AccountingJob.id.in_(ids), AccountingJob.action == 'post',
               Client.tenant_id == voucher.tenant_id,
               AccountingJob.tenant_id == voucher.tenant_id, AccountingJob.client_id == voucher.client_id,
               Voucher.tenant_id == voucher.tenant_id, Voucher.client_id == voucher.client_id,
               Voucher.voucher_type == 'Purchase', Voucher.logistics_mode == 'linked_notes'))).all()
    if len(rows) != len(ids):
        raise HTTPException(409, 'A required purchase is unavailable. Withdraw the sale and review the batch.')
    # A resumed purchase has a newer job than the one saved with the sale.
    resumed = set((await db.execute(select(AccountingJob.target_id).where(AccountingJob.tenant_id == voucher.tenant_id,
        AccountingJob.action == 'post', AccountingJob.target_id.in_([p.id for _, p, _ in rows]),
        AccountingJob.state.in_(['running','queued','retry'])))).scalars().all())
    waiting = []
    for job, purchase, client in rows:
        ref = purchase.bill_ref or purchase.id
        if job.state == 'cancelled' or purchase.status in ('draft','pending_approval','rejected','cancelled_in_tally'):
            raise HTTPException(409, f'Purchase {ref} was withdrawn or changed. Withdraw and review the sale.')
        if purchase.status in ('synced_to_tally','posted_to_tally') and purchase.tally_verified_at:
            linked = purchase.tally_linked_posting or {}
            verification = purchase.tally_verification or {}
            checks = verification.get('checks') or {}
            guid = (client.tally_setup or {}).get('company_guid')
            if not (guid and linked.get('company_guid') == guid and linked.get('verified') is True
                    and verification.get('verified') is True and checks.get('stock_moved_once') is True
                    and checks.get('all_native_notes_verified') is True):
                raise HTTPException(409, f'Verify receipt and stock movement for {ref} in this Tally company.')
            continue
        if job.state not in ('running','queued','retry') and purchase.id not in resumed:
            raise HTTPException(409, f'Purchase {ref} needs attention. Verify it before resuming this sale.')
        waiting.append(ref)
    return 'Awaiting verified purchases: ' + ', '.join(sorted(waiting)) if waiting else None
