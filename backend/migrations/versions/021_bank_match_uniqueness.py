"""Prevent a verified match from consuming one voucher more than once."""
from alembic import op
import sqlalchemy as sa

revision = "021_bank_match_uniqueness"
down_revision = "020_party_masters"
branch_labels = None
depends_on = None


def upgrade():
    # Existing duplicate matches must be reviewed, never silently deleted.
    op.create_index("uq_bank_matched_voucher", "bank_transactions", ["suggested_voucher_id"], unique=True,
                    postgresql_where=sa.text("is_matched = true AND suggested_voucher_id IS NOT NULL"))


def downgrade():
    op.drop_index("uq_bank_matched_voucher", table_name="bank_transactions")
