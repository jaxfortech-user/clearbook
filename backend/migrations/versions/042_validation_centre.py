"""Persist private validation runs and frozen review evidence."""
from alembic import op
import sqlalchemy as sa

revision = "042_validation_centre"
down_revision = "041_document_relationship_review"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("validation_runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("author", sa.String(), nullable=False),
        sa.Column("reviewer", sa.String()),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("mode", sa.String(24), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created", sa.DateTime(), nullable=False),
        sa.Column("updated", sa.DateTime(), nullable=False),
        sa.Column("release", sa.String(150)),
        sa.Column("pin", sa.String(64)),
        sa.Column("lease", sa.String(36)),
        sa.Column("progress", sa.Integer(), nullable=False),
        sa.Column("total", sa.Integer(), nullable=False),
        *[sa.Column(name, sa.JSON(), nullable=False) for name in ("sources","answers","events","tasks")],
        sa.Column("report", sa.JSON()))
    op.create_index("ix_validation_firm", "validation_runs", ["tenant_id","created"])
    op.create_index("ix_validation_queue", "validation_runs", ["state","updated"])


def downgrade():
    op.drop_table("validation_runs")
