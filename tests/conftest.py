"""Shared fixtures: a clean environment, a settings factory with fake, valid values and
recorded ORS answers (replayed by default, recorded live with ORS_RECORD=1)."""

import asyncio
import hashlib
import json
import os
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic import SecretStr

if sys.platform == "win32":
    # psycopg's async mode needs a selector loop; Windows defaults to the proactor loop.
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

FAKE_DATABASE_URL = (
    "postgresql+psycopg://dispo_assistent_app:p4ss-w0rd@localhost:5432/dispo_assistent"
)


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """Remove every Settings variable from the environment so tests see only what they set."""
    from dispo_assistent.core.config import Settings

    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    return monkeypatch


@pytest.fixture
def settings_factory(clean_env: pytest.MonkeyPatch) -> Callable[..., Any]:
    """Build Settings from fake values without reading .env or the environment."""
    from dispo_assistent.core.config import Settings

    def make(**overrides: Any) -> Settings:
        values: dict[str, Any] = {
            "app_env": "test",
            "database_url": FAKE_DATABASE_URL,
            "bot_enabled": False,
            "worker_enabled": False,
        }
        values.update(overrides)
        return Settings(_env_file=None, **values)

    return make


@pytest.fixture
def freight_profile() -> Callable[..., Any]:
    """Build an exchange search profile for the reference week of the mock fixtures (D0 Monday)."""
    from datetime import UTC, date, datetime

    from dispo_assistent.exchange.schemas import (
        Address,
        Area,
        AreaSearch,
        DateInterval,
        FreightOfferSearch,
    )

    def area(postal_code: str, city: str) -> AreaSearch:
        return AreaSearch(
            area=Area(address=Address(country="DE", postal_code=postal_code, city=city), size_km=50)
        )

    def make(**overrides: Any) -> FreightOfferSearch:
        values: dict[str, Any] = {
            "inclusive_right_upper_bound_date_time": datetime(2026, 12, 7, 9, 0, tzinfo=UTC),
            "start_location": area("50667", "Köln"),
            "destination_location": area("20095", "Hamburg"),
            "loading_date": DateInterval(start=date(2026, 12, 7), end=date(2026, 12, 14)),
        }
        values.update(overrides)
        return FreightOfferSearch(**values)

    return make


# --- ORS: recorded answers ---------------------------------------------------------------------

ORS_RECORDINGS = Path(__file__).resolve().parent / "fixtures" / "ors"
ORS_RECORD = os.environ.get("ORS_RECORD") == "1"


def ors_recording_key(request: httpx2.Request) -> str:
    """Method, path and canonical JSON body; headers (and with them the API key) do not count."""
    body = json.loads(request.content) if request.content else None
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(f"{request.method} {request.url.path} {canonical}".encode()).hexdigest()


class OrsReplayTransport(httpx2.AsyncBaseTransport):
    """Answers every request from `tests/fixtures/ors/<key>.json`; no network."""

    def __init__(self, directory: Path = ORS_RECORDINGS) -> None:
        self.directory = directory
        self.calls = 0

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        self.calls += 1
        path = self.directory / f"{ors_recording_key(request)[:16]}.json"
        if not path.is_file():
            raise AssertionError(
                f"no recorded ORS answer for {request.url.path} ({path.name}); "
                "record it with ORS_RECORD=1 and a real ORS_API_KEY"
            )
        recorded = json.loads(path.read_text(encoding="utf-8"))
        return httpx2.Response(recorded["status"], json=recorded["response"])


class OrsRecordingTransport(httpx2.AsyncBaseTransport):
    """Sends to the real ORS and keeps request body, status and answer (never the headers)."""

    def __init__(self, directory: Path = ORS_RECORDINGS) -> None:
        self.directory = directory
        self.inner = httpx2.AsyncHTTPTransport()
        self.calls = 0

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        self.calls += 1
        response = await self.inner.handle_async_request(request)
        content = await response.aread()
        recorded = {
            "request": {
                "method": request.method,
                "path": request.url.path,
                "body": json.loads(request.content),
            },
            "status": response.status_code,
            "response": json.loads(content),
        }
        self.directory.mkdir(parents=True, exist_ok=True)
        target = self.directory / f"{ors_recording_key(request)[:16]}.json"
        target.write_text(
            json.dumps(recorded, ensure_ascii=False, separators=(",", ":")) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        # The content is already decoded: hand it on like the replay does, without the original
        # Content-Encoding header, which would make the client decode it a second time.
        return httpx2.Response(recorded["status"], json=recorded["response"])

    async def aclose(self) -> None:
        await self.inner.aclose()


@pytest.fixture
async def ors_transport() -> AsyncIterator[OrsReplayTransport | OrsRecordingTransport]:
    """Replayed answers; with ORS_RECORD=1 the real ORS (needs ORS_API_KEY in the environment)."""
    transport: OrsReplayTransport | OrsRecordingTransport = (
        OrsRecordingTransport() if ORS_RECORD else OrsReplayTransport()
    )
    yield transport
    await transport.aclose()


@pytest.fixture
def ors_api_key() -> SecretStr:
    """The real key only while recording; otherwise a dummy that never leaves the test."""
    if ORS_RECORD:
        key = os.environ.get("ORS_API_KEY", "")
        if not key:
            pytest.fail("ORS_RECORD=1 needs ORS_API_KEY in the environment")
        return SecretStr(key)
    return SecretStr("test-ors-key")
