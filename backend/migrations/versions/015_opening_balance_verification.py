"""Track opening journal Tally identity and verification result."""
from alembic import op
import sqlalchemy as sa


revision = "015_opening_balance_verification"
down_revision = "014_tally_readback_verification"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("clients", sa.Column("opening_balances_remote_id", sa.String(length=36), nullable=True))
    op.add_column("clients", sa.Column("opening_balances_verified_at", sa.DateTime(), nullable=True))
    op.add_column("clients", sa.Column("opening_balances_verification", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("clients", "opening_balances_verification")
    op.drop_column("clients", "opening_balances_verified_at")
    op.drop_column("clients", "opening_balances_remote_id")
