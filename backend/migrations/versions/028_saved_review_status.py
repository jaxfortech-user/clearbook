"""Persist version-bound review status separately from approval and posting."""
from alembic import op
import sqlalchemy as sa

revision = '028_saved_review_status'
down_revision = '027_accounting_work_queue'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('accounting_reviews', sa.Column('reviewed_fingerprint', sa.String(64), nullable=True))
    op.add_column('accounting_reviews', sa.Column('reviewed_by', sa.String(255), nullable=True))
    op.add_column('accounting_reviews', sa.Column('reviewed_at', sa.DateTime(), nullable=True))


def downgrade():
    op.drop_column('accounting_reviews', 'reviewed_at')
    op.drop_column('accounting_reviews', 'reviewed_by')
    op.drop_column('accounting_reviews', 'reviewed_fingerprint')
