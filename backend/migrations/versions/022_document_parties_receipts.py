"""Retain reviewed party provenance and structured purchase receipt details."""
from alembic import op
import sqlalchemy as sa

revision = "022_document_parties_receipts"
down_revision = "021_bank_match_uniqueness"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("parties", sa.Column("source_document_id", sa.String(36), nullable=True))
    op.add_column("parties", sa.Column("source_data_hash", sa.String(64), nullable=True))
    op.create_foreign_key("fk_party_source_document", "parties", "documents", ["source_document_id"], ["id"])
    op.create_unique_constraint("uq_party_source_document", "parties", ["source_document_id"])
    op.add_column("vouchers", sa.Column("receipt_notes", sa.JSON(), nullable=True))
    op.add_column("vouchers", sa.Column("logistics_mode", sa.String(30), nullable=True))


def downgrade():
    op.drop_column("vouchers", "logistics_mode")
    op.drop_column("vouchers", "receipt_notes")
    op.drop_constraint("uq_party_source_document", "parties", type_="unique")
    op.drop_constraint("fk_party_source_document", "parties", type_="foreignkey")
    op.drop_column("parties", "source_data_hash")
    op.drop_column("parties", "source_document_id")
