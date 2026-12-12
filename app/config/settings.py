"""Explicit API and worker runtime settings; workers never load the API dotenv file."""
import os

from pydantic import ConfigDict, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings
from sqlalchemy.engine import make_url


class RuntimeSettings(BaseSettings):
    APP_NAME: str = "Election Operations Platform"
    ENVIRONMENT: str = Field(default="development")
    DEBUG: bool = False
    DATABASE_URL: str = Field(default="postgresql+asyncpg://election_user:change_me@localhost:5432/election_db")
    REDIS_HOST: str = "localhost"
    REDIS_PORT: int = 6379
    REDIS_WORKER_PASSWORD: SecretStr | None = None
    model_config = ConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    def model_post_init(self, __context):
        self.DEBUG = self.ENVIRONMENT.lower() == "development"


class Settings(RuntimeSettings):
    BALLOT_DATABASE_URL: str | None = None
    JWT_SECRET_KEY: str = "replace-me-in-production"
    ALLOWED_HOSTS: list[str] = Field(default_factory=lambda: ["localhost", "127.0.0.1", "test", "testserver", "load.test", "synthetic.invalid"])
    EOP_API_ROOT_PATH: str = ""
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    REDIS_RATE_LIMIT_HOST: str = "redis"
    REDIS_RATE_LIMIT_PORT: int = 6379
    REDIS_RATE_LIMIT_PASSWORD: SecretStr | None = None
    CLOSE_BOOTHS_ON_CLOSE: bool = True
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    REDIS_DISPATCHER_PASSWORD: SecretStr | None = None

    @model_validator(mode="after")
    def reject_placeholder_production_secret(self):
        if self.ENVIRONMENT.lower() not in {"production", "staging"}:
            return self
        key = self.JWT_SECRET_KEY.strip()
        if len(key) < 32 or key.lower() in {"replace-me-in-production", "your-jwt-secret-change-this"} or key.lower().startswith("dev_jwt_secret"):
            raise ValueError("JWT_SECRET_KEY must be configured with at least 32 non-placeholder characters")
        for raw in (self.DATABASE_URL, self.BALLOT_DATABASE_URL):
            if raw is None:
                continue
            try:
                url = make_url(raw)
            except Exception:
                raise ValueError("DATABASE_URL must be configured as a valid PostgreSQL URL") from None
            if url.drivername != "postgresql+asyncpg" or not url.username or not url.password or url.password.lower() in {"change_me", "changeme", "password", "replace-me-in-production"}:
                raise ValueError("DATABASE_URL must be configured with non-placeholder credentials in production")
        if not self.ALLOWED_HOSTS or any("*" in host for host in self.ALLOWED_HOSTS):
            raise ValueError("Explicit trusted hosts required in secure environments")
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


class DispatcherRuntimeSettings(RuntimeSettings):
    REDIS_DISPATCHER_PASSWORD: SecretStr | None = None
    model_config = ConfigDict(env_file=None, extra="ignore", hide_input_in_errors=True)

    @model_validator(mode="after")
    def validate_dispatcher(self):
        if self.ENVIRONMENT.lower() in {"production", "staging"}:
            try:
                url = make_url(self.DATABASE_URL)
            except Exception:
                raise ValueError("Dispatcher DATABASE_URL must be valid") from None
            if url.drivername != "postgresql+asyncpg" or not url.username or not url.password or url.password == "change_me":
                raise ValueError("Dispatcher DATABASE_URL must use configured credentials")
            if not self.REDIS_DISPATCHER_PASSWORD or not self.REDIS_DISPATCHER_PASSWORD.get_secret_value():
                raise ValueError("Dispatcher Redis authentication is required")
        return self


def load_runtime_settings() -> Settings | WorkerRuntimeSettings | DispatcherRuntimeSettings:

    role = os.getenv("EOP_RUNTIME_ROLE", "api")
    if role == "api":
        return Settings()
    if role == "dispatcher":
        forbidden = ("JWT_SECRET_KEY", "SECRET_KEY", "BALLOT_DATABASE_URL", "REDIS_WORKER_PASSWORD",
                     "DASHBOARD_ADMIN_TOKEN_SHA256", "REDIS_RATE_LIMIT_PASSWORD")
        if any(os.getenv(name) for name in forbidden):
            raise RuntimeError("Forbidden dispatcher environment variables")
        return DispatcherRuntimeSettings(_env_file=None)
    if role != "worker":
        raise RuntimeError("Unknown EOP_RUNTIME_ROLE")
    forbidden = ("JWT_SECRET_KEY", "SECRET_KEY", "BALLOT_DATABASE_URL", "REDIS_DISPATCHER_PASSWORD",
                 "DASHBOARD_ADMIN_TOKEN_SHA256", "REDIS_RATE_LIMIT_PASSWORD")
    present = [name for name in forbidden if os.getenv(name)]
    if present:
        raise RuntimeError("Forbidden worker environment variables: " + ", ".join(present))
    return WorkerRuntimeSettings(_env_file=None)


settings = load_runtime_settings()


def require_api_settings() -> Settings:
    if not isinstance(settings, Settings):
        role = "dispatcher" if isinstance(settings, DispatcherRuntimeSettings) else "worker"
        raise RuntimeError(f"API authentication is unavailable in {role} runtime")
    return settings
