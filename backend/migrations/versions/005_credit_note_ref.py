"""add reference_invoice to vouchers (credit and debit notes)

Revision ID: 005_credit_note_ref
Revises: 004_delivery_notes
"""
from alembic import op

revision = '005_credit_note_ref'
down_revision = '004_delivery_notes'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE vouchers ADD COLUMN IF NOT EXISTS reference_invoice VARCHAR(255)")


def downgrade():
    pass
