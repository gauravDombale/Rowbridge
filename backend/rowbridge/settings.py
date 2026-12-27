"""Settings, read from environment variables and the `.env` file in the repository root."""

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from rowbridge.readers import Limits

ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = ROOT / ".env"
SAMPLES = ROOT / "samples"
RECORDINGS = ROOT / "evals" / "recordings"
LATEST_RESULTS = ROOT / "evals" / "results" / "latest.json"
UNSET_SECRETS = {"", "change-me"}
SECRET_FIELDS = ("session_secret", "admin_token", "ip_hash_salt", "runner_token")


class Settings(BaseSettings):
    # A failed check must not print the other values, which include secrets
    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore", hide_input_in_errors=True)

    app_env: Literal["development", "production"] = "development"
    public_url: str = "http://localhost:3000"
    database_url: str

    session_secret: SecretStr
    admin_token: SecretStr
    ip_hash_salt: SecretStr
    runner_token: SecretStr

    llm_mode: Literal["fake", "replay", "record", "live"] = "fake"
    anthropic_api_key: SecretStr = SecretStr("")
    gemini_api_key: SecretStr = SecretStr("")
    groq_api_key: SecretStr = SecretStr("")
    mapper_model: str = "openai/gpt-oss-120b"
    mapper_effort: str = "medium"
    daily_llm_budget_usd: Decimal = Field(default=Decimal("3.00"), ge=0)
    import_llm_budget_usd: Decimal = Field(default=Decimal("0.50"), ge=0)

    runner_url: str = "http://localhost:8100"
    sandbox_runtime: Literal["runc", "runsc"] = "runc"
    allow_python_ops: bool = True

    hubspot_enabled: bool = False
    hubspot_service_key: SecretStr = SecretStr("")
    hubspot_api_version: str = "2026-09"

    max_upload_mb: int = Field(default=2, gt=0)
    max_rows: int = Field(default=5000, gt=0)
    max_columns: int = Field(default=60, gt=0)
    imports_per_hour: int = Field(default=5, gt=0)
    imports_per_day_per_ip: int = Field(default=20, gt=0)
    retention_hours: int = Field(default=24, gt=0)
    otel_exporter_otlp_endpoint: str = ""

    @field_validator("database_url")
    @classmethod
    def _plain_postgres_url(cls, value: str) -> str:
        if not value.startswith("postgresql://"):
            raise ValueError("DATABASE_URL must start with postgresql://")
        return value

    @model_validator(mode="after")
    def _real_secrets_in_production(self) -> Self:
        if self.app_env == "production":
            unset = [
                name.upper()
                for name in SECRET_FIELDS
                if getattr(self, name).get_secret_value().strip() in UNSET_SECRETS
            ]
            if unset:
                raise ValueError(f"set a real value in production for: {', '.join(unset)}")
        return self

    @property
    def file_limits(self) -> Limits:
        return Limits(self.max_upload_mb * 1024 * 1024, self.max_rows, self.max_columns)

    @property
    def sqlalchemy_url(self) -> str:
        """The same address in the form SQLAlchemy needs to pick psycopg 3."""
        return self.database_url.replace("postgresql://", "postgresql+psycopg://", 1)


@lru_cache
def get_settings() -> Settings:
    return Settings()
