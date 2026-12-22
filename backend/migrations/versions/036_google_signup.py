"""Bind a pending signup to the Google subject verified by the server."""
from alembic import op
import sqlalchemy as sa

revision = "036_google_signup"
down_revision = "035_firm_subscriptions"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("signup_challenges", sa.Column("google_subject", sa.String(255)))


def downgrade():
    op.drop_column("signup_challenges", "google_subject")
