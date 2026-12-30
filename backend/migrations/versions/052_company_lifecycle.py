"""Archive, restore and erase one company: test mark, a TRN that an archived company does not hold, erasure records."""
from alembic import op
import sqlalchemy as sa

revision = "052_company_lifecycle"
down_revision = "051_month_notes"
branch_labels = depends_on = None


def upgrade():
    # Null means the company was added before anyone was asked. New companies are always true or false.
    op.add_column("clients", sa.Column("is_test", sa.Boolean(), nullable=True))
    op.drop_index("uq_clients_tenant_trn_root", table_name="clients")
    op.create_index("uq_clients_tenant_trn_root", "clients", ["tenant_id", "trn"], unique=True,
                    postgresql_where=sa.text("parent_client_id IS NULL AND is_active"))
    op.create_table(
        "company_erasures",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("company_name", sa.String(255), nullable=False),
        sa.Column("was_test", sa.Boolean(), nullable=False),
        sa.Column("actor", sa.String(255), nullable=False),
        sa.Column("counts", sa.JSON(), nullable=False),
        sa.Column("files", sa.JSON(), nullable=False),
        sa.Column("files_state", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade():
    op.drop_table("company_erasures")
    op.drop_index("uq_clients_tenant_trn_root", table_name="clients")
    op.create_index("uq_clients_tenant_trn_root", "clients", ["tenant_id", "trn"], unique=True,
                    postgresql_where=sa.text("parent_client_id IS NULL"))
    op.drop_column("clients", "is_test")
