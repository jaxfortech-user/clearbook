"""Persist explicit follow-up steps in each user-owned assistant conversation."""
from alembic import op
import sqlalchemy as sa

revision = "032_chat_next_steps"
down_revision = "031_chat_screen_context"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("chat_conversations", sa.Column("next_steps", sa.JSON(), nullable=False, server_default="[]"))


def downgrade():
    op.drop_column("chat_conversations", "next_steps")
