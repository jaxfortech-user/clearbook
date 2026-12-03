"""Client-scoped customer and supplier masters."""
from alembic import op
import sqlalchemy as sa

revision = "020_party_masters"
down_revision = "019_document_retention_controls"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("parties",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("client_id", sa.String(36), sa.ForeignKey("clients.id"), nullable=False, index=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("name_key", sa.String(255), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("address", sa.Text(), nullable=False),
        sa.Column("city", sa.String(100), nullable=False),
        sa.Column("country", sa.String(100), nullable=False),
        sa.Column("trn", sa.String(15)), sa.Column("email", sa.String(255)), sa.Column("phone", sa.String(50)),
        sa.Column("maintain_billwise", sa.Boolean(), nullable=False),
        sa.Column("credit_days", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("sync_status", sa.String(30), nullable=False),
        sa.Column("synced_at", sa.DateTime()),
        sa.Column("synced_company", sa.String(255)),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("client_id", "name_key", name="uq_party_client_name"))


def downgrade():
    op.drop_table("parties")
