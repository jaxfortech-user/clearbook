"""Remember what people said about a month: document answers, questions for the CA, and the hand-over."""
from alembic import op
import sqlalchemy as sa

revision = "051_month_notes"
down_revision = "050_return_review"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "month_notes",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("client_id", sa.String(36), nullable=False),
        sa.Column("month", sa.String(7), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("key", sa.String(80), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("actor", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("reply", sa.Text(), nullable=True),
        sa.Column("replied_by", sa.String(255), nullable=True),
        sa.Column("replied_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("tenant_id", "client_id", "month", "kind", "key", name="uq_month_note"),
    )


def downgrade():
    op.drop_table("month_notes")
