"""Short-lived Tally PC pairing requests."""
from alembic import op
import sqlalchemy as sa

revision = "039_tally_pairing"
down_revision = "038_tally_workspaces"
branch_labels = depends_on = None


def upgrade():
    op.create_table("tally_pairings",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("created_by", sa.String(36), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("code_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("redeemed_at", sa.DateTime()),
        sa.Column("revoked_at", sa.DateTime()),
        sa.Column("connector_id", sa.String(36)))
    op.create_index("ix_tally_pairings_tenant_id", "tally_pairings", ["tenant_id"])


def downgrade():
    op.drop_table("tally_pairings")
