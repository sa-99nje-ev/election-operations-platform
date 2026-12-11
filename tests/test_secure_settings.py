import pytest
from pydantic import ValidationError
from app.config.settings import Settings


@pytest.mark.parametrize('environment,secret', [('production', ''), ('staging', 'replace-me-in-production')])
def test_secure_api_rejects_invalid_signing_key(environment, secret):
    with pytest.raises(ValidationError, match='JWT_SECRET_KEY must be configured'):
        Settings(_env_file=None, ENVIRONMENT=environment, JWT_SECRET_KEY=secret,
                 DATABASE_URL='postgresql+asyncpg://api:configured-test-password@postgres/election_db')


def test_secure_api_rejects_generic_db_placeholder():
    with pytest.raises(ValidationError, match='DATABASE_URL must be configured'):
        Settings(_env_file=None, ENVIRONMENT='production', JWT_SECRET_KEY='synthetic-test-signing-key-' * 2,
                 DATABASE_URL='postgresql+asyncpg://other_user:change_me@postgres/election_db')
