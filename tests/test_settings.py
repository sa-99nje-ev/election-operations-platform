import pytest
from pydantic import ValidationError

from app.config.settings import Settings


def test_production_settings_reject_placeholder_jwt_secret():
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY must be configured"):
        Settings(
            ENVIRONMENT="production",
            JWT_SECRET_KEY="replace-me-in-production",
            DATABASE_URL=("postgresql+asyncpg://election_user:change_me@localhost:5432/election_db"),
        )


def test_production_settings_accept_configured_jwt_secret():
    settings = Settings(
        ENVIRONMENT="production",
        JWT_SECRET_KEY="a-configured-production-signing-secret",
        DATABASE_URL=("postgresql+asyncpg://election_api:configured-password@postgres:5432/election_db"),
    )

    assert settings.JWT_SECRET_KEY == "a-configured-production-signing-secret"


def test_production_settings_reject_placeholder_database_credentials():
    with pytest.raises(ValidationError, match="DATABASE_URL must be configured"):
        Settings(
            ENVIRONMENT="production",
            JWT_SECRET_KEY="a-configured-production-signing-secret",
            DATABASE_URL=("postgresql+asyncpg://election_user:change_me@localhost:5432/election_db"),
        )
