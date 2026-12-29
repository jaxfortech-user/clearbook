"""One approval for a month of entries, posted in order by the background worker."""
from alembic import op

revision = "049_posting_runs"
down_revision = "048_posting_authority"
branch_labels = depends_on = None


def upgrade():
    op.execute("""CREATE TABLE posting_runs (
      id varchar(36) PRIMARY KEY, tenant_id varchar(36) NOT NULL, client_id varchar(36) NOT NULL,
      month varchar(7) NOT NULL, actor_id varchar(36) NOT NULL, state varchar(20) NOT NULL,
      items json NOT NULL, created_at timestamp NOT NULL, updated_at timestamp NOT NULL)""")
    op.execute("CREATE INDEX ix_posting_runs_scope ON posting_runs(tenant_id, client_id, month)")
    op.execute("""CREATE UNIQUE INDEX uq_posting_run_open ON posting_runs(tenant_id, client_id, month)
      WHERE state IN ('running','needs_attention')""")


def downgrade():
    op.execute("DROP TABLE posting_runs")
