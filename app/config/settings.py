"""Explicit API and worker runtime settings; workers never load the API dotenv file."""
import os

from pydantic import ConfigDict, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings


class RuntimeSettings(BaseSettings):
    APP_NAME: str = "Election Operations Platform"
    ENVIRONMENT: str = Field(default="development")
    DEBUG: bool = False
    DATABASE_URL: str = Field(default="postgresql+asyncpg://election_user:change_me@localhost:5432/election_db")
    REDIS_HOST: str = "localhost"
    REDIS_PORT: int = 6379
    REDIS_WORKER_PASSWORD: SecretStr | None = None
    model_config = ConfigDict(env_file=".env", extra="ignore")

    def model_post_init(self, __context):
        self.DEBUG = self.ENVIRONMENT.lower() == "development"


class Settings(RuntimeSettings):
    BALLOT_DATABASE_URL: str | None = None
    JWT_SECRET_KEY: str = "replace-me-in-production"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    REDIS_DISPATCHER_PASSWORD: SecretStr | None = None

    @model_validator(mode="after")
    def reject_placeholder_production_secret(self):
        if self.ENVIRONMENT.lower() != "production":
            return self
        if self.JWT_SECRET_KEY.strip() in {"", "replace-me-in-production"}:
            raise ValueError("JWT_SECRET_KEY must be configured with a non-placeholder value in production")
        if "election_user:change_me@" in self.DATABASE_URL:
            raise ValueError("DATABASE_URL must be configured with non-placeholder credentials in production")
        return self


class WorkerRuntimeSettings(RuntimeSettings):
    model_config = ConfigDict(env_file=None, extra="ignore")

    @model_validator(mode="after")
    def validate_worker(self):
        if self.ENVIRONMENT.lower() in {"production", "staging"}:
            if "election_user:change_me@" in self.DATABASE_URL:
                raise ValueError("Worker DATABASE_URL must use configured credentials")
            if not self.REDIS_WORKER_PASSWORD or not self.REDIS_WORKER_PASSWORD.get_secret_value():
                raise ValueError("Worker Redis authentication is required")
        return self


def load_runtime_settings() -> Settings | WorkerRuntimeSettings:
    role = os.getenv("EOP_RUNTIME_ROLE", "api")
    if role == "api":
        return Settings()
    if role != "worker":
        raise RuntimeError("Unknown EOP_RUNTIME_ROLE")
    forbidden = ("JWT_SECRET_KEY", "SECRET_KEY", "BALLOT_DATABASE_URL", "REDIS_DISPATCHER_PASSWORD",
                 "DASHBOARD_ADMIN_TOKEN_SHA256")
    present = [name for name in forbidden if os.getenv(name)]
    if present:
        raise RuntimeError("Forbidden worker environment variables: " + ", ".join(present))
    return WorkerRuntimeSettings(_env_file=None)


settings = load_runtime_settings()


def require_api_settings() -> Settings:
    if not isinstance(settings, Settings):
        raise RuntimeError("API authentication is unavailable in worker runtime")
    return settings
