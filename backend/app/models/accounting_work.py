"""Durable document preparation and posting work, independent of HTTP lifetime."""
import uuid
from datetime import datetime
from sqlalchemy import String, DateTime, JSON, Integer, Boolean, UniqueConstraint, Index, text
from sqlalchemy.orm import Mapped, mapped_column
from app.core.database import Base


class AccountingJob(Base):
    __tablename__ = 'accounting_jobs'
    __table_args__ = (UniqueConstraint('tenant_id','request_key',name='uq_accounting_job_request'),
                      Index('ix_accounting_job_claim','state','available_at'),
                      Index('ix_accounting_job_target','tenant_id','client_id','target_id','created_at'),
                      Index('uq_accounting_pending_source','tenant_id','action','target_id',unique=True,
                          postgresql_where=text("state IN ('queued','running','retry') AND action IN ('extract','prepare')"),
                          sqlite_where=text("state IN ('queued','running','retry') AND action IN ('extract','prepare')")))
    id: Mapped[str] = mapped_column(String(36),primary_key=True,default=lambda:str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(String(36),nullable=False,index=True)
    client_id: Mapped[str] = mapped_column(String(36),nullable=True,index=True)
    actor_id: Mapped[str] = mapped_column(String(36),nullable=False)
    action: Mapped[str] = mapped_column(String(20),nullable=False)
    target_id: Mapped[str] = mapped_column(String(36),nullable=False)
    request_key: Mapped[str] = mapped_column(String(128),nullable=False)
    state: Mapped[str] = mapped_column(String(20),nullable=False,default='queued')
    attempts: Mapped[int] = mapped_column(Integer,nullable=False,default=0)
    rerun_requested: Mapped[bool] = mapped_column(Boolean,nullable=False,default=False)
    approved_fingerprint: Mapped[str] = mapped_column(String(64),nullable=True)
    lease_token: Mapped[str] = mapped_column(String(36),nullable=True)
    lease_until: Mapped[datetime] = mapped_column(DateTime,nullable=True)
    available_at: Mapped[datetime] = mapped_column(DateTime,nullable=False,default=datetime.utcnow)
    result: Mapped[dict] = mapped_column(JSON,nullable=False,default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime,nullable=False,default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime,nullable=False,default=datetime.utcnow)


class AccountingReview(Base):
    __tablename__ = 'accounting_reviews'
    document_id: Mapped[str] = mapped_column(String(36),primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36),nullable=False,index=True)
    client_id: Mapped[str] = mapped_column(String(36),nullable=False,index=True)
    voucher_id: Mapped[str] = mapped_column(String(36),nullable=True)
    state: Mapped[str] = mapped_column(String(32),nullable=False,default='preparing')
    issues: Mapped[list] = mapped_column(JSON,nullable=False,default=list)
    stock_snapshot: Mapped[list | None] = mapped_column(JSON(none_as_null=True),nullable=True)
    fingerprint: Mapped[str] = mapped_column(String(64),nullable=True)
    confirmed_source_hash: Mapped[str] = mapped_column(String(64),nullable=True)
    source_reviewed_by: Mapped[str] = mapped_column(String(255),nullable=True)
    source_reviewed_at: Mapped[datetime] = mapped_column(DateTime,nullable=True)
    reviewed_fingerprint: Mapped[str] = mapped_column(String(64),nullable=True)
    reviewed_by: Mapped[str] = mapped_column(String(255),nullable=True)
    reviewed_at: Mapped[datetime] = mapped_column(DateTime,nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime,nullable=False,default=datetime.utcnow)


class DocumentRelationship(Base):
    """Reviewable cross-document link, bound to the exact source versions."""
    __tablename__ = 'document_relationships'
    __table_args__ = (
        UniqueConstraint('tenant_id','client_id','kind','source_document_id','related_document_id','source_locator',
                         name='uq_document_relationship_pair'),
        Index('ix_document_relationship_company_state','tenant_id','client_id','state'),
    )
    id: Mapped[str] = mapped_column(String(36),primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36),nullable=False,index=True)
    client_id: Mapped[str] = mapped_column(String(36),nullable=False,index=True)
    kind: Mapped[str] = mapped_column(String(40),nullable=False)
    source_document_id: Mapped[str] = mapped_column(String(36),nullable=False,index=True)
    related_document_id: Mapped[str] = mapped_column(String(36),nullable=False,index=True)
    source_locator: Mapped[str] = mapped_column(String(128),nullable=False,default='')
    state: Mapped[str] = mapped_column(String(20),nullable=False,default='suggested')
    confidence: Mapped[int] = mapped_column(Integer,nullable=False,default=0)
    reasons: Mapped[list] = mapped_column(JSON,nullable=False,default=list)
    evidence: Mapped[list] = mapped_column(JSON,nullable=False,default=list)
    source_fingerprint: Mapped[str] = mapped_column(String(64),nullable=False)
    related_fingerprint: Mapped[str] = mapped_column(String(64),nullable=False)
    reviewed_by: Mapped[str] = mapped_column(String(255),nullable=True)
    reviewed_at: Mapped[datetime] = mapped_column(DateTime,nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime,nullable=False,default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime,nullable=False,default=datetime.utcnow)
