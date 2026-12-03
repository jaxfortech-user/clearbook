"""Add cash and stock reconciliation controls to every close period."""
import uuid

from alembic import op
import sqlalchemy as sa


revision = "017_cash_stock_close_items"
down_revision = "016_vat_preparer"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    periods = connection.execute(sa.text("SELECT id, tenant_id FROM client_periods")).mappings().all()
    definitions = [
        (26, "cash_reconciliation", "RECONCILIATION", "Reconcile cash balance",
         "Count and reconcile petty cash to the cash ledger; retain the count sheet and explain differences."),
        (27, "stock_reconciliation", "CLOSE_AND_VERIFY", "Reconcile inventory and stock value",
         "Reconcile physical stock count and valuation to the Tally inventory records; investigate negative stock and adjustments."),
    ]
    for period in periods:
        existing = set(connection.execute(
            sa.text("SELECT item_key FROM period_checklist_items WHERE period_id = :period_id"),
            {"period_id": period["id"]},
        ).scalars().all())
        for step, key, phase, title, description in definitions:
            if key in existing:
                continue
            connection.execute(sa.text(
                "INSERT INTO period_checklist_items "
                "(id, period_id, tenant_id, step_number, item_key, phase, title, description, status) "
                "VALUES (:id, :period_id, :tenant_id, :step, :key, :phase, :title, :description, 'PENDING')"
            ), {
                "id": str(uuid.uuid4()), "period_id": period["id"],
                "tenant_id": period["tenant_id"], "step": step, "key": key,
                "phase": phase, "title": title, "description": description,
            })


def downgrade():
    connection = op.get_bind()
    connection.execute(sa.text(
        "DELETE FROM period_checklist_items WHERE item_key IN "
        "('cash_reconciliation', 'stock_reconciliation')"
    ))
