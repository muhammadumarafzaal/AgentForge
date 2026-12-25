from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from cryptography.fernet import Fernet
from pydantic import AnyHttpUrl, BaseModel, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[5]


class McpStdioServer(BaseModel):
    """A local program that organizations may use as an MCP server. They only ever see its id."""

    description: str = ""
    command: str
    args: list[str] = []
    env: dict[str, SecretStr] = {}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=REPO_ROOT / ".env", extra="ignore")

    environment: Literal["development", "test", "production"] = "development"

    postgres_db: str = "agentforge"
    postgres_host: str = "127.0.0.1"
    postgres_port: int = 5432
    postgres_owner_user: str = "agentforge_owner"
    postgres_owner_password: SecretStr | None = None
    postgres_app_user: str = "agentforge_app"
    postgres_app_password: SecretStr
    database_pool_size: int = 10

    redis_url: str = "redis://127.0.0.1:6379/0"

    jwt_secret: SecretStr
    credential_encryption_key: SecretStr
    access_token_minutes: int = 15
    session_days: int = 30

    # Comma-separated host:port values that organizations may use as an Ollama server.
    ollama_allowed_hosts: str = ""

    # Comma-separated host:port values that MCP servers may use over HTTP or a private network.
    mcp_allowed_hosts: str = ""
    # JSON object from an id to the program that the worker starts for it.
    mcp_stdio_servers: dict[str, McpStdioServer] = {}

    # Comma-separated host:port values that webhooks may use over HTTP or a private network.
    webhook_allowed_hosts: str = ""

    # Finished traces of all organizations are sent to this OTLP address, without input and output.
    # Off when empty. Example: http://collector:4318/v1/traces
    otlp_traces_endpoint: AnyHttpUrl | Literal[""] = ""
    # Comma-separated name=value pairs that are sent along, such as an API key.
    otlp_headers: SecretStr | None = None
    # Turns on GET /metrics, which needs this token.
    metrics_token: SecretStr | None = None

    web_origin: str = "http://localhost:3000"

    # Email is off, and features that need it are hidden, until smtp_host is set.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_security: Literal["starttls", "tls", "none"] = "starttls"
    smtp_username: str = ""
    smtp_password: SecretStr | None = None
    email_from: str = ""

    # Uploaded documents. The API and the worker need access to the same storage.
    storage_backend: Literal["local", "s3"] = "local"
    storage_dir: Path = REPO_ROOT / "data" / "documents"
    s3_endpoint: str = ""
    s3_region: str = "us-east-1"
    s3_bucket: str = ""
    s3_access_key_id: str = ""
    s3_secret_access_key: SecretStr | None = None
    upload_max_mb: int = 20

    @field_validator("jwt_secret")
    @classmethod
    def _strong_secret(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < 32:
            raise ValueError("JWT_SECRET must be at least 32 characters")
        return value

    @field_validator("metrics_token")
    @classmethod
    def _strong_token(cls, value: SecretStr | None) -> SecretStr | None:
        # An empty variable means that it is not set.
        if value is None or not value.get_secret_value():
            return None
        if len(value.get_secret_value()) < 24:
            raise ValueError("METRICS_TOKEN must be at least 24 characters")
        return value

    @field_validator("credential_encryption_key")
    @classmethod
    def _valid_fernet_key(cls, value: SecretStr) -> SecretStr:
        try:
            for key in value.get_secret_value().split(","):
                Fernet(key)
        except ValueError:
            # Raised without the original message so the key never reaches a log.
            raise ValueError(
                "CREDENTIAL_ENCRYPTION_KEY must be a Fernet key, or several separated by commas"
            ) from None
        return value

    @model_validator(mode="after")
    def _sender_for_email(self) -> "Settings":
        if self.smtp_host and not self.email_from:
            raise ValueError("EMAIL_FROM is required when SMTP_HOST is set")
        return self

    @property
    def email_enabled(self) -> bool:
        return bool(self.smtp_host)

    @property
    def cookie_secure(self) -> bool:
        return self.environment == "production"

    def _dsn(self, user: str, password: SecretStr) -> str:
        return (
            f"postgresql+asyncpg://{quote(user, safe='')}:"
            f"{quote(password.get_secret_value(), safe='')}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def app_dsn(self) -> str:
        return self._dsn(self.postgres_app_user, self.postgres_app_password)

    @property
    def owner_dsn(self) -> str:
        if self.postgres_owner_password is None:
            raise RuntimeError("POSTGRES_OWNER_PASSWORD is required to run migrations")
        return self._dsn(self.postgres_owner_user, self.postgres_owner_password)


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # values come from the environment
