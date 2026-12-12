"""M06: immutable demonstration result snapshots and digest-bearing audit entries."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = 'c9d06f1e2a83'
down_revision = 'b8c05e9d1f72'
branch_labels = None
depends_on = None


def upgrade():
    # Do not manufacture historical certification evidence or an actor.
    if op.get_bind().execute(sa.text("SELECT count(*) FROM elections WHERE status='CERTIFIED'")).scalar_one():
        raise RuntimeError('M06 preflight: legacy CERTIFIED elections require reviewed evidence migration')
    op.add_column('elections',sa.Column('certified_at',sa.DateTime(timezone=True),nullable=True))
    op.add_column('elections',sa.Column('certified_by',pg.UUID(as_uuid=True),nullable=True))
    op.create_foreign_key('fk_elections_certified_by','elections','users',['certified_by'],['id'],ondelete='RESTRICT')
    op.create_check_constraint('ck_elections_certification_state','elections',"(status='CERTIFIED' AND certified_at IS NOT NULL AND certified_by IS NOT NULL) OR (status<>'CERTIFIED' AND certified_at IS NULL AND certified_by IS NULL)")
    # v1 entries retain their original bytes/hash. M09 will reuse these columns.
    op.add_column('audit_logs',sa.Column('hash_version',sa.SmallInteger(),server_default='1',nullable=False))
    op.add_column('audit_logs',sa.Column('details',sa.Text(),nullable=True))
    op.create_check_constraint('ck_audit_details_version','audit_logs','(hash_version=1 AND details IS NULL) OR (hash_version=2 AND details IS NOT NULL)')
    op.create_table('result_snapshots',
        sa.Column('id',pg.UUID(as_uuid=True),primary_key=True),
        sa.Column('election_id',pg.UUID(as_uuid=True),sa.ForeignKey('elections.id',ondelete='RESTRICT'),nullable=False,unique=True),
        sa.Column('snapshot_json',sa.Text(),nullable=False),
        sa.Column('snapshot_sha256',sa.String(64),nullable=False),
        sa.Column('total_votes',sa.BigInteger(),nullable=False),
        sa.Column('created_by',pg.UUID(as_uuid=True),sa.ForeignKey('users.id',ondelete='RESTRICT'),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False),
        sa.Column('audit_sequence',sa.BigInteger(),sa.ForeignKey('audit_logs.sequence_number',ondelete='RESTRICT'),nullable=False,unique=True),
        sa.CheckConstraint('total_votes >= 0',name='ck_snapshot_votes_nonnegative'),
        sa.CheckConstraint('length(snapshot_sha256)=64',name='ck_snapshot_digest_length'))


def downgrade():
    bind=op.get_bind()
    if bind.execute(sa.text('SELECT count(*) FROM result_snapshots')).scalar_one() or bind.execute(sa.text('SELECT count(*) FROM audit_logs WHERE hash_version<>1')).scalar_one():
        raise RuntimeError('Certification downgrade blocked: preserve snapshot/audit evidence')
    op.drop_table('result_snapshots')
    op.drop_constraint('ck_audit_details_version','audit_logs',type_='check')
    op.drop_column('audit_logs','details')
    op.drop_column('audit_logs','hash_version')
    op.drop_constraint('ck_elections_certification_state','elections',type_='check')
    op.drop_constraint('fk_elections_certified_by','elections',type_='foreignkey')
    op.drop_column('elections','certified_by')
    op.drop_column('elections','certified_at')
