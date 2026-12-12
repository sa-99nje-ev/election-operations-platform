"""M05: election-scoped candidates and administrative cursor indexes."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = 'b8c05e9d1f72'
down_revision = 'a7b04d9c8e65'
branch_labels = None
depends_on = None


def upgrade():
    op.create_unique_constraint('uq_candidate_id_constituency', 'candidates', ['id', 'constituency_id'])
    op.create_table('election_candidates',
        sa.Column('election_id', pg.UUID(as_uuid=True), sa.ForeignKey('elections.id', ondelete='RESTRICT'), primary_key=True),
        sa.Column('candidate_id', pg.UUID(as_uuid=True), primary_key=True),
        sa.Column('constituency_id', pg.UUID(as_uuid=True), nullable=False),
        sa.Column('status', sa.String(20), server_default='REGISTERED', nullable=False),
        sa.Column('registered_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('registered_by', pg.UUID(as_uuid=True), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=True),
        sa.Column('withdrawn_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['candidate_id','constituency_id'], ['candidates.id','candidates.constituency_id'], name='fk_ec_candidate_constituency', ondelete='RESTRICT'),
        sa.CheckConstraint("(status='REGISTERED' AND withdrawn_at IS NULL) OR (status='WITHDRAWN' AND withdrawn_at IS NOT NULL)", name='ck_election_candidate_state'))
    op.execute("""INSERT INTO election_candidates(election_id,candidate_id,constituency_id,status,registered_at,registered_by)
        SELECT v.election_id,v.candidate_id,c.constituency_id,'REGISTERED',COALESCE(min(v.voted_at),now()),NULL
        FROM voting_records v JOIN candidates c ON c.id=v.candidate_id
        GROUP BY v.election_id,v.candidate_id,c.constituency_id ON CONFLICT DO NOTHING""")
    op.execute('ALTER TABLE voting_records ADD CONSTRAINT fk_vote_election_candidate FOREIGN KEY (election_id,candidate_id) REFERENCES election_candidates(election_id,candidate_id) ON DELETE RESTRICT NOT VALID')
    op.execute('ALTER TABLE voting_records VALIDATE CONSTRAINT fk_vote_election_candidate')
    op.create_index('ix_ec_election_scope_status','election_candidates',['election_id','constituency_id','status'])
    op.create_index('ix_vote_election_candidate','voting_records',['election_id','candidate_id'])
    for table in ('voters','candidates','polling_booths'):
        op.add_column(table,sa.Column('created_at',sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False))
        op.create_index('ix_'+table+'_scope_cursor',table,['constituency_id','created_at','id'])
        op.create_index('ix_'+table+'_cursor',table,['created_at','id'])
    op.create_index('ix_elections_cursor','elections',['created_at','id'])


def downgrade():
    # Backfilled rows are reproducible from retained votes. Explicit registration evidence is not.
    if op.get_bind().execute(sa.text('SELECT count(*) FROM election_candidates WHERE registered_by IS NOT NULL OR status=\'WITHDRAWN\'')).scalar_one():
        raise RuntimeError('Candidacy downgrade blocked: explicit registration evidence exists')
    op.drop_index('ix_elections_cursor',table_name='elections')
    for table in ('voters','candidates','polling_booths'):
        op.drop_index('ix_'+table+'_cursor',table_name=table)
        op.drop_index('ix_'+table+'_scope_cursor',table_name=table)
        op.drop_column(table,'created_at')
    op.drop_index('ix_vote_election_candidate',table_name='voting_records')
    op.drop_constraint('fk_vote_election_candidate','voting_records',type_='foreignkey')
    op.drop_index('ix_ec_election_scope_status',table_name='election_candidates')
    op.drop_table('election_candidates')
    op.drop_constraint('uq_candidate_id_constituency','candidates',type_='unique')
