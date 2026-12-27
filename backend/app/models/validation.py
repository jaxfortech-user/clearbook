"""Firm-private evaluation snapshots, independent of production source records."""
import uuid
from datetime import datetime
from sqlalchemy import Column, String, DateTime, Integer, JSON, Index
from app.core.database import Base


class ValidationRun(Base):
    __tablename__ = "validation_runs"
    __table_args__ = (Index("ix_validation_firm", "tenant_id", "created"),
                      Index("ix_validation_queue", "state", "updated"))
    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id = Column(String(36), nullable=False)
    author = Column(String, nullable=False)
    reviewer = Column(String)
    name = Column(String(120), nullable=False)
    mode = Column(String(24), nullable=False)
    state = Column(String(20), nullable=False, default="draft")
    version = Column(Integer, nullable=False, default=1)
    created = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated = Column(DateTime, nullable=False, default=datetime.utcnow)
    release = Column(String(150))
    pin = Column(String(64))
    lease = Column(String(36))
    progress = Column(Integer, nullable=False, default=0)
    total = Column(Integer, nullable=False)
    sources = Column(JSON, nullable=False)
    answers = Column(JSON, nullable=False, default=dict)
    events = Column(JSON, nullable=False, default=list)
    report = Column(JSON)
    tasks = Column(JSON, nullable=False, default=dict)
