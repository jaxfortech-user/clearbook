"""Record whether goods on a credit note physically moved, as confirmed by an administrator."""
from alembic import op
import sqlalchemy as sa

revision = "050_return_review"
down_revision = "049_posting_runs"
branch_labels = depends_on = None


def upgrade():
    op.add_column("documents", sa.Column("return_review", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("documents", "return_review")
