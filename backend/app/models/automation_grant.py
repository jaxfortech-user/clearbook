import uuid
from datetime import datetime
from sqlalchemy import String, Integer, DateTime, JSON, Boolean, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.core.database import Base

class AutomationGrant(Base):
    __tablename__ = "automation_grants"
    __table_args__ = (UniqueConstraint("tenant_id","client_id","company_guid",name="uq_automation_grant_scope"),)
    id: Mapped[str] = mapped_column(String(36),primary_key=True,default=lambda:str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(String(36),nullable=False,index=True)
    client_id: Mapped[str] = mapped_column(String(36),nullable=False,index=True)
    company_guid: Mapped[str] = mapped_column(String(255),nullable=False)
    actor_id: Mapped[str] = mapped_column(String(36),nullable=False)
    policy_revision: Mapped[int] = mapped_column(Integer,nullable=False)
    specs: Mapped[list] = mapped_column(JSON,nullable=False,default=list)
    expires_at: Mapped[datetime] = mapped_column(DateTime,nullable=False)
    active: Mapped[bool] = mapped_column(Boolean,nullable=False,default=True)
    revision: Mapped[int] = mapped_column(Integer,nullable=False,default=1)
