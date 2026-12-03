"""Record VAT workpaper preparer for maker-checker approval."""
from alembic import op
import sqlalchemy as sa


revision = "016_vat_preparer"
down_revision = "015_opening_balance_verification"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("vat_returns", sa.Column("prepared_by", sa.String(length=255), nullable=True))
    op.add_column("vat_returns", sa.Column("prepared_at", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    op.drop_column("vat_returns", "prepared_at")
    op.drop_column("vat_returns", "prepared_by")
