"""add delivery notes to vouchers

Revision ID: 004_delivery_notes
Revises: 003_bank_rec_cols
"""
from alembic import op

revision = '004_delivery_notes'
down_revision = '0005_review_flags'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE vouchers ADD COLUMN IF NOT EXISTS delivery_notes JSON")


def downgrade():
    pass
