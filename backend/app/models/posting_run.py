"""What an administrator approved for one month. It never widens what a voucher approval allows."""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, Index, JSON, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

OPEN = "state IN ('running','needs_attention')"


class PostingRun(Base):
    __tablename__ = "posting_runs"
    __table_args__ = (Index("ix_posting_runs_scope", "tenant_id", "client_id", "month"),
                      Index("uq_posting_run_open", "tenant_id", "client_id", "month", unique=True,
                            postgresql_where=text(OPEN), sqlite_where=text(OPEN)))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False)
    client_id: Mapped[str] = mapped_column(String(36), nullable=False)
    month: Mapped[str] = mapped_column(String(7), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(36), nullable=False)
    state: Mapped[str] = mapped_column(String(20), nullable=False, default="running")
    items: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
