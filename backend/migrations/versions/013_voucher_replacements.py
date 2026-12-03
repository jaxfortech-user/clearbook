"""Link cancellation-and-repost replacement vouchers to their originals."""
from alembic import op
import sqlalchemy as sa


revision = "013_voucher_replacements"
down_revision = "012_period_expected_figures"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("vouchers", sa.Column("replaces_voucher_id", sa.String(length=36), nullable=True))
    op.create_foreign_key("fk_vouchers_replaces_voucher_id", "vouchers", "vouchers", ["replaces_voucher_id"], ["id"])
    op.create_index("ix_vouchers_replaces_voucher_id", "vouchers", ["replaces_voucher_id"])


def downgrade():
    op.drop_index("ix_vouchers_replaces_voucher_id", table_name="vouchers")
    op.drop_constraint("fk_vouchers_replaces_voucher_id", "vouchers", type_="foreignkey")
    op.drop_column("vouchers", "replaces_voucher_id")
