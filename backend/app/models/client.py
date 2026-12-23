import uuid
from datetime import datetime, date
from sqlalchemy import String, DateTime, Boolean, Text, UniqueConstraint, Date, JSON, Index, text
from sqlalchemy.orm import Mapped, mapped_column
from app.core.database import Base


class Client(Base):
    __tablename__ = "clients"
    __table_args__ = (
        Index("uq_clients_tenant_trn_root", "tenant_id", "trn", unique=True,
              postgresql_where=text("parent_client_id IS NULL"), sqlite_where=text("parent_client_id IS NULL")),
        UniqueConstraint("parent_client_id", "connector_id", name="uq_client_destination_pc"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    parent_client_id: Mapped[str] = mapped_column(String(36), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    trade_name: Mapped[str] = mapped_column(String(255), nullable=True)
    trn: Mapped[str] = mapped_column(String(50), nullable=True)
    email: Mapped[str] = mapped_column(String(255), nullable=True)
    phone: Mapped[str] = mapped_column(String(50), nullable=True)
    address: Mapped[str] = mapped_column(Text, nullable=True)
    entity_type: Mapped[str] = mapped_column(String(50), nullable=True)
    industry: Mapped[str] = mapped_column(String(100), nullable=True)
    contact_name: Mapped[str] = mapped_column(String(255), nullable=True)
    contact_email: Mapped[str] = mapped_column(String(255), nullable=True)
    contact_phone: Mapped[str] = mapped_column(String(50), nullable=True)
    tally_host: Mapped[str] = mapped_column(String(255), nullable=True)
    tally_port: Mapped[int] = mapped_column(nullable=True)
    tally_company: Mapped[str] = mapped_column(String(255), nullable=True)
    # Explicit aliases selected by a reviewer, nested by the verified Tally company GUID.
    tally_inventory_mappings: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    tally_setup: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    tally_edu_mode: Mapped[bool] = mapped_column(Boolean, default=False)
    tally_last_sync: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    tally_connector_status: Mapped[str] = mapped_column(String(20), default="not_installed")  # NEW
    connector_id: Mapped[str] = mapped_column(String(36), nullable=True, index=True)  # tally_connectors.id
    opening_balances_posted_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    opening_balances_remote_id: Mapped[str] = mapped_column(String(36), nullable=True)
    opening_balances_verified_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    opening_balances_verification: Mapped[dict] = mapped_column(JSON, nullable=True)
    period_locked_until: Mapped[date] = mapped_column(Date, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
