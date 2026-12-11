from pydantic import ConfigDict, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    APP_NAME: str = "Election Operations Platform"
    ENVIRONMENT: str = Field(default="development")
    DEBUG: bool = False

    DATABASE_URL: str = Field(
        default="postgresql+asyncpg://election_user:change_me@localhost:5432/election_db",
        description="PostgreSQL async connection string. Prefer setting DATABASE_URL in the environment.",
    )

    BALLOT_DATABASE_URL: str | None = Field(
        default=None,
        description="Separate database connection string for atomic ballot acceptance.",
    )

    JWT_SECRET_KEY: str = Field(
        default="replace-me-in-production",
        description="JWT signing secret. Set this explicitly in the runtime environment.",
    )

    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    REDIS_HOST: str = Field(default="localhost")
    REDIS_PORT: int = Field(default=6379)
    REDIS_DISPATCHER_PASSWORD: SecretStr | None = None
    REDIS_WORKER_PASSWORD: SecretStr | None = None

    model_config = ConfigDict(env_file=".env", extra="ignore")

    def model_post_init(self, __context):
        self.DEBUG = self.ENVIRONMENT.lower() == "development"

    @model_validator(mode="after")
    def reject_placeholder_production_secret(self):
        if self.ENVIRONMENT.lower() != "production":
            return self
        if self.JWT_SECRET_KEY.strip() == "replace-me-in-production":
            raise ValueError("JWT_SECRET_KEY must be configured with a non-placeholder value in production")
        if "election_user:change_me@" in self.DATABASE_URL:
            raise ValueError("DATABASE_URL must be configured with non-placeholder credentials in production")
        return self


settings = Settings()
