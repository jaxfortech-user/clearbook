"""Persist user-owned, client-scoped assistant conversations and evidence."""
from alembic import op
import sqlalchemy as sa

revision = "030_chat_assistant"
down_revision = "029_bank_stmt_source_doc"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "chat_conversations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("client_id", sa.String(36), sa.ForeignKey("clients.id", ondelete="SET NULL"), nullable=True),
        sa.Column("period_id", sa.String(36), sa.ForeignKey("client_periods.id", ondelete="SET NULL"), nullable=True),
        sa.Column("title", sa.String(180), nullable=False, server_default="New conversation"),
        sa.Column("route_context", sa.String(500), nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    for col in ("tenant_id", "user_id", "client_id", "period_id"):
        op.create_index(f"ix_chat_conversations_{col}", "chat_conversations", [col])
    op.create_index("ix_chat_conversations_owner_updated", "chat_conversations", ["tenant_id", "user_id", "updated_at"])
    op.create_table(
        "chat_messages",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("conversation_id", sa.String(36), sa.ForeignKey("chat_conversations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("sources", sa.JSON(), nullable=False),
        sa.Column("actions", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_chat_messages_conversation_id", "chat_messages", ["conversation_id"])
    op.create_index("ix_chat_messages_conversation_created", "chat_messages", ["conversation_id", "created_at"])


def downgrade():
    op.drop_table("chat_messages")
    op.drop_index("ix_chat_conversations_owner_updated", table_name="chat_conversations")
    for col in ("tenant_id", "user_id", "client_id", "period_id"):
        op.drop_index(f"ix_chat_conversations_{col}", table_name="chat_conversations")
    op.drop_table("chat_conversations")
