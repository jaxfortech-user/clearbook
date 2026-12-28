"""Explicit, expiring company master authorizations."""
from alembic import op
revision="047_automation_grants"
down_revision="046_company_policies"
branch_labels=None
depends_on=None

def upgrade():
    op.execute("""CREATE TABLE automation_grants (
      id varchar(36) PRIMARY KEY, tenant_id varchar(36) NOT NULL, client_id varchar(36) NOT NULL,
      company_guid varchar(255) NOT NULL, actor_id varchar(36) NOT NULL, policy_revision integer NOT NULL,
      specs json NOT NULL, expires_at timestamp NOT NULL, active boolean NOT NULL, revision integer NOT NULL,
      CONSTRAINT uq_automation_grant_scope UNIQUE(tenant_id,client_id,company_guid))""")
    op.execute("CREATE INDEX ix_automation_grants_tenant ON automation_grants(tenant_id)")
    op.execute("CREATE INDEX ix_automation_grants_client ON automation_grants(client_id)")

def downgrade():
    op.execute("DROP TABLE automation_grants")
