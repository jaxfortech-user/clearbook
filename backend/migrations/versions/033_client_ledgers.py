"""Keep legacy shared rows unassigned. Never infer a client from a ledger name."""
from alembic import op
import sqlalchemy as sa

revision = "033_client_ledgers"
down_revision = "032_chat_next_steps"
branch_labels = depends_on = None


def upgrade():
    op.add_column("ledgers", sa.Column("client_id", sa.String(36), sa.ForeignKey("clients.id"), nullable=True))
    op.create_index("ix_ledgers_client_id", "ledgers", ["client_id"])
    op.create_index("uq_client_active_ledger", "ledgers",
                    ["tenant_id", "client_id", sa.text("lower(trim(tally_name))")],
                    unique=True, postgresql_where=sa.text("is_active AND client_id IS NOT NULL"),
                    sqlite_where=sa.text("is_active AND client_id IS NOT NULL"))


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM ledgers WHERE client_id IS NOT NULL LIMIT 1")).first():
        raise RuntimeError("Archive client ledgers before removing client isolation")
    op.drop_index("uq_client_active_ledger", table_name="ledgers")
    op.drop_index("ix_ledgers_client_id", table_name="ledgers")
    op.drop_column("ledgers", "client_id")
