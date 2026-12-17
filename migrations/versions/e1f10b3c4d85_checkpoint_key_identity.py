"""M10: identify checkpoint signing keys without rewriting legacy signatures."""
from alembic import op
import sqlalchemy as sa
revision='e1f10b3c4d85'
down_revision='d0e09a2f3b94'
branch_labels=None
depends_on=None

def upgrade():
    op.add_column('audit_checkpoints',sa.Column('key_id',sa.String(64),nullable=True))
    op.create_check_constraint('ck_checkpoint_key_id','audit_checkpoints',"key_id IS NULL OR length(key_id)=64")
    op.create_index('uq_checkpoint_key_prefix','audit_checkpoints',['key_id','last_sequence'],unique=True,postgresql_where=sa.text('key_id IS NOT NULL'))

def downgrade():
    if op.get_bind().scalar(sa.text('SELECT count(*) FROM audit_checkpoints WHERE key_id IS NOT NULL')):
        raise RuntimeError('Checkpoint downgrade blocked: preserve signed evidence')
    op.drop_index('uq_checkpoint_key_prefix',table_name='audit_checkpoints')
    op.drop_constraint('ck_checkpoint_key_id','audit_checkpoints',type_='check')
    op.drop_column('audit_checkpoints','key_id')
