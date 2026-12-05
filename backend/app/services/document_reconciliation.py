"""Source-note completion reconciles eligible drafts through one shared allocator."""
from datetime import datetime
from sqlalchemy import select
from app.models.document import Document
from app.models.voucher import Voucher
from app.services.delivery_allocation import allocate_delivery_notes

async def reconcile_source_note(db, doc):
    if doc.document_type not in ("delivery_note", "receipt_note", "grn") or not doc.client_id: return
    purchase = doc.document_type in ("receipt_note", "grn")
    rows = (await db.execute(select(Voucher).where(Voucher.tenant_id == doc.tenant_id,
        Voucher.client_id == doc.client_id, Voucher.status.in_(["draft", "pending_approval"]),
        Voucher.voucher_type == ("purchase" if purchase else "sales"),
        Voucher.invoice_subtype == "item_invoice", Voucher.document_id.is_not(None)).with_for_update())).scalars().all()
    for voucher in rows:
        old_notes = voucher.receipt_notes if purchase else voucher.delivery_notes
        if voucher.tally_linked_posting or any(n.get("allocations") for n in old_notes or [] if isinstance(n, dict)): continue
        invoice = (await db.execute(select(Document).where(Document.id == voucher.document_id,
            Document.tenant_id == doc.tenant_id, Document.client_id == doc.client_id))).scalar_one_or_none()
        if not invoice: continue
        notes, ready, _ = await allocate_delivery_notes(db, invoice, invoice.extracted_data or {}, voucher.stock_items or [], purchase=purchase)
        if not ready: continue
        if purchase: voucher.receipt_notes = notes
        else: voucher.delivery_notes = notes
        voucher.logistics_mode = "linked_notes"
        voucher.status = "draft"
        voucher.approved_entries = None
        voucher.updated_at = datetime.utcnow()
    await db.commit()
