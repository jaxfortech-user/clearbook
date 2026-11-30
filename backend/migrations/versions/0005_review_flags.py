"""Add review_flags to vouchers (non-blocking delivery-note warnings)."""
from alembic import op
import sqlalchemy as sa

revision = "0005_review_flags"
down_revision = "0004_queue_alert"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("vouchers", sa.Column("review_flags", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("vouchers", "review_flags")