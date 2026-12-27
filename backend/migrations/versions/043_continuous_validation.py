"""Queue company checks atomically with source changes, including legacy writers."""
from alembic import op

revision = "043_continuous_validation"
down_revision = "042_validation_centre"
branch_labels = None
depends_on = None

TABLES = ("clients", "documents", "vouchers", "accounting_reviews",
          "document_relationships", "bank_reconciliations", "bank_transactions",
          "ledgers", "parties", "tally_setup_jobs")


def upgrade():
    op.execute("""
        CREATE TABLE validation_changes (
            tenant_id varchar(36) NOT NULL, client_id varchar(36) NOT NULL,
            change_id bigint NOT NULL DEFAULT txid_current(),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY(tenant_id,client_id,change_id)
        )
    """)
    op.execute("CREATE INDEX ix_validation_changes_age ON validation_changes(created_at)")
    op.execute("""
        CREATE TABLE company_validation (
            tenant_id varchar(36) NOT NULL, client_id varchar(36) NOT NULL,
            checked_at timestamptz, release text, result jsonb,
            failures integer NOT NULL DEFAULT 0, retry_at timestamptz,
            PRIMARY KEY(tenant_id,client_id)
        )
    """)
    # One marker per transaction and scope. No shared dirty flag for writers to lock.
    op.execute("""
        CREATE FUNCTION mark_validation_change() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE cid varchar(36); tid varchar(36);
        BEGIN
          FOR i IN 1..2 LOOP
            IF (i=1 AND TG_OP='INSERT') OR (i=2 AND TG_OP='DELETE') THEN CONTINUE; END IF;
            IF i=1 THEN tid:=OLD.tenant_id; ELSE tid:=NEW.tenant_id; END IF;
            IF TG_TABLE_NAME='clients' THEN
              IF i=1 THEN cid:=OLD.id; ELSE cid:=NEW.id; END IF;
            ELSIF TG_TABLE_NAME='bank_transactions' THEN
              IF i=1 THEN
                SELECT client_id INTO cid FROM bank_reconciliations WHERE id=OLD.reconciliation_id AND tenant_id=tid;
              ELSE
                SELECT client_id INTO cid FROM bank_reconciliations WHERE id=NEW.reconciliation_id AND tenant_id=tid;
              END IF;
            ELSE
              IF i=1 THEN cid:=OLD.client_id; ELSE cid:=NEW.client_id; END IF;
            END IF;
            IF tid IS NOT NULL AND cid IS NOT NULL THEN
              INSERT INTO validation_changes(tenant_id,client_id) VALUES(tid,cid) ON CONFLICT DO NOTHING;
            END IF;
          END LOOP;
          RETURN NULL;
        END $$;
    """)
    for table in TABLES:
        update = ("UPDATE OF tenant_id,trn,tally_company,tally_inventory_mappings,tally_setup,is_active"
                  if table == "clients" else "UPDATE")
        op.execute(f"""CREATE TRIGGER validation_changed AFTER INSERT OR DELETE OR {update}
                       ON {table} FOR EACH ROW EXECUTE FUNCTION mark_validation_change()""")
    op.execute("""INSERT INTO validation_changes(tenant_id,client_id)
                  SELECT tenant_id,id FROM clients WHERE tenant_id IS NOT NULL ON CONFLICT DO NOTHING""")


def downgrade():
    for table in TABLES:
        op.execute(f"DROP TRIGGER validation_changed ON {table}")
    op.execute("DROP FUNCTION mark_validation_change()")
    op.drop_table("company_validation")
    op.drop_table("validation_changes")
