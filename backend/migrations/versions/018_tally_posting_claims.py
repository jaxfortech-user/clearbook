"""Persist the Tally posting claim and attempt identity for safe recovery."""
from alembic import op
import sqlalchemy as sa


revision = "018_tally_posting_claims"
down_revision = "017_cash_stock_close_items"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("vouchers", sa.Column("tally_post_started_at", sa.DateTime(), nullable=True))
    op.add_column("vouchers", sa.Column("tally_post_attempt_id", sa.String(length=36), nullable=True))


def downgrade():
    op.drop_column("vouchers", "tally_post_attempt_id")
    op.drop_column("vouchers", "tally_post_started_at")
