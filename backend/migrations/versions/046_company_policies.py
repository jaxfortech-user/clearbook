"""Company-specific approved policies."""
from alembic import op
revision = "046_company_policies"
down_revision = "045_decision_history"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE company_policies (
        id varchar(36) PRIMARY KEY, tenant_id varchar(36) NOT NULL, client_id varchar(36) NOT NULL,
        company_guid varchar(255) NOT NULL, revision integer NOT NULL, policy json NOT NULL,
        verified_by varchar(36) NOT NULL, updated_at timestamp NOT NULL,
        CONSTRAINT uq_company_policy_scope UNIQUE(tenant_id,client_id,company_guid))""")
    op.execute("CREATE INDEX ix_company_policies_tenant ON company_policies(tenant_id)")
    op.execute("CREATE INDEX ix_company_policies_client ON company_policies(client_id)")


def downgrade():
    # Policy history is also recorded in audit_log.
    op.execute("DROP TABLE company_policies")
