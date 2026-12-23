"""Only explicitly enrolled tenants are metered. All timestamps are UTC."""
from datetime import datetime
from sqlalchemy import Column, DateTime, Integer, String, ForeignKey
from app.core.database import Base


class Subscription(Base):
    __tablename__ = "firm_subscriptions"
    tenant_id = Column(String(36), ForeignKey("tenants.id"), primary_key=True)
    firm_key = Column(String(64), nullable=False, unique=True)
    google_subject = Column(String(255), unique=True)
    owner_id = Column(String(36), nullable=False, unique=True)
    country = Column(String(80), nullable=False)
    accepted_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    terms_version = Column(String(64), nullable=False)
    plan = Column(String(20), nullable=False, default="trial")
    start = Column(DateTime, nullable=False)
    end = Column(DateTime, nullable=False, index=True)
    documents = Column(Integer, nullable=False, default=25)
    pages = Column(Integer, nullable=False, default=0)
    clients = Column(Integer, nullable=False, default=1)
    seats = Column(Integer, nullable=False, default=2)
    suspended = Column(DateTime)
    upgrade_requested = Column(DateTime)
    input_tokens = Column(Integer, nullable=False, default=0)
    output_tokens = Column(Integer, nullable=False, default=0)
    monthly_fils = Column(Integer)  # historical agreements only
    annual_cents = Column(Integer)


class Bill(Base):
    """One annual fee and at most one overage line per UTC month per term."""
    __tablename__ = "firm_bills"
    tenant_id = Column(String(36), ForeignKey("firm_subscriptions.tenant_id"), primary_key=True)
    period = Column(DateTime, primary_key=True)
    month = Column(String(7), primary_key=True)
    kind = Column(String(12), primary_key=True)
    plan = Column(String(20), nullable=False)
    unit_cents = Column(Integer, nullable=False)
    quantity = Column(Integer, nullable=False)


class Usage(Base):
    __tablename__ = "firm_usage"
    tenant_id = Column(String(36), ForeignKey("firm_subscriptions.tenant_id"), primary_key=True)
    document_id = Column(String(36), primary_key=True)
    period = Column(DateTime, nullable=False)
    pages = Column(Integer, nullable=False)
    state = Column(String(16), nullable=False)
    attempts = Column(Integer, nullable=False, default=0)
    updated = Column(DateTime, nullable=False, default=datetime.utcnow)


class Challenge(Base):
    __tablename__ = "signup_challenges"
    email = Column(String(255), primary_key=True)
    digest = Column(String(64), nullable=False)
    google_subject = Column(String(255))
    issued = Column(DateTime, nullable=False, index=True)
    attempts = Column(Integer, nullable=False, default=0)


class Notice(Base):
    __tablename__ = "firm_notices"
    tenant_id = Column(String(36), ForeignKey("firm_subscriptions.tenant_id"), primary_key=True)
    period = Column(DateTime, primary_key=True)
    kind = Column(String(64), primary_key=True)
    recipient = Column(String(255), nullable=False)
    sent = Column(DateTime)
    next_attempt = Column(DateTime, nullable=False, default=datetime.utcnow)
    attempts = Column(Integer, nullable=False, default=0)
