"""Persist reviewed evidence-bound relationships between source documents."""
from alembic import op
import sqlalchemy as sa

revision = '041_document_relationship_review'
down_revision = '040_reviewed_accounting'
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        'document_relationships',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('tenant_id', sa.String(36), nullable=False),
        sa.Column('client_id', sa.String(36), nullable=False),
        sa.Column('kind', sa.String(40), nullable=False),
        sa.Column('source_document_id', sa.String(36), nullable=False),
        sa.Column('related_document_id', sa.String(36), nullable=False),
        sa.Column('source_locator', sa.String(128), nullable=False, server_default=''),
        sa.Column('state', sa.String(20), nullable=False, server_default='suggested'),
        sa.Column('confidence', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('reasons', sa.JSON(), nullable=False),
        sa.Column('evidence', sa.JSON(), nullable=False),
        sa.Column('source_fingerprint', sa.String(64), nullable=False),
        sa.Column('related_fingerprint', sa.String(64), nullable=False),
        sa.Column('reviewed_by', sa.String(255), nullable=True),
        sa.Column('reviewed_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.UniqueConstraint('tenant_id','client_id','kind','source_document_id','related_document_id','source_locator',
                            name='uq_document_relationship_pair'),
    )
    op.create_index('ix_document_relationship_company_state','document_relationships',['tenant_id','client_id','state'])
    op.create_index('ix_document_relationships_tenant_id','document_relationships',['tenant_id'])
    op.create_index('ix_document_relationships_client_id','document_relationships',['client_id'])
    op.create_index('ix_document_relationships_source_document_id','document_relationships',['source_document_id'])
    op.create_index('ix_document_relationships_related_document_id','document_relationships',['related_document_id'])


def downgrade():
    op.drop_index('ix_document_relationships_related_document_id',table_name='document_relationships')
    op.drop_index('ix_document_relationships_source_document_id',table_name='document_relationships')
    op.drop_index('ix_document_relationships_client_id',table_name='document_relationships')
    op.drop_index('ix_document_relationships_tenant_id',table_name='document_relationships')
    op.drop_index('ix_document_relationship_company_state',table_name='document_relationships')
    op.drop_table('document_relationships')
