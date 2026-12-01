"""add corrections to documents (reviewer-corrected fields, kept across re-extraction)"""
from alembic import op

revision = "008_corrections"
down_revision = "007_declared_side"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE documents ADD COLUMN IF NOT EXISTS corrections JSON")


def downgrade():
    op.execute("ALTER TABLE documents DROP COLUMN IF EXISTS corrections")
