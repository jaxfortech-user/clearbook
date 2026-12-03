"""Add memo-only PO, delivery note and GRN records."""
from alembic import op
import sqlalchemy as sa


revision = "011_logistics_records"
down_revision = "010_voucher_declared_side"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "logistics_records",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("tenant_id", sa.String(length=36), nullable=False, index=True),
        sa.Column("client_id", sa.String(length=36), sa.ForeignKey("clients.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("document_id", sa.String(length=36), sa.ForeignKey("documents.id", ondelete="SET NULL"), nullable=True),
        sa.Column("record_type", sa.String(length=30), nullable=False, index=True),
        sa.Column("record_number", sa.String(length=120), nullable=False),
        sa.Column("record_date", sa.Date(), nullable=False),
        sa.Column("invoice_voucher_id", sa.String(length=36), sa.ForeignKey("vouchers.id", ondelete="SET NULL"), nullable=True, index=True),
        sa.Column("linked_record_id", sa.String(length=36), sa.ForeignKey("logistics_records.id", ondelete="SET NULL"), nullable=True),
        sa.Column("items", sa.JSON(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
    )


def downgrade():
    op.drop_table("logistics_records")
