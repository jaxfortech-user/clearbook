"""Durable preparation, review and background posting."""
from alembic import op
import sqlalchemy as sa
revision='027_accounting_work_queue'
down_revision='026_accounting_workflow'
branch_labels=None
depends_on=None

def upgrade():
    op.create_table('accounting_jobs',
        sa.Column('id',sa.String(36),primary_key=True),sa.Column('tenant_id',sa.String(36),nullable=False),
        sa.Column('client_id',sa.String(36)),sa.Column('actor_id',sa.String(36),nullable=False),
        sa.Column('action',sa.String(20),nullable=False),sa.Column('target_id',sa.String(36),nullable=False),
        sa.Column('request_key',sa.String(128),nullable=False),sa.Column('state',sa.String(20),nullable=False),
        sa.Column('attempts',sa.Integer(),nullable=False),sa.Column('lease_token',sa.String(36)),
        sa.Column('rerun_requested',sa.Boolean(),nullable=False,server_default=sa.false()),
        sa.Column('approved_fingerprint',sa.String(64)),
        sa.Column('lease_until',sa.DateTime()),sa.Column('available_at',sa.DateTime(),nullable=False),
        sa.Column('result',sa.JSON(),nullable=False),sa.Column('created_at',sa.DateTime(),nullable=False),
        sa.Column('updated_at',sa.DateTime(),nullable=False),
        sa.UniqueConstraint('tenant_id','request_key',name='uq_accounting_job_request'))
    for col in ('tenant_id','client_id'): op.create_index('ix_accounting_jobs_'+col,'accounting_jobs',[col])
    op.create_index('ix_accounting_job_claim','accounting_jobs',['state','available_at'])
    op.create_index('ix_accounting_job_target','accounting_jobs',['tenant_id','client_id','target_id','created_at'])
    op.create_index('uq_accounting_pending_source','accounting_jobs',['tenant_id','action','target_id'],unique=True,
        postgresql_where=sa.text("state IN ('queued','running','retry') AND action IN ('extract','prepare')"))
    op.create_table('accounting_reviews',sa.Column('document_id',sa.String(36),primary_key=True),
        sa.Column('tenant_id',sa.String(36),nullable=False),sa.Column('client_id',sa.String(36),nullable=False),
        sa.Column('voucher_id',sa.String(36)),sa.Column('state',sa.String(32),nullable=False),
        sa.Column('issues',sa.JSON(),nullable=False),sa.Column('fingerprint',sa.String(64)),
        sa.Column('confirmed_source_hash',sa.String(64)),sa.Column('source_reviewed_by',sa.String(255)),
        sa.Column('source_reviewed_at',sa.DateTime()),
        sa.Column('updated_at',sa.DateTime(),nullable=False))
    for col in ('tenant_id','client_id'): op.create_index('ix_accounting_reviews_'+col,'accounting_reviews',[col])
    op.add_column('documents',sa.Column('content_hash',sa.String(64),nullable=True))
    op.create_index('uq_document_content','documents',['tenant_id','client_id','content_hash'],unique=True,
                    postgresql_where=sa.text("content_hash IS NOT NULL AND status <> 'archived'"))

def downgrade():
    op.drop_index('uq_document_content',table_name='documents')
    op.drop_column('documents','content_hash')
    op.drop_table('accounting_reviews')
    op.drop_table('accounting_jobs')
