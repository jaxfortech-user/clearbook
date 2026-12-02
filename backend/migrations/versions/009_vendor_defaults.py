"""Add vendor_defaults table (per-supplier default expense ledger)."""
import sqlalchemy as sa
from alembic import op

revision = "009_vendor_defaults"
down_revision = "008_corrections"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "vendor_defaults",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("client_id", sa.String(36), nullable=False, index=True),
        sa.Column("vendor_key", sa.String(255), nullable=False),
        sa.Column("vendor_name", sa.String(255), nullable=False),
        sa.Column("expense_ledger", sa.String(255), nullable=False),
        sa.Column("cost_centre", sa.String(255), nullable=True),
        sa.Column("updated_at", sa.DateTime, nullable=True),
        sa.UniqueConstraint("tenant_id", "client_id", "vendor_key", name="uq_vendor_defaults_key"),
    )


def downgrade():
    op.drop_table("vendor_defaults")
