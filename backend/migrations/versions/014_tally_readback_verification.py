"""Store detailed Tally read-back verification results."""
from alembic import op
import sqlalchemy as sa


revision = "014_tally_readback_verification"
down_revision = "013_voucher_replacements"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("vouchers", sa.Column("tally_verified_at", sa.DateTime(), nullable=True))
    op.add_column("vouchers", sa.Column("tally_verification", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("vouchers", "tally_verification")
    op.drop_column("vouchers", "tally_verified_at")
