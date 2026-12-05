"""Structured JSON logging with a filter for secret patterns (ARCHITECTURE 17, SECURITY 4.1, 4.7).

Every log line is one JSON object with `timestamp`, `level`, `logger` and `event`.
Standard-library loggers (uvicorn, sqlalchemy, alembic) run through the same pipeline,
so the secret filter applies to them as well; uvicorn's access log stays off, because its lines
carry the client's IP address (J63). The filter redacts values of keys that
look like secrets and known secret shapes inside any string: Telegram bot tokens,
passwords in URLs, bearer tokens, `api_key=` parameters, long hex keys and base64 JSON
keys such as newer ORS keys.
"""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Callable, Mapping
from typing import Any, TextIO

import structlog
from pydantic import SecretStr
from structlog.typing import EventDict, Processor, WrappedLogger

REDACTED = "[REDACTED]"

_SECRET_KEY = re.compile(
    r"(token|secret|passw(or)?d|api[_-]?key|authorization|credential)", re.IGNORECASE
)

_TELEGRAM_TOKEN = re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b")
_URL_CREDENTIALS = re.compile(r"(?<=://)([^/\s:@]+):([^@\s]+)(?=@)")
_BEARER = re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{8,}")
_API_KEY_PARAM = re.compile(r"(?i)(api[_-]?key=)[^&\s]+")
_LONG_HEX = re.compile(r"\b[0-9a-f]{48,}\b")
# Base64-encoded JSON such as newer ORS keys and JWT parts: '{"' encodes to "eyJ".
_BASE64_JSON = re.compile(r"\beyJ[A-Za-z0-9+/_-]{20,}={0,2}")

_TEXT_RULES: tuple[tuple[re.Pattern[str], Callable[[re.Match[str]], str]], ...] = (
    (_TELEGRAM_TOKEN, lambda _m: REDACTED),
    (_URL_CREDENTIALS, lambda m: f"{m.group(1)}:{REDACTED}"),
    (_BEARER, lambda m: f"{m.group(1)} {REDACTED}"),
    (_API_KEY_PARAM, lambda m: f"{m.group(1)}{REDACTED}"),
    (_LONG_HEX, lambda _m: REDACTED),
    (_BASE64_JSON, lambda _m: REDACTED),
)

_FOREIGN_LOGGERS = ("uvicorn", "uvicorn.error", "sqlalchemy", "alembic")
# uvicorn writes one line per request with the client's IP address whenever this logger reaches
# a handler, also through the root logger, whatever `access_log` in its Config says. The app
# keeps no IP addresses in its logs (J63, RULES.md rule 14): no handler, no propagation.
_ACCESS_LOGGER = "uvicorn.access"


def redact_text(text: str) -> str:
    """Replace known secret shapes inside free text; ordinary text is returned unchanged."""
    for pattern, replacement in _TEXT_RULES:
        text = pattern.sub(replacement, text)
    return text


def _is_secret_key(key: str) -> bool:
    return _SECRET_KEY.search(key) is not None


def _redact_value(value: object) -> object:
    if isinstance(value, SecretStr):
        return REDACTED
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        return {
            str(key): REDACTED if _is_secret_key(str(key)) else _redact_value(item)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [_redact_value(item) for item in value]
    return value


def redact_secrets(_logger: WrappedLogger, _method: str, event_dict: EventDict) -> EventDict:
    """structlog processor: redact secret keys and secret shapes in every value."""
    for key in list(event_dict):
        if _is_secret_key(key):
            event_dict[key] = REDACTED
        else:
            event_dict[key] = _redact_value(event_dict[key])
    return event_dict


def configure_logging(level: str, stream: TextIO | None = None) -> None:
    """Route structlog and the standard library to one JSON handler on `stream` (default stdout).

    Calling it again replaces the previous handler, so tests can capture output.
    """
    shared: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        redact_secrets,
    ]
    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            *shared,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.JSONRenderer(default=str, ensure_ascii=False),
        ],
    )
    handler = logging.StreamHandler(stream if stream is not None else sys.stdout)
    handler.setFormatter(formatter)

    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(level)

    for name in _FOREIGN_LOGGERS:
        foreign = logging.getLogger(name)
        foreign.handlers.clear()
        foreign.propagate = True
    access = logging.getLogger(_ACCESS_LOGGER)
    access.handlers.clear()
    access.propagate = False


def get_logger(name: str, **initial_values: Any) -> structlog.stdlib.BoundLogger:
    """A named structlog logger; keyword values are bound to every line it emits."""
    return structlog.stdlib.get_logger(name, **initial_values)
