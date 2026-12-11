"""Fail closed before pytest collects executable tests against a real database."""
import re
from sqlalchemy.engine import make_url

ROLES = ("API", "BALLOT", "WORKER", "DASHBOARD", "MIGRATOR", "DISPATCHER")
TOKEN_VAR = "EOP_TEST_ISOLATION_TOKEN"


def endpoint(value):
    url = make_url(value)
    if url.get_backend_name() != "postgresql" or url.host not in ("localhost", "127.0.0.1"):
        raise ValueError("test PostgreSQL must use an explicit loopback TCP endpoint")
    if not url.port or not url.database or not re.fullmatch(r"[a-z0-9_]+_test", url.database):
        raise ValueError("test PostgreSQL requires an explicit port and *_test database")
    if url.query:
        raise ValueError("test PostgreSQL URL overrides are not allowed")
    return (url.host, url.port, url.database)


def validate_environment(env):
    """No credentials in exceptions; all application/test URLs target the same disposable DB."""
    names = ["TEST_POSTGRES_URL", "DATABASE_URL", "BALLOT_DATABASE_URL", "MIGRATION_DATABASE_URL"]
    names.extend(f"TEST_POSTGRES_{role}_ROLE_URL" for role in ROLES)
    if env.get("ENVIRONMENT") != "testing":
        raise ValueError("ENVIRONMENT must be testing")
    token = env.get(TOKEN_VAR, "")
    if not re.fullmatch(r"[0-9a-f]{64}", token):
        raise ValueError("missing disposable database isolation token")
    expected = None
    for name in names:
        if not env.get(name):
            raise ValueError(f"missing {name}")
        try:
            actual = endpoint(env[name])
        except Exception:
            raise ValueError(f"unsafe or invalid {name}") from None
        if expected is None:
            expected = actual
        elif actual != expected:
            raise ValueError(f"{name} targets a different database")
    return expected


def connect_admin(env):
    import psycopg
    url = make_url(env["TEST_POSTGRES_URL"]).set(drivername="postgresql")
    return psycopg.connect(url.render_as_string(hide_password=False), connect_timeout=5)


def mark_database(env):
    """Called only after starting a fresh disposable cluster, or in the CI service container."""
    target = validate_environment(env)
    with connect_admin(env) as conn:
        if conn.execute("SELECT current_database()").fetchone()[0] != target[2]:
            raise RuntimeError("Disposable database identity mismatch")
        conn.execute("CREATE SCHEMA eop_test_guard")
        conn.execute("CREATE TABLE eop_test_guard.marker (token text PRIMARY KEY)")
        conn.execute("INSERT INTO eop_test_guard.marker VALUES (%s)", (env[TOKEN_VAR],))
        conn.execute("REVOKE ALL ON SCHEMA eop_test_guard FROM PUBLIC")


def require_isolated_database(env):
    target = validate_environment(env)
    try:
        with connect_admin(env) as conn:
            database = conn.execute("SELECT current_database()").fetchone()[0]
            row = conn.execute("SELECT token FROM eop_test_guard.marker").fetchone()
    except Exception:
        raise ValueError("isolated database marker could not be verified") from None
    if database != target[2] or row is None or row[0] != env[TOKEN_VAR]:
        raise ValueError("isolated database marker does not match this test run")
