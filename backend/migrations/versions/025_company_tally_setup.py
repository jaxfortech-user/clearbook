"""Company setup snapshots and resumable approved master operations."""
from alembic import op
import sqlalchemy as sa
revision = "025_company_tally_setup"
down_revision = "024_tally_inventory_mappings"
branch_labels = None
depends_on = None

def upgrade():
    op.add_column("clients", sa.Column("tally_setup", sa.JSON(), nullable=False, server_default=sa.text("'{}'")))
    op.create_table("tally_setup_jobs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("client_id", sa.String(36), nullable=False, index=True),
        sa.Column("company_guid", sa.String(255), nullable=False),
        sa.Column("request_key", sa.String(64), nullable=False),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("progress", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("client_id", "company_guid", "request_key", name="uq_tally_setup_request"))
def downgrade():
    op.drop_table("tally_setup_jobs")
    op.drop_column("clients", "tally_setup")
