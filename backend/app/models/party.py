import uuid
from datetime import datetime
from sqlalchemy import Column, String, Text, Boolean, DateTime, Integer, UniqueConstraint, ForeignKey
from app.core.database import Base


class Party(Base):
    __tablename__ = "parties"
    __table_args__ = (UniqueConstraint("client_id", "name_key", name="uq_party_client_name"),)
    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id = Column(String(36), nullable=False, index=True)
    client_id = Column(String(36), ForeignKey("clients.id"), nullable=False, index=True)
    name = Column(String(255), nullable=False)
    name_key = Column(String(255), nullable=False)
    kind = Column(String(20), nullable=False)
    address = Column(Text, nullable=False)
    city = Column(String(100), nullable=False)
    country = Column(String(100), nullable=False)
    trn = Column(String(15), nullable=True)
    email = Column(String(255), nullable=True)
    phone = Column(String(50), nullable=True)
    maintain_billwise = Column(Boolean, nullable=False, default=True)
    credit_days = Column(Integer, nullable=False, default=0)
    version = Column(Integer, nullable=False, default=1)
    sync_status = Column(String(30), nullable=False, default="pending")
    synced_at = Column(DateTime, nullable=True)
    synced_company = Column(String(255), nullable=True)
    source_document_id = Column(String(36), ForeignKey("documents.id"), nullable=True, unique=True)
    source_data_hash = Column(String(64), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)
