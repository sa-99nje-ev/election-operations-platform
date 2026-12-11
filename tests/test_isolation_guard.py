import pytest
from tests.isolation_guard import ROLES, TOKEN_VAR, validate_environment


def isolated_env():
    url = "postgresql+asyncpg://test_role@127.0.0.1:25432/eop_test"
    env = {"TEST_POSTGRES_URL": url, "DATABASE_URL": url, "BALLOT_DATABASE_URL": url,
           "MIGRATION_DATABASE_URL": url, "ENVIRONMENT": "testing", TOKEN_VAR: "a" * 64}
    env.update({f"TEST_POSTGRES_{role}_ROLE_URL": url for role in ROLES})
    return env


def test_valid_isolated_environment():
    assert validate_environment(isolated_env()) == ("127.0.0.1", 25432, "eop_test")


@pytest.mark.parametrize("key,value", [
    ("DATABASE_URL", "postgresql+asyncpg://role@127.0.0.1:15432/election_db"),
    ("BALLOT_DATABASE_URL", "postgresql+asyncpg://role@127.0.0.1:15432/eop_test"),
    ("TEST_POSTGRES_WORKER_ROLE_URL", "postgresql+asyncpg://role@remote:25432/eop_test"),
    ("MIGRATION_DATABASE_URL", "postgresql+asyncpg://role@127.0.0.1:15432/election_db"),
    (TOKEN_VAR, ""),
    ("ENVIRONMENT", "production"),
])
def test_reject_unsafe_environment(key, value):
    env = isolated_env()
    env[key] = value
    with pytest.raises(ValueError):
        validate_environment(env)


def test_marker_connection_failure_fails_closed(monkeypatch):
    from tests import isolation_guard

    def unavailable(env):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(isolation_guard, "connect_admin", unavailable)
    with pytest.raises(ValueError, match="marker could not be verified"):
        isolation_guard.require_isolated_database(isolated_env())


def test_wrong_marker_fails_closed(monkeypatch):
    from tests import isolation_guard

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql):
            self.value = "eop_test" if "current_database" in sql else "b" * 64
            return self

        def fetchone(self):
            return (self.value,)

    monkeypatch.setattr(isolation_guard, "connect_admin", lambda env: Connection())
    with pytest.raises(ValueError, match="marker does not match"):
        isolation_guard.require_isolated_database(isolated_env())
