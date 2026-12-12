"""Identity completion: shared abuse counters and narrowly permitted Admin auth state."""
from alembic import op
import sqlalchemy as sa
revision='a7b04d9c8e65'
down_revision='f6a07b8c9d54'
branch_labels=None
depends_on=None


def guard(allow_auth):
    condition = """(OLD.role='Admin' AND (to_jsonb(NEW)-ARRAY['token_version','failed_login_count','locked_until']) IS DISTINCT FROM (to_jsonb(OLD)-ARRAY['token_version','failed_login_count','locked_until']))""" if allow_auth else "OLD.role='Admin'"
    op.execute(f'''
      CREATE OR REPLACE FUNCTION guard_api_user_write() RETURNS trigger LANGUAGE plpgsql AS $$
      DECLARE admin_exists boolean;
      BEGIN
        IF pg_has_role(current_user,'election_api_role','MEMBER') AND NOT (SELECT rolsuper FROM pg_roles WHERE rolname=current_user) THEN
          IF TG_OP='INSERT' THEN
            IF NEW.role NOT IN ('Election_Officer','Polling_Officer','Candidate') THEN
              RAISE EXCEPTION 'User role is not provisionable by API' USING ERRCODE='42501';
            END IF;
            EXECUTE format('SELECT EXISTS (SELECT 1 FROM %I.users WHERE role = ''Admin'' AND is_active)', TG_TABLE_SCHEMA) INTO admin_exists;
            IF NOT admin_exists THEN RAISE EXCEPTION 'Administrator bootstrap required' USING ERRCODE='42501'; END IF;
          ELSIF {condition} OR NEW.role IS DISTINCT FROM OLD.role THEN
            RAISE EXCEPTION 'Administrator or role modification not permitted by API' USING ERRCODE='42501';
          END IF;
        END IF;
        RETURN NEW;
      END; $$
    ''')


def upgrade():
    guard(True)
    op.create_table('auth_rate_windows',sa.Column('bucket',sa.String(64),primary_key=True),
      sa.Column('window_start',sa.BigInteger(),primary_key=True),sa.Column('hits',sa.Integer(),nullable=False),
      sa.CheckConstraint('hits > 0',name='ck_auth_rate_hits'))
    op.create_index('ix_auth_rate_window_start','auth_rate_windows',['window_start'])


def downgrade():
    # Retain history of consumed or issued sessions rather than silently rolling back security semantics.
    if op.get_bind().scalar(sa.text('SELECT EXISTS (SELECT 1 FROM refresh_tokens) OR EXISTS (SELECT 1 FROM auth_rate_windows)')):
        raise RuntimeError('Authentication downgrade blocked: session or limiter state exists')
    op.drop_index('ix_auth_rate_window_start',table_name='auth_rate_windows')
    op.drop_table('auth_rate_windows')
    guard(False)
