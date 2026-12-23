"""Independent Tally workspaces sharing source evidence."""
from alembic import op
import sqlalchemy as sa

revision = "038_tally_workspaces"
down_revision = "037_annual_usd"
branch_labels = depends_on = None


def upgrade():
    op.add_column("clients", sa.Column("parent_client_id", sa.String(36)))
    op.create_index("ix_clients_parent_client_id", "clients", ["parent_client_id"])
    op.drop_constraint("uq_clients_tenant_trn", "clients", type_="unique")
    op.create_index("uq_clients_tenant_trn_root", "clients", ["tenant_id", "trn"],
                    unique=True, postgresql_where=sa.text("parent_client_id IS NULL"))
    op.create_unique_constraint("uq_client_destination_pc", "clients", ["parent_client_id", "connector_id"])
    op.add_column("documents", sa.Column("source_document_id", sa.String(36)))
    op.add_column("documents", sa.Column("shared_source_hash", sa.String(64)))
    op.create_index("ix_documents_source_document_id", "documents", ["source_document_id"])
    op.create_index("uq_shared_document", "documents", ["client_id", "source_document_id"],
                    unique=True, postgresql_where=sa.text("source_document_id IS NOT NULL"))


def downgrade():
    raise RuntimeError("Retain Tally workspace posting history when rolling back.")
