"""Retain uploaded bank statement files as linked evidence."""
from alembic import op
import sqlalchemy as sa

revision = "029_bank_statement_source_document"
down_revision = "028_saved_review_status"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("bank_reconciliations", sa.Column("source_document_id", sa.String(36), nullable=True))
    op.create_foreign_key(
        "fk_bank_reconciliations_source_document",
        "bank_reconciliations",
        "documents",
        ["source_document_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_bank_reconciliations_source_document_id", "bank_reconciliations", ["source_document_id"])


def downgrade():
    op.drop_index("ix_bank_reconciliations_source_document_id", table_name="bank_reconciliations")
    op.drop_constraint("fk_bank_reconciliations_source_document", "bank_reconciliations", type_="foreignkey")
    op.drop_column("bank_reconciliations", "source_document_id")
