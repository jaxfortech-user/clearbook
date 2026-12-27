"""Record changed dependencies without copying original text or personal details."""
from alembic import op

revision = "045_decision_history"
down_revision = "044_resolution_refresh"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE IF NOT EXISTS accounting_decision_history (
        id bigserial PRIMARY KEY, tenant_id varchar(36) NOT NULL, client_id varchar(36) NOT NULL,
        document_id varchar(36) NOT NULL, recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        release text, previous_version text, decision jsonb
    )""")
    op.execute("""CREATE INDEX IF NOT EXISTS ix_decision_source
        ON accounting_decision_history(tenant_id,client_id,document_id,id DESC)""")
    op.execute("""CREATE FUNCTION remember_accounting_decision() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE old_graph jsonb; new_graph jsonb;
        BEGIN
          old_graph := COALESCE(OLD.result->'decision_graph','{}'::jsonb);
          new_graph := COALESCE(NEW.result->'decision_graph','{}'::jsonb);
          INSERT INTO accounting_decision_history(tenant_id,client_id,document_id,release,previous_version,decision)
          SELECT OLD.tenant_id, OLD.client_id, COALESCE(n.key,o.key), NEW.release, o.value->>'version', n.value
          FROM jsonb_each(old_graph) o FULL JOIN jsonb_each(new_graph) n ON n.key=o.key
          WHERE o.value IS DISTINCT FROM n.value;
          RETURN NULL;
        END $$""")
    op.execute("""CREATE TRIGGER save_decision_history AFTER UPDATE OF result OR DELETE ON company_validation
                  FOR EACH ROW EXECUTE FUNCTION remember_accounting_decision()""")
    op.execute("""INSERT INTO validation_changes(tenant_id,client_id)
                  SELECT tenant_id,id FROM clients WHERE is_active AND tenant_id IS NOT NULL
                  ON CONFLICT DO NOTHING""")


def downgrade():
    op.execute("DROP TRIGGER save_decision_history ON company_validation")
    op.execute("DROP FUNCTION remember_accounting_decision()")
    # Retain evidence of prior decisions through a rollback.
    op.execute("""UPDATE company_validation SET result=result-'decision_graph' WHERE result ? 'decision_graph'""")
    op.execute("""INSERT INTO validation_changes(tenant_id,client_id)
                  SELECT tenant_id,id FROM clients WHERE is_active AND tenant_id IS NOT NULL
                  ON CONFLICT DO NOTHING""")
