"""Store reviewer-supplied month-end expected figures."""
from alembic import op
import sqlalchemy as sa


revision = "012_period_expected_figures"
down_revision = "011_logistics_records"
branch_labels = None
depends_on = None


def upgrade():
    # Month-end tables were missing from the original migration chain. Keep
    # their ID types aligned with the existing VARCHAR(36) tenant/client IDs.
    op.execute("ALTER TABLE clients ADD COLUMN IF NOT EXISTS period_locked_until DATE")
    op.create_table(
        "client_periods",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("client_id", sa.String(36), sa.ForeignKey("clients.id", ondelete="CASCADE"), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("label", sa.String(100), nullable=True),
        sa.Column("is_vat_period", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("vat_quarter_end", sa.Date(), nullable=True),
        sa.Column("status", sa.Enum("OPEN", "CLOSED", "FILED", name="periodstatus"), nullable=False, server_default="OPEN"),
        sa.Column("assigned_to", sa.String(255), nullable=True),
        sa.Column("reviewed_by", sa.String(255), nullable=True),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("filed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expected_figures", sa.JSON(), nullable=False, server_default="{}"),
        sa.UniqueConstraint("client_id", "period_start", name="uq_client_period_start"),
    )
    op.create_index("ix_client_periods_tenant_id", "client_periods", ["tenant_id"])
    op.create_index("ix_client_periods_client_id", "client_periods", ["client_id"])

    op.create_table(
        "period_checklist_items",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("period_id", sa.String(36), sa.ForeignKey("client_periods.id", ondelete="CASCADE"), nullable=False),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("step_number", sa.Integer(), nullable=False),
        sa.Column("item_key", sa.String(80), nullable=False),
        sa.Column("phase", sa.Enum(
            "OPEN_MONTH", "TRANSACTION_ENTRY", "RECONCILIATION",
            "MONTH_END_ADJUSTMENTS", "CLOSE_AND_VERIFY", "FILING",
            name="checklistphase",
        ), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("status", sa.Enum("PENDING", "IN_PROGRESS", "COMPLETE", "NOT_APPLICABLE", name="checkliststatus"), nullable=False, server_default="PENDING"),
        sa.Column("completed_by", sa.String(255), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.UniqueConstraint("period_id", "item_key", name="uq_period_item_key"),
    )
    op.create_index("ix_period_checklist_items_period_id", "period_checklist_items", ["period_id"])
    op.create_index("ix_period_checklist_items_tenant_id", "period_checklist_items", ["tenant_id"])

    op.create_table(
        "vat_returns",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("period_id", sa.String(36), sa.ForeignKey("client_periods.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("status", sa.Enum("DRAFT", "APPROVED", "SUBMITTED", name="vatreturnstatus"), nullable=False, server_default="DRAFT"),
        *[
            sa.Column(f"{name}_{suffix}", sa.Numeric(15, 2), nullable=True, server_default="0")
            for name, suffixes in (
                ("box1", ("amount", "vat")), ("box2", ("amount", "vat")),
                ("box3", ("amount", "vat")), ("box4", ("amount",)),
                ("box5", ("amount",)), ("box6", ("amount", "vat")),
                ("box7", ("amount", "vat")), ("box9", ("amount", "vat")),
                ("box10", ("amount", "vat")), ("box11", ("amount", "vat")),
                ("box12", ("amount", "vat")),
            )
            for suffix in suffixes
        ],
        sa.Column("box8_total_output_vat", sa.Numeric(15, 2), nullable=True, server_default="0"),
        sa.Column("box13_total_input_vat", sa.Numeric(15, 2), nullable=True, server_default="0"),
        sa.Column("box14_net_vat_due", sa.Numeric(15, 2), nullable=True, server_default="0"),
        sa.Column("emaratax_ref", sa.String(100), nullable=True),
        sa.Column("ack_file_path", sa.String(500), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approved_by", sa.String(255), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True, server_default=sa.func.now()),
    )
    op.create_index("ix_vat_returns_period_id", "vat_returns", ["period_id"], unique=True)
    op.create_index("ix_vat_returns_tenant_id", "vat_returns", ["tenant_id"])


def downgrade():
    op.drop_index("ix_vat_returns_tenant_id", table_name="vat_returns")
    op.drop_index("ix_vat_returns_period_id", table_name="vat_returns")
    op.drop_table("vat_returns")
    op.drop_index("ix_period_checklist_items_tenant_id", table_name="period_checklist_items")
    op.drop_index("ix_period_checklist_items_period_id", table_name="period_checklist_items")
    op.drop_table("period_checklist_items")
    op.drop_index("ix_client_periods_client_id", table_name="client_periods")
    op.drop_index("ix_client_periods_tenant_id", table_name="client_periods")
    op.drop_table("client_periods")
    # This column may predate this migration in deployed databases; preserve it
    # on downgrade because voucher posting guards also depend on it.
