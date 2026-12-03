"""Add conservative evidence retention dates and legal holds."""
from alembic import op
import sqlalchemy as sa


revision = "019_document_retention_controls"
down_revision = "018_tally_posting_claims"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("documents", sa.Column("retention_until", sa.Date(), nullable=True))
    op.add_column("documents", sa.Column("legal_hold", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("documents", sa.Column("legal_hold_reason", sa.Text(), nullable=True))
    # Eight years from the upload date is a conservative minimum marker. No purge
    # job exists; client-specific periods and legal holds must be reviewed before
    # any retention action is taken.
    op.execute("UPDATE documents SET retention_until = (COALESCE(created_at, CURRENT_TIMESTAMP) + INTERVAL '8 years')::date WHERE retention_until IS NULL")
    op.alter_column("documents", "retention_until", nullable=False)
    op.alter_column("documents", "legal_hold", server_default=None)


def downgrade():
    op.drop_column("documents", "legal_hold_reason")
    op.drop_column("documents", "legal_hold")
    op.drop_column("documents", "retention_until")
