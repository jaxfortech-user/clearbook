"""add created_by to vouchers, period_locked_until to clients

Revision ID: 004_maker_checker_period_lock
Revises: 003_bank_rec_cols
Create Date: 2026-12-03
"""
from alembic import op

revision = "004_maker_checker_period_lock"
down_revision = "003_bank_rec_cols"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE vouchers ADD COLUMN IF NOT EXISTS created_by VARCHAR(255)")
    op.execute("ALTER TABLE clients ADD COLUMN IF NOT EXISTS period_locked_until DATE")


def downgrade():
    op.execute("ALTER TABLE vouchers DROP COLUMN IF EXISTS created_by")
    op.execute("ALTER TABLE clients DROP COLUMN IF EXISTS period_locked_until")
