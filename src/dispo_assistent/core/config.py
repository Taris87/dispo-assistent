"""Technical configuration from the environment (ARCHITECTURE 15, RULES.md rule 6).

Only technical values live here: connections, tokens, switches, ports. Business values
such as Takt, Korridorbreite or Puffer come from the versioned `settings` tables
(RULES.md rule 2) and never from the environment.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DATABASE_URL_PREFIX = "postgresql+psycopg://"


class Settings(BaseSettings):
    """Values from the environment or a local `.env`; secrets are `SecretStr` and never printed."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,  # compose passes optional variables as "", which means unset
        extra="ignore",
        frozen=True,
    )

    app_env: Literal["dev", "test", "prod"] = "dev"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    database_url: SecretStr
    # Role with DDL rights for `alembic upgrade`; falls back to DATABASE_URL when unset.
    migrate_database_url: SecretStr | None = None

    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: int | None = None
    seed_admin_telegram_id: int | None = None

    ors_api_key: SecretStr | None = None
    # Hosted ORS by default; an own instance later (J21). Only https (SECURITY S3).
    ors_base_url: str = "https://api.heigit.org/openrouteservice"

    exchange_provider: Literal["mock", "official"] = "mock"
    # Pages of at most 30 offers per gap and search run; protects the exchange's call limits (A8).
    exchange_max_pages: int = Field(default=5, ge=1, le=20)

    bot_enabled: bool = True
    worker_enabled: bool = True
    api_enabled: bool = True

    worker_tick_seconds: int = Field(default=30, ge=1)
    # /ready reports the worker as stale when its last loop is older than this (I11).
    worker_stale_seconds: int = Field(default=600, ge=1)

    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)

    # Web app (ARCHITECTURE 3.1, 24; OPEN_QUESTIONS I66): own port in the same process, so a
    # reverse proxy that forwards only this port never reaches the internal API (T8).
    web_enabled: bool = True
    web_host: str = "127.0.0.1"
    web_port: int = Field(default=8001, ge=1, le=65535)
    # Technical values of sign-in and sessions (SECURITY T19, ARCHITECTURE 24.3).
    web_session_idle_minutes: int = Field(default=60, ge=5, le=24 * 60)
    web_session_max_hours: int = Field(default=12, ge=1, le=24 * 30)
    web_login_max_failures: int = Field(default=5, ge=1, le=100)
    web_login_lock_minutes: int = Field(default=15, ge=1, le=24 * 60)

    @field_validator("database_url", "migrate_database_url")
    @classmethod
    def _database_url_uses_psycopg(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not value.get_secret_value().startswith(DATABASE_URL_PREFIX):
            raise ValueError(f"database URLs must start with {DATABASE_URL_PREFIX}")
        return value

    @field_validator("ors_base_url")
    @classmethod
    def _ors_uses_https(cls, value: str) -> str:
        if not value.startswith("https://"):
            raise ValueError("ORS_BASE_URL must start with https://")
        return value.rstrip("/")

    @model_validator(mode="after")
    def _enabled_bot_needs_token_and_chat(self) -> Settings:
        if self.bot_enabled:
            if self.telegram_bot_token is None:
                raise ValueError("BOT_ENABLED=true requires TELEGRAM_BOT_TOKEN")
            if self.telegram_chat_id is None:
                raise ValueError("BOT_ENABLED=true requires TELEGRAM_CHAT_ID")
        return self
