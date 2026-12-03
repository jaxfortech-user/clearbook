"""Persist each voucher's user-declared accounting side."""
from alembic import op
import sqlalchemy as sa


revision = "010_voucher_declared_side"
down_revision = "009_vendor_defaults"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("vouchers", sa.Column("declared_side", sa.String(length=50), nullable=True))
    op.create_index("ix_vouchers_declared_side", "vouchers", ["declared_side"])
    op.execute("""
        UPDATE vouchers AS v
        SET declared_side = d.declared_side,
            party_name = CASE
                WHEN d.declared_side IN ('our_sales_invoice', 'our_credit_note', 'our_receipt_voucher')
                    THEN COALESCE(d.extracted_data->>'buyer_name', v.party_name)
                WHEN d.declared_side IN ('supplier_invoice', 'supplier_credit_note', 'our_payment_voucher', 'cash_payment_voucher', 'bank_charges_voucher', 'bank_interest_received_voucher')
                    THEN COALESCE(d.extracted_data->>'vendor_name', v.party_name)
                ELSE v.party_name
            END
        FROM documents AS d
        WHERE d.id = v.document_id AND d.declared_side IS NOT NULL
    """)


def downgrade():
    op.drop_index("ix_vouchers_declared_side", table_name="vouchers")
    op.drop_column("vouchers", "declared_side")
