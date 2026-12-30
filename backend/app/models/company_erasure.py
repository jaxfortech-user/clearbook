"""What was erased, by whom and when. Never the accounting content itself."""
import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class CompanyErasure(Base):
    __tablename__ = "company_erasures"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    company_id: Mapped[str] = mapped_column(String(36), nullable=False)
    company_name: Mapped[str] = mapped_column(String(255), nullable=False)
    was_test: Mapped[bool] = mapped_column(Boolean, nullable=False)
    actor: Mapped[str] = mapped_column(String(255), nullable=False)
    counts: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    files: Mapped[list] = mapped_column(JSON, nullable=False, default=list)  # storage keys still to remove
    # removed: gone for good. recoverable: AWS still holds an earlier version. pending: not removed yet.
    files_state: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
