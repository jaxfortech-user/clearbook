"""No inferred authority for pre-existing approvals."""
from alembic import op
import sqlalchemy as sa

revision = "048_posting_authority"
down_revision = "047_automation_grants"
branch_labels = depends_on = None


def upgrade():
    op.add_column("vouchers", sa.Column("posting_authority", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("vouchers", "posting_authority")
