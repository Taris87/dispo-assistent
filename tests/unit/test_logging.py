"""JSON logging with structlog and the secret filter (ARCHITECTURE 17, SECURITY 4.1 and 4.7)."""

import io
import json
import logging
from typing import Any

from pydantic import SecretStr

from dispo_assistent.core.logging import configure_logging, get_logger, redact_text

# Invented values in the shape of real secrets, so the filter has something to catch.
TELEGRAM_TOKEN = "123456789:AAHfiqK9x7m2Qw1eRtYuIoPaSdFgHjKlZxC"  # gitleaks:allow
ORS_KEY = "5b3ce3597851110001cf6248a1b2c3d4e5f60718293a4b5c6d7e8f90"  # gitleaks:allow
DB_URL = "postgresql+psycopg://dispo_assistent_app:p4ss-w0rd@db:5432/dispo_assistent"


def records(buffer: io.StringIO) -> list[dict[str, Any]]:
    lines = [line for line in buffer.getvalue().splitlines() if line.strip()]
    return [json.loads(line) for line in lines]


def test_logs_are_json_lines_with_level_timestamp_logger_and_event() -> None:
    buffer = io.StringIO()
    configure_logging("INFO", stream=buffer)
    get_logger("dispo_assistent.test").info("hello", tour_id="t-1", count=3)
    (record,) = records(buffer)
    assert record["event"] == "hello"
    assert record["level"] == "info"
    assert record["logger"] == "dispo_assistent.test"
    assert record["tour_id"] == "t-1"
    assert record["count"] == 3
    assert record["timestamp"].endswith("Z")


def test_level_filter_applies() -> None:
    buffer = io.StringIO()
    configure_logging("WARNING", stream=buffer)
    log = get_logger("dispo_assistent.test")
    log.info("quiet")
    log.warning("loud")
    assert [r["event"] for r in records(buffer)] == ["loud"]


def test_values_of_secret_keys_are_redacted() -> None:
    buffer = io.StringIO()
    configure_logging("INFO", stream=buffer)
    get_logger("dispo_assistent.test").info(
        "config",
        token=TELEGRAM_TOKEN,
        password="hunter2",
        api_key="k-1",
        Authorization="Bearer abc.def",
        bot_secret="s",
        plain="visible",
    )
    (record,) = records(buffer)
    for key in ("token", "password", "api_key", "Authorization", "bot_secret"):
        assert record[key] == "[REDACTED]", key
    assert record["plain"] == "visible"
    assert "hunter2" not in buffer.getvalue()


def test_secret_patterns_are_redacted_inside_messages_and_values() -> None:
    buffer = io.StringIO()
    configure_logging("INFO", stream=buffer)
    get_logger("dispo_assistent.test").info(
        f"calling {TELEGRAM_TOKEN} with {DB_URL}",
        url=f"https://api.openrouteservice.org/v2/directions?api_key={ORS_KEY}",
        header="Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig",
        nested={"inner": DB_URL, "list": [TELEGRAM_TOKEN]},
    )
    text = buffer.getvalue()
    assert TELEGRAM_TOKEN not in text
    assert "p4ss-w0rd" not in text
    assert ORS_KEY not in text
    assert "eyJhbGciOiJIUzI1NiJ9" not in text
    assert "[REDACTED]" in text
    (record,) = records(buffer)
    assert "db:5432/dispo_assistent" in record["event"], "host and database stay visible"
    assert record["nested"]["list"] == ["[REDACTED]"]


def test_secretstr_values_are_redacted_not_serialised() -> None:
    buffer = io.StringIO()
    configure_logging("INFO", stream=buffer)
    get_logger("dispo_assistent.test").info("x", value=SecretStr("p4ss-w0rd"))
    (record,) = records(buffer)
    assert record["value"] == "[REDACTED]"
    assert "p4ss-w0rd" not in buffer.getvalue()


def test_uvicorn_access_lines_with_client_addresses_are_never_written() -> None:
    """J63, RULES.md rule 14; uvicorn logs requests whenever this logger reaches a handler."""
    buffer = io.StringIO()
    configure_logging("INFO", stream=buffer)
    access = logging.getLogger("uvicorn.access")
    access.propagate = True  # as a uvicorn Config with access_log=True would leave it

    configure_logging("INFO", stream=buffer)  # e.g. again in the lifespan
    access.info('%s - "%s %s HTTP/%s" %d', "192.0.2.7:51946", "GET", "/", "1.1", 200)

    assert access.hasHandlers() is False
    assert buffer.getvalue() == ""


def test_stdlib_loggers_are_routed_through_the_same_pipeline() -> None:
    buffer = io.StringIO()
    configure_logging("INFO", stream=buffer)
    logging.getLogger("uvicorn.error").warning("token %s seen", TELEGRAM_TOKEN)
    (record,) = records(buffer)
    assert record["logger"] == "uvicorn.error"
    assert record["level"] == "warning"
    assert TELEGRAM_TOKEN not in buffer.getvalue()
    assert "[REDACTED]" in record["event"]


def test_exceptions_are_rendered() -> None:
    buffer = io.StringIO()
    configure_logging("INFO", stream=buffer)
    try:
        _ = 1 / 0
    except ZeroDivisionError:
        get_logger("dispo_assistent.test").exception("boom")
    (record,) = records(buffer)
    assert record["level"] == "error"
    assert "ZeroDivisionError" in record["exception"]


def test_base64_ors_keys_are_redacted_anywhere() -> None:
    """Newer ORS keys are base64 JSON ("eyJ..."); the ORS client sends them only in a header."""
    key = "eyJ" + "b3Jn" * 12 + "="  # shape only, built at run time so no scanner mistakes it
    text = f"ORS answered 403 for {key} today"
    assert redact_text(text) == "ORS answered 403 for [REDACTED] today"
    assert redact_text("eyJ is just a prefix") == "eyJ is just a prefix"


def test_redact_text_leaves_ordinary_text_alone() -> None:
    text = "Tour TEST-01 von 20095 nach 80331, Kennzeichen XX-TS 001, 12345678 kg"
    assert redact_text(text) == text


def test_reconfiguring_replaces_the_previous_handler() -> None:
    first = io.StringIO()
    second = io.StringIO()
    configure_logging("INFO", stream=first)
    configure_logging("INFO", stream=second)
    get_logger("dispo_assistent.test").info("once")
    assert first.getvalue() == ""
    assert len(records(second)) == 1
