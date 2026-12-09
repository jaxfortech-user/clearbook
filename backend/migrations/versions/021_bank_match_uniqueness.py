"""Prevent a verified match from consuming one voucher more than once."""
from alembic import op
import sqlalchemy as sa

revision = "021_bank_match_uniqueness"
down_revision = "020_party_masters"
branch_labels = None
depends_on = None


def upgrade():
    # These reconciliation columns were originally added under backend/alembic,
    # but Alembic is configured to load backend/migrations. Keep this repair in
    # the active chain so a fresh database has the columns before the index.
    op.execute("ALTER TABLE bank_transactions ADD COLUMN IF NOT EXISTS debit NUMERIC(15,2) NOT NULL DEFAULT 0")
    op.execute("ALTER TABLE bank_transactions ADD COLUMN IF NOT EXISTS credit NUMERIC(15,2) NOT NULL DEFAULT 0")
    op.execute("ALTER TABLE bank_transactions ADD COLUMN IF NOT EXISTS balance NUMERIC(15,2)")
    op.execute("ALTER TABLE bank_transactions ADD COLUMN IF NOT EXISTS reference VARCHAR(255)")
    op.execute("ALTER TABLE bank_transactions ADD COLUMN IF NOT EXISTS suggested_voucher_id VARCHAR(36)")
    op.execute("ALTER TABLE bank_transactions ADD COLUMN IF NOT EXISTS suggested_voucher_ref VARCHAR(255)")
    op.execute("ALTER TABLE bank_reconciliations ADD COLUMN IF NOT EXISTS bank_name VARCHAR(255)")
    op.execute("ALTER TABLE bank_reconciliations ADD COLUMN IF NOT EXISTS filename VARCHAR(500)")
    op.execute("ALTER TABLE bank_reconciliations ADD COLUMN IF NOT EXISTS opening_balance NUMERIC(15,2)")

    # Existing duplicate matches must be reviewed, never silently deleted.
    op.create_index("uq_bank_matched_voucher", "bank_transactions", ["suggested_voucher_id"], unique=True,
                    postgresql_where=sa.text("is_matched = true AND suggested_voucher_id IS NOT NULL"))


def downgrade():
    op.drop_index("uq_bank_matched_voucher", table_name="bank_transactions")
