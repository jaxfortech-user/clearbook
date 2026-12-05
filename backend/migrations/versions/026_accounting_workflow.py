"""Bank outstanding evidence and versioned VAT reconciliation."""
from alembic import op
import sqlalchemy as sa
revision = "026_accounting_workflow"
down_revision = "025_company_tally_setup"
branch_labels = None
depends_on = None

def upgrade():
    op.add_column("bank_transactions", sa.Column("bank_account", sa.String(255), nullable=False, server_default=""))
    op.execute("UPDATE bank_transactions AS t SET bank_account = r.bank_account FROM bank_reconciliations AS r WHERE t.reconciliation_id = r.id")
    op.drop_index("uq_bank_matched_voucher", table_name="bank_transactions")
    op.create_index("uq_bank_matched_voucher_account", "bank_transactions", ["suggested_voucher_id","bank_account"], unique=True,
        postgresql_where=sa.text("is_matched = true AND suggested_voucher_id IS NOT NULL"))
    op.add_column("client_periods", sa.Column("close_evidence", sa.JSON(), nullable=False, server_default=sa.text("'{}'")))
    op.add_column("bank_reconciliations", sa.Column("reconciling_items", sa.JSON(), nullable=False, server_default=sa.text("'[]'")))
    op.add_column("vat_returns", sa.Column("evidence", sa.JSON(), nullable=False, server_default=sa.text("'{}'")))

def downgrade():
    op.drop_index("uq_bank_matched_voucher_account", table_name="bank_transactions")
    op.create_index("uq_bank_matched_voucher", "bank_transactions", ["suggested_voucher_id"], unique=True,
        postgresql_where=sa.text("is_matched = true AND suggested_voucher_id IS NOT NULL"))
    op.drop_column("bank_transactions", "bank_account")
    op.drop_column("client_periods", "close_evidence")
    op.drop_column("vat_returns", "evidence")
    op.drop_column("bank_reconciliations", "reconciling_items")
