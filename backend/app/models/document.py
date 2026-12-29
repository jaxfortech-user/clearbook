import uuid
from datetime import datetime, date, timedelta
from sqlalchemy import Column, String, Float, Boolean, JSON, Text, DateTime, Date, ForeignKey, Index, text
from app.core.database import Base


class Document(Base):
    __tablename__ = "documents"
    __table_args__=(Index('uq_shared_document','client_id','source_document_id',unique=True,
        postgresql_where=text("source_document_id IS NOT NULL"),
        sqlite_where=text("source_document_id IS NOT NULL")),
        Index('uq_document_content','tenant_id','client_id','content_hash',unique=True,
        postgresql_where=text("content_hash IS NOT NULL AND status <> 'archived'"),
        sqlite_where=text("content_hash IS NOT NULL AND status <> 'archived'")),)

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id = Column(String(36), nullable=False, index=True)
    client_id = Column(String(36), nullable=True, index=True)
    source_document_id = Column(String(36), nullable=True, index=True)
    shared_source_hash = Column(String(64), nullable=True)
    file_name = Column(String(255), nullable=False)
    file_type = Column(String(20))
    s3_key = Column(String(500))
    content_hash = Column(String(64),nullable=True)
    status = Column(String(50), default="uploaded", index=True)
    document_type = Column(String(100))
    confidence_score = Column(Float)
    is_handwritten = Column(Boolean, default=False)
    extracted_data = Column(JSON)
    declared_side = Column(String(32), nullable=True)
    corrections = Column(JSON, nullable=True)
    accounting_review = Column(JSON, nullable=True)
    return_review = Column(JSON, nullable=True)
    bundle_parent_id = Column(String(36), nullable=True,index=True)
    bundle_range = Column(String(20), nullable=True)
    notes = Column(Text)
    retention_until = Column(Date, nullable=False, default=lambda: date.today() + timedelta(days=8 * 366))
    legal_hold = Column(Boolean, nullable=False, default=False)
    legal_hold_reason = Column(Text, nullable=True)
    uploaded_by = Column(String(255))
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
