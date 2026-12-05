"""Store reviewed inventory aliases per client and verified Tally company."""
from alembic import op
import sqlalchemy as sa

revision = "024_tally_inventory_mappings"
down_revision = "023_linked_tally_stock_notes"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("clients", sa.Column("tally_inventory_mappings", sa.JSON(), nullable=False,
                                       server_default=sa.text("'{}'")))


def downgrade():
    op.drop_column("clients", "tally_inventory_mappings")
