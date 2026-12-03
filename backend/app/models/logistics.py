import uuid
from datetime import date, datetime
from sqlalchemy import Date, DateTime, ForeignKey, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from app.core.database import Base


class LogisticsRecord(Base):
    """Memo-only source records for purchase orders, delivery notes and GRNs."""
    __tablename__ = "logistics_records"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    client_id: Mapped[str] = mapped_column(String(36), ForeignKey("clients.id", ondelete="CASCADE"), nullable=False, index=True)
    document_id: Mapped[str] = mapped_column(String(36), ForeignKey("documents.id", ondelete="SET NULL"), nullable=True)
    record_type: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    record_number: Mapped[str] = mapped_column(String(120), nullable=False)
    record_date: Mapped[date] = mapped_column(Date, nullable=False)
    invoice_voucher_id: Mapped[str] = mapped_column(String(36), ForeignKey("vouchers.id", ondelete="SET NULL"), nullable=True, index=True)
    linked_record_id: Mapped[str] = mapped_column(String(36), ForeignKey("logistics_records.id", ondelete="SET NULL"), nullable=True)
    items: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    notes: Mapped[str] = mapped_column(Text, nullable=True)
    created_by: Mapped[str] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
