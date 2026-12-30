import uuid
from datetime import datetime, date
from sqlalchemy import String, DateTime, Boolean, Text, UniqueConstraint, Date, JSON, Index, text, event, inspect, select
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.orm.attributes import flag_modified, set_committed_value
from app.core.database import Base


class Client(Base):
    __tablename__ = "clients"
    __table_args__ = (
        Index("uq_clients_tenant_trn_root", "tenant_id", "trn", unique=True,
              postgresql_where=text("parent_client_id IS NULL AND is_active"), sqlite_where=text("parent_client_id IS NULL AND is_active")),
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
    is_test: Mapped[bool] = mapped_column(Boolean, nullable=True)  # None: added before Jaxfor asked
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# Columns the background connection and catalog jobs write on their own.
BACKGROUND_COLUMNS = {"tally_connector_status", "tally_last_sync", "tally_setup"}
_ROUTINE_SETUP = {"catalog", "checked_at", "status", "refresh_requested"}


def _masters(setup):
    """Names that prepared entries can depend on, with the group or unit that gives them meaning."""
    catalog = (setup or {}).get("catalog") or {}
    names = set()
    groups = catalog.get("ledger_groups")
    if not catalog.get("ledger_names_unavailable") and isinstance(groups, dict):
        names.update(("ledger", name, str(group)) for name, group in groups.items())
    names.update(("item", str(row.get("name")), str(row.get("unit")))
                 for row in catalog.get("stock_items") or [] if isinstance(row, dict))
    for section in ("units", "godowns"):
        names.update((section, str(name), "") for name in catalog.get(section) or [])
    return names


def routine_setup_change(before, after):
    """True when a catalog read only refreshed, or added to, what earlier checks relied on."""
    before, after = before or {}, after or {}
    settings = [{k: v for k, v in setup.items() if k not in _ROUTINE_SETUP} for setup in (before, after)]
    if settings[0] != settings[1]:
        return False
    facts = [(setup.get("catalog") or {}).get("policy_facts") or {} for setup in (before, after)]
    if any(facts[0][key] != facts[1][key] for key in set(facts[0]) & set(facts[1])):
        return False  # The company's own VAT, currency or stock setting changed in Tally.
    known, current = _masters(before), _masters(after)
    # A failed or partial read proves nothing was removed. Posting checks live Tally again.
    catalog = after.get("catalog") or {}
    if catalog.get("failed_sections") or catalog.get("ledger_names_unavailable"):
        return True
    return known <= current


@event.listens_for(Client, "before_update")
def keep_company_timestamp(mapper, connection, client):
    """Prepared entries go stale when the company changes, not when a background job reads it."""
    state = inspect(client)
    changed = {attr.key for attr in state.attrs if attr.history.has_changes()}
    if not changed or not changed <= BACKGROUND_COLUMNS:
        return
    table = Client.__table__

    def stored(column):
        return connection.execute(select(column).where(table.c.id == state.identity[0])).scalar_one()

    history = state.attrs.tally_setup.history
    if history.has_changes():
        before = history.deleted[0] if history.deleted else stored(table.c.tally_setup)
        if not routine_setup_change(before, client.tally_setup):
            return
    # Writing the current value keeps the column default from replacing it. Read it on this
    # connection when it is not loaded, because a flush cannot load it by itself.
    if "updated_at" in state.unloaded:
        set_committed_value(client, "updated_at", stored(table.c.updated_at))
    flag_modified(client, "updated_at")
