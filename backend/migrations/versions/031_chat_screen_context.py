"""Remember the user's selected accounting screen with their chat."""
from alembic import op
import sqlalchemy as sa

revision = "031_chat_screen_context"
down_revision = "030_chat_assistant"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("chat_conversations", sa.Column("screen_context", sa.String(40), nullable=True))


def downgrade():
    op.drop_column("chat_conversations", "screen_context")
