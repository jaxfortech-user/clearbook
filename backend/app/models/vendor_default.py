import uuid
from datetime import datetime

from sqlalchemy import DateTime, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def vendor_key(name, trn=None) -> str:
    """Stable key for a supplier: its TRN when known, otherwise its normalised name."""
    digits = "".join(ch for ch in str(trn or "") if ch.isdigit())
    if digits:
        return "trn:" + digits
    return "name:" + " ".join(str(name or "").lower().split())


class VendorDefault(Base):
    """Expense ledger a reviewer chose once for a supplier. Used as the default on later invoices."""

    __tablename__ = "vendor_defaults"
    __table_args__ = (
        UniqueConstraint("tenant_id", "client_id", "vendor_key", name="uq_vendor_defaults_key"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    client_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    vendor_key: Mapped[str] = mapped_column(String(255), nullable=False)
    vendor_name: Mapped[str] = mapped_column(String(255), nullable=False)
    expense_ledger: Mapped[str] = mapped_column(String(255), nullable=False)
    cost_centre: Mapped[str] = mapped_column(String(255), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
