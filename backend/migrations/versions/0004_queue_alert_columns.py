"""voucher queue timestamps for stale-queue alerts

Revision ID: 0004_queue_alert
Revises: 0003_tally_connectors
"""
from alembic import op
import sqlalchemy as sa

revision = "0004_queue_alert"
down_revision = "0003_tally_connectors"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("vouchers", sa.Column("queued_at", sa.DateTime(), nullable=True))
    op.add_column("vouchers", sa.Column("queue_alert_sent_at", sa.DateTime(), nullable=True))
    # Vouchers already queued before this migration are timed from their last update.
    op.execute("UPDATE vouchers SET queued_at = updated_at WHERE status = 'queued_for_tally' AND queued_at IS NULL")


def downgrade():
    op.drop_column("vouchers", "queue_alert_sent_at")
    op.drop_column("vouchers", "queued_at")
