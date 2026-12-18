"""Persist dated stock checks and the exact purchase jobs required by approved sales."""
from alembic import op
import sqlalchemy as sa

revision = "034_stock_sequence"
down_revision = "033_client_ledgers"
branch_labels = depends_on = None


def upgrade():
    op.add_column("accounting_reviews", sa.Column("stock_snapshot", sa.JSON(), nullable=True))
    op.add_column("vouchers", sa.Column("purchase_jobs", sa.JSON(), nullable=True))


def downgrade():
    if op.get_bind().execute(sa.text(
        "SELECT 1 FROM vouchers WHERE purchase_jobs IS NOT NULL AND status IN "
        "('approved','queued_for_tally','posting_to_tally','verification_failed') LIMIT 1"
    )).first():
        raise RuntimeError("Resolve outstanding sequenced sales before downgrade")
    op.drop_column("vouchers", "purchase_jobs")
    op.drop_column("accounting_reviews", "stock_snapshot")
