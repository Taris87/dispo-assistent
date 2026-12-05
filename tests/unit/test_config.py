"""Technical configuration (ARCHITECTURE 15): only environment values, validated, secrets hidden."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from dotenv import dotenv_values
from pydantic import SecretStr, ValidationError

from dispo_assistent.core.config import Settings

ROOT = Path(__file__).resolve().parents[2]
DB_URL = "postgresql+psycopg://dispo_assistent_app:p4ss-w0rd@localhost:5432/dispo_assistent"


def test_defaults(settings_factory: Callable[..., Settings]) -> None:
    settings = settings_factory(app_env="dev")
    assert settings.app_env == "dev"
    assert settings.log_level == "INFO"
    assert settings.exchange_provider == "mock"
    assert settings.worker_tick_seconds == 30
    assert settings.api_host == "127.0.0.1"
    assert settings.api_port == 8000
    assert settings.api_enabled is True
    assert settings.telegram_bot_token is None
    assert settings.telegram_chat_id is None
    assert settings.seed_admin_telegram_id is None
    assert settings.ors_api_key is None


def test_database_url_is_required(clean_env: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValidationError, match="database_url"):
        Settings(_env_file=None, bot_enabled=False)


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://u:p@localhost/db",
        "postgresql+asyncpg://u:p@localhost/db",
        "sqlite:///local.db",
        "not a url",
    ],
)
def test_database_url_must_use_the_psycopg_driver(
    settings_factory: Callable[..., Settings], url: str
) -> None:
    with pytest.raises(ValidationError, match=r"postgresql\+psycopg://"):
        settings_factory(database_url=url)


def test_migrate_database_url_is_optional_but_validated(
    settings_factory: Callable[..., Settings],
) -> None:
    assert settings_factory().migrate_database_url is None
    migrate = (
        "postgresql+psycopg://dispo_assistent_migrate:p4ss-w0rd@localhost:5432/dispo_assistent"
    )
    settings = settings_factory(migrate_database_url=migrate)
    assert settings.migrate_database_url is not None
    assert settings.migrate_database_url.get_secret_value() == migrate
    with pytest.raises(ValidationError, match=r"postgresql\+psycopg://"):
        settings_factory(migrate_database_url="postgresql://u:p@localhost/db")


def test_enabled_bot_requires_token_and_chat_id(settings_factory: Callable[..., Settings]) -> None:
    with pytest.raises(ValidationError, match="TELEGRAM_BOT_TOKEN"):
        settings_factory(bot_enabled=True)
    with pytest.raises(ValidationError, match="TELEGRAM_CHAT_ID"):
        settings_factory(bot_enabled=True, telegram_bot_token="123:abc")
    with pytest.raises(ValidationError, match="TELEGRAM_BOT_TOKEN"):
        settings_factory(bot_enabled=True, telegram_chat_id=-100)
    settings = settings_factory(
        bot_enabled=True, telegram_bot_token="123:abc", telegram_chat_id=-100
    )
    assert settings.bot_enabled is True


def test_disabled_bot_needs_no_telegram_values(settings_factory: Callable[..., Settings]) -> None:
    settings = settings_factory(bot_enabled=False)
    assert settings.telegram_bot_token is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("worker_tick_seconds", 0),
        ("worker_tick_seconds", -5),
        ("api_port", 0),
        ("api_port", 70000),
        ("app_env", "staging"),
        ("log_level", "TRACE"),
        ("exchange_provider", "scraper"),
    ],
)
def test_invalid_values_are_rejected(
    settings_factory: Callable[..., Settings], field: str, value: Any
) -> None:
    with pytest.raises(ValidationError, match=field):
        settings_factory(**{field: value})


def test_secrets_do_not_leak_in_repr_str_or_dump(
    settings_factory: Callable[..., Settings],
) -> None:
    settings = settings_factory(
        bot_enabled=True,
        telegram_bot_token="123456789:AAE-fake-token-value",
        telegram_chat_id=-100,
        ors_api_key="ors-key-xyz",
    )
    text = repr(settings) + str(settings) + repr(settings.model_dump())
    assert "p4ss-w0rd" not in text
    assert "AAE-fake-token-value" not in text
    assert "ors-key-xyz" not in text
    assert isinstance(settings.database_url, SecretStr)
    assert settings.database_url.get_secret_value() == DB_URL
    assert settings.telegram_bot_token is not None
    assert settings.telegram_bot_token.get_secret_value() == "123456789:AAE-fake-token-value"


def test_values_come_from_the_environment_case_insensitively(
    clean_env: pytest.MonkeyPatch,
) -> None:
    clean_env.setenv("database_url", DB_URL)
    clean_env.setenv("APP_ENV", "test")
    clean_env.setenv("Worker_Tick_Seconds", "5")
    clean_env.setenv("BOT_ENABLED", "false")
    clean_env.setenv("WORKER_ENABLED", "0")
    clean_env.setenv("TELEGRAM_CHAT_ID", "-1001234567890")
    settings = Settings(_env_file=None)
    assert settings.app_env == "test"
    assert settings.worker_tick_seconds == 5
    assert settings.bot_enabled is False
    assert settings.worker_enabled is False
    assert settings.telegram_chat_id == -1001234567890


def test_empty_environment_variables_count_as_unset(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATABASE_URL", DB_URL)
    clean_env.setenv("BOT_ENABLED", "false")
    clean_env.setenv("TELEGRAM_CHAT_ID", "")
    clean_env.setenv("ORS_API_KEY", "")
    clean_env.setenv("WORKER_TICK_SECONDS", "")
    settings = Settings(_env_file=None)
    assert settings.telegram_chat_id is None
    assert settings.ors_api_key is None
    assert settings.worker_tick_seconds == 30


def test_unknown_environment_variables_are_ignored(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATABASE_URL", DB_URL)
    clean_env.setenv("BOT_ENABLED", "false")
    clean_env.setenv("POSTGRES_PASSWORD", "only-for-compose")
    settings = Settings(_env_file=None)
    assert not hasattr(settings, "postgres_password")


def test_settings_are_immutable(settings_factory: Callable[..., Settings]) -> None:
    settings = settings_factory()
    with pytest.raises(ValidationError):
        settings.app_env = "prod"  # type: ignore[misc]


def test_env_example_lists_every_setting_and_only_compose_extras(
    clean_env: pytest.MonkeyPatch,
) -> None:
    example = dotenv_values(ROOT / ".env.example")
    fields = {name.upper() for name in Settings.model_fields}
    compose_only = {
        "POSTGRES_USER",
        "POSTGRES_PASSWORD",
        "POSTGRES_DB",
        "DISPO_ASSISTENT_APP_PASSWORD",
        "DISPO_ASSISTENT_RO_PASSWORD",
        "API_HOST_PORT",  # server overlay ops/compose.server.yaml (OPEN_QUESTIONS I64)
        "WEB_HOST_PORT",  # server overlay ops/compose.server.yaml (OPEN_QUESTIONS I66)
    }
    assert fields <= set(example), f"missing in .env.example: {sorted(fields - set(example))}"
    assert set(example) - fields == compose_only


def test_env_example_placeholders_are_valid(clean_env: pytest.MonkeyPatch) -> None:
    settings = Settings(_env_file=ROOT / ".env.example")
    assert settings.app_env == "dev"
    assert settings.exchange_provider == "mock"
    assert settings.telegram_chat_id == -1000000000000
    assert settings.telegram_bot_token is not None
