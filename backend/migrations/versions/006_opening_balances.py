"""add clients.opening_balances_posted_at (one-time opening journal guard)"""
from alembic import op

revision = '006_opening_balances'
down_revision = '005_credit_note_ref'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE clients ADD COLUMN IF NOT EXISTS opening_balances_posted_at TIMESTAMP NULL")


def downgrade():
    op.execute("ALTER TABLE clients DROP COLUMN IF EXISTS opening_balances_posted_at")
