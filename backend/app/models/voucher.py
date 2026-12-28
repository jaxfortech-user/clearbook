import uuid
from datetime import datetime, date
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy import String, DateTime, Date, Numeric, Text, ForeignKey, JSON, Boolean
from sqlalchemy.orm import Mapped, mapped_column
from app.core.database import Base


class Voucher(Base):
    __tablename__ = "vouchers"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    client_id: Mapped[str] = mapped_column(String(36), ForeignKey("clients.id"), nullable=False)
    document_id: Mapped[str] = mapped_column(String(36), ForeignKey("documents.id"), nullable=True)
    replaces_voucher_id: Mapped[str] = mapped_column(String(36), ForeignKey("vouchers.id"), nullable=True, index=True)
    voucher_type: Mapped[str] = mapped_column(String(50), nullable=False)
    declared_side: Mapped[str] = mapped_column(String(50), nullable=True, index=True)
    voucher_number: Mapped[str] = mapped_column(String(100), nullable=True)
    voucher_date: Mapped[date] = mapped_column(Date, nullable=False)
    party_name: Mapped[str] = mapped_column(String(255), nullable=True)
    narration: Mapped[str] = mapped_column(Text, nullable=True)
    amount: Mapped[float] = mapped_column(Numeric(15, 2), nullable=False)
    tax_amount: Mapped[float] = mapped_column(Numeric(15, 2), default=0)
    ledger_entries: Mapped[dict] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(50), default="draft")
    tally_sync_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    tally_post_started_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    tally_post_attempt_id: Mapped[str] = mapped_column(String(36), nullable=True)
    tally_verified_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    tally_verification: Mapped[dict] = mapped_column(JSON, nullable=True)
    currency: Mapped[str] = mapped_column(String(10), default="AED", nullable=True)
    approved_entries: Mapped[dict] = mapped_column(JSON, nullable=True)
    purchase_jobs: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    posting_authority: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    approved_by: Mapped[str] = mapped_column(String(255), nullable=True)
    approved_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    created_by: Mapped[str] = mapped_column(String(255), nullable=True)
    rejection_reason: Mapped[str] = mapped_column(Text, nullable=True)
    tally_voucher_id: Mapped[str] = mapped_column(String(100), nullable=True)
    tally_company: Mapped[str] = mapped_column(String(255), nullable=True)
    # Fields from remote (manual voucher + recurring)
    line_items: Mapped[dict] = mapped_column(JSONB, nullable=True)
    bill_ref: Mapped[str] = mapped_column(String(255), nullable=True)
    bill_party: Mapped[str] = mapped_column(String(255), nullable=True)
    is_recurring: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    template_name: Mapped[str] = mapped_column(String(255), nullable=True)
    is_settled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    settled_ref: Mapped[str] = mapped_column(String(255), nullable=True)
    settled_date: Mapped[date] = mapped_column(Date, nullable=True)
    # Item invoice fields (AI extraction)
    invoice_subtype: Mapped[str] = mapped_column(String(50), nullable=True)
    stock_items: Mapped[dict] = mapped_column(JSON, nullable=True)
    dispatch_details: Mapped[str] = mapped_column(Text, nullable=True)
    delivery_notes: Mapped[list] = mapped_column(JSON, nullable=True)
    receipt_notes: Mapped[list] = mapped_column(JSON, nullable=True)
    logistics_mode: Mapped[str] = mapped_column(String(30), nullable=True)
    tally_linked_posting: Mapped[dict] = mapped_column(JSON, nullable=True)
    reference_invoice: Mapped[str] = mapped_column(String(255), nullable=True)
    party_address: Mapped[str] = mapped_column(Text, nullable=True)
    queued_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)           # when it was queued for Tally
    queue_alert_sent_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)  # stale-queue alert sent
    review_flags: Mapped[list] = mapped_column(JSON, nullable=True)  # non-blocking review warnings for the CA
    accounting_context: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
