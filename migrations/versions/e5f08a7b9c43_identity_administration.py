"""M08: identity administration and refresh/login state storage."""
from alembic import op
import sqlalchemy as sa

revision = "e5f08a7b9c43"
down_revision = "d4e07f6a8b32"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if bind.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM users GROUP BY lower(username) HAVING count(*)>1)")):
        raise RuntimeError("Case-insensitive username collisions require operator review")
    op.create_index("uq_users_username_lower", "users", [sa.text("lower(username)")], unique=True)
    for name in ("failed_login_count", "token_version"):
        op.add_column("users", sa.Column(name, sa.Integer(), nullable=False, server_default="0"))
        op.create_check_constraint("ck_users_" + name + "_nonnegative", "users", name + " >= 0")
    for name in ("locked_until", "password_changed_at"):
        op.add_column("users", sa.Column(name, sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("must_change_password", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("refresh_tokens", sa.Column("family_id", sa.Uuid(), nullable=True))
    op.execute("UPDATE refresh_tokens SET family_id = gen_random_uuid() WHERE family_id IS NULL")
    op.alter_column("refresh_tokens", "family_id", nullable=False, server_default=sa.text("gen_random_uuid()"))
    op.create_index("idx_refresh_tokens_family_id", "refresh_tokens", ["family_id"])
    op.add_column("refresh_tokens", sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
    for name in ("last_used_at", "revoked_at"):
        op.add_column("refresh_tokens", sa.Column(name, sa.DateTime(timezone=True), nullable=True))
    op.add_column("refresh_tokens", sa.Column("revoked_reason", sa.Text(), nullable=True))
    op.add_column("refresh_tokens", sa.Column("replaced_by_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("fk_refresh_replaced_by", "refresh_tokens", "refresh_tokens", ["replaced_by_id"], ["id"], ondelete="RESTRICT")
    # INVOKER trigger; API grants alone cannot insert an administrator or a voter.
    # Superuser/migrator writes for maintenance and isolated fixture setup remain possible.
    op.execute("""
        CREATE FUNCTION guard_api_user_write() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE admin_exists boolean;
        BEGIN
          IF pg_has_role(current_user, 'election_api_role', 'MEMBER')
             AND NOT (SELECT rolsuper FROM pg_roles WHERE rolname=current_user) THEN
            IF TG_OP = 'INSERT' THEN
              IF NEW.role NOT IN ('Election_Officer','Polling_Officer','Candidate') THEN
                RAISE EXCEPTION 'User role is not provisionable by API' USING ERRCODE='42501';
              END IF;
              EXECUTE format('SELECT EXISTS (SELECT 1 FROM %I.users WHERE role = ''Admin'' AND is_active)', TG_TABLE_SCHEMA) INTO admin_exists;
              IF NOT admin_exists THEN
                RAISE EXCEPTION 'Administrator bootstrap required' USING ERRCODE='42501';
              END IF;
            ELSIF OLD.role = 'Admin' OR NEW.role IS DISTINCT FROM OLD.role THEN
              RAISE EXCEPTION 'Administrator or role modification not permitted by API' USING ERRCODE='42501';
            END IF;
          END IF;
          RETURN NEW;
        END; $$
    """)
    op.execute("CREATE TRIGGER guard_api_user_write BEFORE INSERT OR UPDATE ON users FOR EACH ROW EXECUTE FUNCTION guard_api_user_write()")


def downgrade():
    bind = op.get_bind()
    if bind.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM users WHERE token_version<>0 OR failed_login_count<>0 OR locked_until IS NOT NULL OR password_changed_at IS NOT NULL OR must_change_password) OR EXISTS (SELECT 1 FROM refresh_tokens WHERE revoked_at IS NOT NULL OR replaced_by_id IS NOT NULL OR last_used_at IS NOT NULL)")):
        raise RuntimeError("Identity downgrade blocked: security state requires operator review")
    op.execute("DROP TRIGGER guard_api_user_write ON users")
    op.execute("DROP FUNCTION guard_api_user_write()")
    op.drop_constraint("fk_refresh_replaced_by", "refresh_tokens", type_="foreignkey")
    for name in ("replaced_by_id", "revoked_reason", "revoked_at", "last_used_at", "created_at"):
        op.drop_column("refresh_tokens", name)
    op.drop_index("idx_refresh_tokens_family_id", table_name="refresh_tokens")
    op.drop_column("refresh_tokens", "family_id")
    for name in ("must_change_password", "password_changed_at", "locked_until"):
        op.drop_column("users", name)
    for name in ("token_version", "failed_login_count"):
        op.drop_constraint("ck_users_" + name + "_nonnegative", "users", type_="check")
        op.drop_column("users", name)
    op.drop_index("uq_users_username_lower", table_name="users")
