"""Refresh saved relationship suggestions and grouped findings for every company."""
from alembic import op

revision = "044_resolution_refresh"
down_revision = "043_continuous_validation"
branch_labels = None
depends_on = None


def refresh():
    op.execute("""INSERT INTO validation_changes(tenant_id,client_id)
                  SELECT tenant_id,id FROM clients WHERE tenant_id IS NOT NULL
                  ON CONFLICT DO NOTHING""")


def upgrade():
    # Older installations already have these application columns. A database
    # built solely from the migration chain can be missing them. Avoid taking
    # an exclusive vouchers lock when there is nothing to add.
    import sqlalchemy as sa
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("vouchers")}
    definitions = {
        "currency":"varchar(10)", "approved_entries":"json", "approved_by":"varchar(255)",
        "approved_at":"timestamp", "created_by":"varchar(255)", "rejection_reason":"text",
        "tally_voucher_id":"varchar(100)", "tally_company":"varchar(255)", "line_items":"jsonb",
        "bill_ref":"varchar(255)", "bill_party":"varchar(255)", "template_name":"varchar(255)",
        "is_recurring":"boolean NOT NULL DEFAULT false", "is_settled":"boolean NOT NULL DEFAULT false",
        "settled_ref":"varchar(255)", "settled_date":"date", "invoice_subtype":"varchar(50)",
        "stock_items":"json", "dispatch_details":"text", "party_address":"text",
    }
    missing = [f"ADD COLUMN IF NOT EXISTS {name} {definition}"
               for name,definition in definitions.items() if name not in existing]
    if missing:
        op.execute("ALTER TABLE vouchers " + ", ".join(missing))
    refresh()


def downgrade():
    # Never drop legacy application columns or the records they contain.
    # Keep reviewer history and invalidate the derived report for the prior engine.
    refresh()
