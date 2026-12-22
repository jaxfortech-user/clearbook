"""Opt-in firm subscriptions. No historical tenant is enrolled."""
from alembic import op
from sqlalchemy import Column, DateTime, Integer, String, ForeignKey

revision = "035_firm_subscriptions"
down_revision = "034_stock_sequence"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("firm_subscriptions",
        Column("tenant_id", String(36), ForeignKey("tenants.id"), primary_key=True),
        Column("firm_key", String(64), nullable=False, unique=True),
        Column("google_subject", String(255), unique=True),
        Column("owner_id", String(36), nullable=False, unique=True),
        Column("country", String(80), nullable=False),
        Column("accepted_at", DateTime, nullable=False),
        Column("terms_version", String(64), nullable=False),
        Column("plan", String(20), nullable=False),
        Column("start", DateTime, nullable=False),
        Column("end", DateTime, nullable=False, index=True),
        Column("documents", Integer, nullable=False),
        Column("pages", Integer, nullable=False),
        Column("clients", Integer, nullable=False),
        Column("seats", Integer, nullable=False),
        Column("suspended", DateTime),
        Column("upgrade_requested", DateTime),
        Column("input_tokens", Integer, nullable=False),
        Column("output_tokens", Integer, nullable=False),
        Column("monthly_fils", Integer),
    )
    op.create_table("firm_usage",
        Column("tenant_id", String(36), ForeignKey("firm_subscriptions.tenant_id"), primary_key=True),
        Column("document_id", String(36), primary_key=True),
        Column("period", DateTime, nullable=False),
        Column("pages", Integer, nullable=False),
        Column("state", String(16), nullable=False),
        Column("attempts", Integer, nullable=False),
        Column("updated", DateTime, nullable=False),
    )
    op.create_table("signup_challenges",
        Column("email", String(255), primary_key=True),
        Column("digest", String(64), nullable=False),
        Column("issued", DateTime, nullable=False, index=True),
        Column("attempts", Integer, nullable=False),
    )
    op.create_table("firm_notices",
        Column("tenant_id", String(36), ForeignKey("firm_subscriptions.tenant_id"), primary_key=True),
        Column("period", DateTime, primary_key=True),
        Column("kind", String(64), primary_key=True),
        Column("recipient", String(255), nullable=False),
        Column("sent", DateTime),
        Column("next_attempt", DateTime, nullable=False),
        Column("attempts", Integer, nullable=False),
    )


def downgrade():
    op.drop_table("firm_notices")
    op.drop_table("signup_challenges")
    op.drop_table("firm_usage")
    op.drop_table("firm_subscriptions")
