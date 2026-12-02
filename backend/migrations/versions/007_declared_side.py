"""add declared_side to documents (user-declared sales/purchase side)"""
from alembic import op

revision = "007_declared_side"
down_revision = "006_opening_balances"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE documents ADD COLUMN IF NOT EXISTS declared_side VARCHAR(32)")


def downgrade():
    op.execute("ALTER TABLE documents DROP COLUMN IF EXISTS declared_side")
