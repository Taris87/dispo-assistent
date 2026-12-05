"""Process lifespan: bot and worker loop start and stop with the app (ARCHITECTURE 3.1)."""

import asyncio
import io
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from dispo_assistent.core.clock import FixedClock
from dispo_assistent.core.logging import configure_logging, get_logger
from dispo_assistent.exchange.mock import MockFreightSearch
from dispo_assistent.main import create_app
from dispo_assistent.routing.mock import NoRoutingProvider
from dispo_assistent.telegram.fake import FakeTelegram
from dispo_assistent.telegram.handlers.bot import BotHandlers, TelegramParts
from dispo_assistent.worker.loop import WorkerHeartbeat, run_worker

ROOT = Path(__file__).resolve().parents[2]


def fake_telegram(token: SecretStr) -> TelegramParts:
    """Telegram parts without network; records that the client was started and shut down."""
    del token
    events: list[str] = []

    async def start() -> None:
        events.append("start")

    async def poll(stop: asyncio.Event, handlers: BotHandlers) -> None:
        del handlers
        await stop.wait()

    async def shutdown() -> None:
        events.append("shutdown")

    parts = TelegramParts(transport=FakeTelegram(), start=start, poll=poll, shutdown=shutdown)
    STARTED.append(events)
    return parts


STARTED: list[list[str]] = []


def test_lifespan_starts_and_stops_worker_and_bot(settings_factory: Callable[..., Any]) -> None:
    settings = settings_factory(
        worker_enabled=True,
        bot_enabled=True,
        telegram_bot_token="123:abc",
        telegram_chat_id=-100,
    )
    app = create_app(settings=settings, telegram_factory=fake_telegram)
    with TestClient(app) as client:
        tasks: list[asyncio.Task[None]] = app.state.background_tasks
        assert sorted(task.get_name() for task in tasks) == ["bot", "worker"]
        assert all(not task.done() for task in tasks)
        assert client.get("/health").status_code == 200
    assert all(task.done() for task in tasks)
    assert all(task.exception() is None for task in tasks), "roles end without error"
    assert STARTED[-1] == ["start", "shutdown"]


def test_without_the_bot_the_worker_runs_and_no_telegram_client_is_built(
    settings_factory: Callable[..., Any],
) -> None:
    """E4 (WP 2.4): BOT_ENABLED=false in dev and test; the worker then sends nothing."""

    def no_telegram(token: SecretStr) -> TelegramParts:
        raise AssertionError("no Telegram client without the bot")

    settings = settings_factory(worker_enabled=True, bot_enabled=False)
    app = create_app(settings=settings, telegram_factory=no_telegram)
    with TestClient(app):
        tasks: list[asyncio.Task[None]] = app.state.background_tasks
        assert [task.get_name() for task in tasks] == ["worker"]


def test_lifespan_respects_disabled_roles(settings_factory: Callable[..., Any]) -> None:
    app = create_app(settings=settings_factory(worker_enabled=False, bot_enabled=False))
    with TestClient(app):
        assert app.state.background_tasks == []
        assert app.state.engine is not None


def test_startup_log_names_roles_but_no_secrets(
    settings_factory: Callable[..., Any], capsys: pytest.CaptureFixture[str]
) -> None:
    settings = settings_factory(
        worker_enabled=True,
        bot_enabled=True,
        telegram_bot_token="123456789:AAHfiqK9x7m2Qw1eRtYuIoPaSdFgHjKlZxC",  # gitleaks:allow
        telegram_chat_id=-100,
    )
    with TestClient(create_app(settings=settings, telegram_factory=fake_telegram)):
        pass
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    startup = next(line for line in lines if line["event"] == "startup")
    assert startup["environment"] == "test"
    assert startup["bot_enabled"] is True
    assert startup["worker_enabled"] is True
    text = capsys.readouterr().out + json.dumps(lines)
    assert "AAHfiqK9x7m2Qw1eRtYuIoPaSdFgHjKlZxC" not in text
    assert "p4ss-w0rd" not in text


async def test_worker_survives_failing_passes_and_stops_on_request() -> None:
    """Without a database every pass fails: the loop logs it, keeps going and stops cleanly."""
    buffer = io.StringIO()
    configure_logging("INFO", stream=buffer)
    clock = FixedClock(datetime(2026, 12, 7, 9, 0, tzinfo=UTC))

    def broken_sessions() -> Any:
        raise ConnectionError("database unreachable")

    heartbeat = WorkerHeartbeat()
    stop = asyncio.Event()
    task = asyncio.create_task(
        run_worker(
            stop,
            sessions=broken_sessions,  # type: ignore[arg-type]
            clock=clock,
            freight_search=MockFreightSearch(
                clock, ROOT / "fixtures" / "exchange" / "freight-offers"
            ),
            routing=NoRoutingProvider(),
            tick_seconds=0.01,
            max_pages=1,
            log=get_logger("dispo_assistent.worker"),
            heartbeat=heartbeat,
        )
    )
    await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, timeout=1)
    failures = [line for line in buffer.getvalue().splitlines() if "worker pass failed" in line]
    assert len(failures) >= 2
    assert heartbeat.last_pass_at is None
    assert '"worker stopped"' in buffer.getvalue()
