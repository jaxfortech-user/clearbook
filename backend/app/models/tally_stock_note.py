"""Reservations for source stock notes; cancelled versions remain as evidence."""
import uuid
from datetime import datetime
from sqlalchemy import Column, String, Date, DateTime, ForeignKey, Index, text
from app.core.database import Base


class TallyStockNote(Base):
    __tablename__ = "tally_stock_notes"
    __table_args__ = (Index("uq_active_stock_note", "client_id", "note_type", "number_key", unique=True,
                            postgresql_where=text("state <> 'cancelled'")),)
    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id = Column(String(36), nullable=False, index=True)
    client_id = Column(String(36), ForeignKey("clients.id"), nullable=False)
    voucher_id = Column(String(36), ForeignKey("vouchers.id"), nullable=False, index=True)
    company = Column(String(255), nullable=False)
    note_type = Column(String(30), nullable=False)
    number_key = Column(String(120), nullable=False)
    remote_id = Column(String(36), nullable=False, unique=True)
    note_date = Column(Date, nullable=False)
    state = Column(String(30), nullable=False, default="prepared")
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)
