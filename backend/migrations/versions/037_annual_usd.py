"""Annual USD agreements and monthly usage statements."""
from alembic import op
import sqlalchemy as sa

revision = "037_annual_usd"
down_revision = "036_google_signup"
branch_labels = depends_on = None


def upgrade():
    op.add_column("firm_subscriptions", sa.Column("annual_cents", sa.Integer()))
    op.create_table("firm_bills",
        sa.Column("tenant_id", sa.String(36), sa.ForeignKey("firm_subscriptions.tenant_id"), primary_key=True),
        sa.Column("period", sa.DateTime(), primary_key=True),
        sa.Column("month", sa.String(7), primary_key=True),
        sa.Column("kind", sa.String(12), primary_key=True),
        sa.Column("plan", sa.String(20), nullable=False),
        sa.Column("unit_cents", sa.Integer(), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False))
    op.create_index("ix_usage_term_state", "firm_usage", ["tenant_id", "period", "state"])
    op.execute("UPDATE firm_subscriptions SET documents=GREATEST(25, documents), pages=0 WHERE plan='trial'")


def downgrade():
    raise RuntimeError("Retain historical bills. Roll back the application without dropping billing data.")
