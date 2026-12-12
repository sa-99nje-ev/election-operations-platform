"""M07: dual-control demonstration account activation, following M08."""
from alembic import op
import sqlalchemy as sa

revision = 'f6a07b8c9d54'
down_revision = 'e5f08a7b9c43'
branch_labels = None
depends_on = None


# Explicit fixed search path on privileged routines. The schema is obtained from
# the migration connection, so disposable migration-test schemas remain isolated.
def qualified_schema():
    bind = op.get_bind()
    return bind.dialect.identifier_preparer.quote_identifier(bind.scalar(sa.text('SELECT current_schema()')))


def upgrade():
    op.drop_constraint('ck_voter_status', 'voters', type_='check')
    op.create_check_constraint('ck_voter_status', 'voters', "status IN ('active','inactive','suspended','pending_activation')")
    op.create_table('account_activations',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('voter_id', sa.Uuid(), sa.ForeignKey('voters.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('verification_id', sa.Uuid(), sa.ForeignKey('identity_verifications.id', ondelete='RESTRICT'), nullable=False, unique=True),
        sa.Column('approved_by', sa.Uuid(), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('code_hash', sa.String(64), nullable=False, unique=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('status', sa.String(10), nullable=False, server_default='PENDING'),
        sa.Column('consumed_user_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=True, unique=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('consumed_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('PENDING','CONSUMED','EXPIRED','REVOKED')", name='ck_activation_status'),
        sa.CheckConstraint('length(code_hash)=64', name='ck_activation_code_hash_length'),
        sa.CheckConstraint('expires_at > created_at', name='ck_activation_expiry'),
        sa.CheckConstraint("(status='CONSUMED' AND consumed_user_id IS NOT NULL AND consumed_at IS NOT NULL) OR (status<>'CONSUMED' AND consumed_user_id IS NULL AND consumed_at IS NULL)", name='ck_activation_consumption'),
    )
    op.create_index('uq_activation_pending_voter', 'account_activations', ['voter_id'], unique=True, postgresql_where=sa.text("status='PENDING'"))
    schema = qualified_schema()
    # M08 user trigger stays intact. API cannot insert a Voter or set voter.user_id
    # directly. SECURITY DEFINER routines run as the non-superuser schema owner.
    op.execute(f'''
        CREATE FUNCTION {schema}.guard_demo_voter_binding() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, {schema}, pg_temp AS $$
        BEGIN
          IF pg_has_role(current_user, 'election_api_role', 'MEMBER')
             AND NOT (SELECT rolsuper FROM pg_roles WHERE rolname=current_user) THEN
            IF TG_OP='INSERT' THEN
              IF NEW.user_id IS NOT NULL OR NEW.status<>'pending_activation' THEN
                RAISE EXCEPTION 'Direct voter account binding prohibited' USING ERRCODE='42501';
              END IF;
            ELSIF NEW.user_id IS DISTINCT FROM OLD.user_id OR
                  (OLD.status='pending_activation' AND NEW.status IS DISTINCT FROM OLD.status) OR
                  (NEW.status='pending_activation' AND OLD.status IS DISTINCT FROM NEW.status) THEN
              RAISE EXCEPTION 'Direct voter account binding prohibited' USING ERRCODE='42501';
            END IF;
          END IF;
          RETURN NEW;
        END; $$
    ''')
    op.execute(f'CREATE TRIGGER guard_demo_voter_binding BEFORE INSERT OR UPDATE ON {schema}.voters FOR EACH ROW EXECUTE FUNCTION {schema}.guard_demo_voter_binding()')
    op.execute(f'REVOKE ALL ON FUNCTION {schema}.guard_demo_voter_binding() FROM PUBLIC')
    op.execute(f'''
        CREATE FUNCTION {schema}.approve_demo_activation(p_voter uuid, p_verification uuid,
            p_approver uuid, p_hash text, p_id uuid)
        RETURNS TABLE(activation_id uuid, expires_at timestamptz, expired_activation_id uuid)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, {schema}, pg_temp AS $$
        DECLARE v voters%ROWTYPE; old_id uuid; moment timestamptz; expiry timestamptz;
        BEGIN
          SELECT * INTO v FROM voters WHERE id=p_voter FOR UPDATE;
          IF NOT FOUND OR v.status<>'pending_activation' OR v.user_id IS NOT NULL THEN
            RAISE EXCEPTION 'Activation approval unavailable' USING ERRCODE='P0001';
          END IF;
          IF p_hash IS NULL OR p_hash !~ '^[0-9a-f]{{64}}$' OR p_id IS NULL THEN
            RAISE EXCEPTION 'Invalid activation material' USING ERRCODE='22023';
          END IF;
          IF NOT EXISTS (SELECT 1 FROM users u WHERE u.id=p_approver AND u.role IN ('Admin','Election_Officer')
                     AND u.is_active AND NOT u.must_change_password) OR NOT EXISTS (
              SELECT 1 FROM identity_verifications iv JOIN users officer ON officer.id=iv.officer_id
              WHERE iv.id=p_verification AND iv.voter_id=p_voter AND iv.method='IN_PERSON'
                AND officer.id<>p_approver AND officer.is_active AND NOT officer.must_change_password
                AND officer.role IN ('Admin','Election_Officer','Polling_Officer')
                AND (officer.role<>'Polling_Officer' OR officer.constituency_id=v.constituency_id)) THEN
            RAISE EXCEPTION 'Activation approval unavailable' USING ERRCODE='P0001';
          END IF;
          moment := clock_timestamp();
          IF EXISTS (SELECT 1 FROM account_activations a WHERE a.verification_id=p_verification) THEN
            RAISE EXCEPTION 'Verification already used' USING ERRCODE='P0001';
          END IF;
          IF EXISTS (SELECT 1 FROM account_activations a WHERE a.voter_id=p_voter AND a.status='PENDING' AND a.expires_at>moment) THEN
            RAISE EXCEPTION 'Activation already pending' USING ERRCODE='P0001';
          END IF;
          UPDATE account_activations a SET status='EXPIRED' WHERE a.voter_id=p_voter AND a.status='PENDING'
            AND a.expires_at<=moment RETURNING a.id INTO old_id;
          expiry := moment + interval '24 hours';
          INSERT INTO account_activations(id,voter_id,verification_id,approved_by,code_hash,expires_at,status,created_at)
            VALUES(p_id,p_voter,p_verification,p_approver,p_hash,expiry,'PENDING',moment);
          RETURN QUERY SELECT p_id, expiry, old_id;
        END; $$
    ''')
    op.execute(f'REVOKE ALL ON FUNCTION {schema}.approve_demo_activation(uuid,uuid,uuid,text,uuid) FROM PUBLIC')
    op.execute(f'''
        CREATE FUNCTION {schema}.consume_demo_activation(p_hash text, p_username text, p_password_hash text, p_user uuid)
        RETURNS TABLE(user_id uuid, voter_id uuid)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, {schema}, pg_temp AS $$
        DECLARE v_id uuid; v voters%ROWTYPE; a account_activations%ROWTYPE; moment timestamptz;
        BEGIN
          IF p_hash IS NULL OR p_hash !~ '^[0-9a-f]{{64}}$' THEN RETURN; END IF;
          IF p_username IS NULL OR p_username !~ '^[a-z0-9][a-z0-9_.-]{{2,49}}$'
             OR p_password_hash IS NULL OR p_password_hash NOT LIKE '$argon2id$%' OR length(p_password_hash)>255 OR p_user IS NULL THEN
            RAISE EXCEPTION 'Invalid account material' USING ERRCODE='22023';
          END IF;
          -- Both approval and consumption lock the voter FIRST. Initial lookup
          -- is nonlocking; recheck the credential and clock under the locks.
          SELECT x.voter_id INTO v_id FROM account_activations x WHERE x.code_hash=p_hash AND x.status='PENDING' AND x.expires_at>clock_timestamp();
          IF NOT FOUND THEN RETURN; END IF;
          SELECT * INTO v FROM voters WHERE id=v_id FOR UPDATE;
          IF NOT FOUND OR v.user_id IS NOT NULL OR v.status<>'pending_activation' THEN RETURN; END IF;
          SELECT x.* INTO a FROM account_activations x WHERE x.code_hash=p_hash AND x.voter_id=v_id FOR UPDATE;
          moment := clock_timestamp();
          IF NOT FOUND OR a.status<>'PENDING' OR a.expires_at<=moment THEN RETURN; END IF;
          INSERT INTO users(id,username,role,is_active,hashed_password,password_hash,must_change_password,password_changed_at)
            VALUES(p_user,p_username,'Voter',true,p_password_hash,p_password_hash,false,moment);
          UPDATE voters SET user_id=p_user,status='active' WHERE id=v_id;
          UPDATE account_activations SET status='CONSUMED',consumed_user_id=p_user,consumed_at=moment WHERE id=a.id;
          RETURN QUERY SELECT p_user,v_id;
        END; $$
    ''')
    op.execute(f'REVOKE ALL ON FUNCTION {schema}.consume_demo_activation(text,text,text,uuid) FROM PUBLIC')


def downgrade():
    bind = op.get_bind()
    if bind.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM account_activations) OR EXISTS (SELECT 1 FROM voters WHERE status='pending_activation')")):
        raise RuntimeError('Activation downgrade blocked: preserve activation evidence and pending voters')
    schema = qualified_schema()
    op.execute(f'DROP FUNCTION {schema}.consume_demo_activation(text,text,text,uuid)')
    op.execute(f'DROP FUNCTION {schema}.approve_demo_activation(uuid,uuid,uuid,text,uuid)')
    op.execute(f'DROP TRIGGER guard_demo_voter_binding ON {schema}.voters')
    op.execute(f'DROP FUNCTION {schema}.guard_demo_voter_binding()')
    op.drop_index('uq_activation_pending_voter', table_name='account_activations')
    op.drop_table('account_activations')
    op.drop_constraint('ck_voter_status', 'voters', type_='check')
    op.create_check_constraint('ck_voter_status', 'voters', "status IN ('active','inactive','suspended')")
