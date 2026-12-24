"""Source-bound extended accounting review and posting context."""
from alembic import op
import sqlalchemy as sa

revision = '040_reviewed_accounting'
down_revision = '039_tally_pairing'
branch_labels = depends_on = None

def upgrade():
    op.add_column('documents',sa.Column('accounting_review',sa.JSON(),nullable=True))
    op.add_column('vouchers',sa.Column('accounting_context',sa.JSON(),nullable=True))
    op.add_column('documents',sa.Column('bundle_parent_id',sa.String(36),nullable=True))
    op.add_column('documents',sa.Column('bundle_range',sa.String(20),nullable=True))
    op.create_index('ix_documents_bundle_parent_id','documents',['bundle_parent_id'])

def downgrade():
    op.drop_index('ix_documents_bundle_parent_id',table_name='documents')
    op.drop_column('documents','bundle_range')
    op.drop_column('documents','bundle_parent_id')
    op.drop_column('vouchers','accounting_context')
    op.drop_column('documents','accounting_review')
