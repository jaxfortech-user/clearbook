"""Store reviewer-supplied month-end expected figures."""
from alembic import op
import sqlalchemy as sa


revision = "012_period_expected_figures"
down_revision = "011_logistics_records"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("client_periods", sa.Column("expected_figures", sa.JSON(), nullable=False, server_default="{}"))


def downgrade():
    op.drop_column("client_periods", "expected_figures")
