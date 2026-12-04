"""Persist linked stock-note posting and prevent reuse of active source notes."""
from alembic import op
import sqlalchemy as sa

revision = "023_linked_tally_stock_notes"
down_revision = "022_document_parties_receipts"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("vouchers", sa.Column("tally_linked_posting", sa.JSON(), nullable=True))
    op.create_table("tally_stock_notes",
        sa.Column("id", sa.String(36), primary_key=True), sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("client_id", sa.String(36), sa.ForeignKey("clients.id"), nullable=False),
        sa.Column("voucher_id", sa.String(36), sa.ForeignKey("vouchers.id"), nullable=False),
        sa.Column("company", sa.String(255), nullable=False), sa.Column("note_type", sa.String(30), nullable=False),
        sa.Column("number_key", sa.String(120), nullable=False), sa.Column("remote_id", sa.String(36), nullable=False, unique=True),
        sa.Column("note_date", sa.Date(), nullable=False), sa.Column("state", sa.String(30), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False), sa.Column("updated_at", sa.DateTime(), nullable=False))
    op.create_index("ix_tally_stock_notes_tenant_id", "tally_stock_notes", ["tenant_id"])
    op.create_index("ix_tally_stock_notes_voucher_id", "tally_stock_notes", ["voucher_id"])
    op.create_index("uq_active_stock_note", "tally_stock_notes", ["client_id", "note_type", "number_key"],
                    unique=True, postgresql_where=sa.text("state <> 'cancelled'"))


def downgrade():
    op.drop_table("tally_stock_notes")
    op.drop_column("vouchers", "tally_linked_posting")
