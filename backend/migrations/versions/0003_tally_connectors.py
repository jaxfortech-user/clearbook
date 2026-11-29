"""per-machine Tally connectors

Adds tally_connectors (one row per Tally PC) and clients.connector_id.
Backfills: every tenant with an existing connector key gets one default
connector that reuses that key, and all its clients are assigned to it,
so installed ClearbookConnector.exe builds keep connecting unchanged.

Revision ID: 0003_tally_connectors
Revises: 0002_phase1
"""
from alembic import op
import sqlalchemy as sa

revision = "0003_tally_connectors"
down_revision = "0002_phase1"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "tally_connectors",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("api_key", sa.String(64), nullable=False, unique=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="offline"),
        sa.Column("last_seen_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
    )

    op.add_column("clients", sa.Column("connector_id", sa.String(36), nullable=True))
    op.create_index("ix_clients_connector_id", "clients", ["connector_id"])

    # Backfill: one default connector per tenant that already has a key.
    op.execute(
        """
        INSERT INTO tally_connectors (id, tenant_id, name, api_key, status, created_at)
        SELECT gen_random_uuid()::text, t.id, 'Default Tally PC', t.connector_api_key,
               'offline', now()
        FROM tenants t
        WHERE t.connector_api_key IS NOT NULL
        """
    )
    op.execute(
        """
        UPDATE clients c
        SET connector_id = tc.id
        FROM tally_connectors tc
        WHERE tc.tenant_id = c.tenant_id
        """
    )


def downgrade():
    op.drop_index("ix_clients_connector_id", table_name="clients")
    op.drop_column("clients", "connector_id")
    op.drop_table("tally_connectors")
