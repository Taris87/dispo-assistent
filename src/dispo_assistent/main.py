"""Composition root: the FastAPI app, its lifespan with bot and worker, and the process entry.

One process runs up to four roles (ARCHITECTURE 3.1), each switchable by environment:
the internal API (`API_ENABLED`), the Telegram bot (`BOT_ENABLED`), the worker
(`WORKER_ENABLED`) and the web app (`WEB_ENABLED`). With the bot on, the worker reports to the
forum over the same Telegram client; the client comes from a factory so tests can replace it.
The web app is a separate FastAPI app on its own port in the same event loop (I66): a reverse
proxy that forwards only that port never reaches the internal API (T8).
"""

from __future__ import annotations

import asyncio
import signal
from collections.abc import AsyncIterator, Coroutine, Iterator
from contextlib import asynccontextmanager, contextmanager
from typing import Any

import uvicorn
from fastapi import FastAPI

from dispo_assistent import (
    __version__,
    registry,  # noqa: F401 - loads every model, so all FK targets resolve
)
from dispo_assistent.api.health import router as health_router
from dispo_assistent.core.clock import SystemClock
from dispo_assistent.core.config import Settings
from dispo_assistent.core.errors import NotConfiguredError
from dispo_assistent.core.logging import configure_logging, get_logger
from dispo_assistent.core.runtime import run_async, use_selector_loop_policy
from dispo_assistent.db.engine import create_engine
from dispo_assistent.db.readiness import DatabaseReadinessProbe
from dispo_assistent.db.session import session_factory
from dispo_assistent.exchange.factory import build_freight_search
from dispo_assistent.exchange.protocols import FreightSearch
from dispo_assistent.routing.factory import build_routing_provider, close_routing_provider
from dispo_assistent.telegram.handlers.bot import (
    BotHandlers,
    TelegramFactory,
    TelegramParts,
    ptb_parts,
    run_bot,
)
from dispo_assistent.web.app import create_web_app
from dispo_assistent.worker.actions import Actions
from dispo_assistent.worker.loop import WorkerHeartbeat, run_worker
from dispo_assistent.worker.notify import Notifier


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    configure_logging(settings.log_level)
    log = get_logger("dispo_assistent.main")

    engine = create_engine(settings)
    app.state.engine = engine
    app.state.readiness_probe = DatabaseReadinessProbe(engine)

    stop = asyncio.Event()
    tasks: list[asyncio.Task[None]] = []
    clock = SystemClock()
    # Worker (search) and bot (/status, J47) share one routing provider.
    needs_routing = settings.worker_enabled or settings.bot_enabled
    routing = build_routing_provider(settings) if needs_routing else None
    app.state.clock = clock
    sessions = session_factory(engine)
    telegram: TelegramParts | None = None
    notifier: Notifier | None = None
    if settings.bot_enabled:
        token, chat_id = settings.telegram_bot_token, settings.telegram_chat_id
        assert token is not None and chat_id is not None  # noqa: S101 - Settings checks it
        factory: TelegramFactory = app.state.telegram_factory
        telegram = factory(token)
        await telegram.start()
        notifier = Notifier(transport=telegram.transport, chat_id=chat_id)
    app.state.worker_heartbeat = None
    if settings.worker_enabled and routing is not None:
        heartbeat = WorkerHeartbeat()
        app.state.worker_heartbeat = heartbeat
        tasks.append(
            asyncio.create_task(
                run_worker(
                    stop,
                    sessions=sessions,
                    clock=clock,
                    freight_search=build_freight_search(settings, clock),
                    routing=routing,
                    tick_seconds=settings.worker_tick_seconds,
                    max_pages=settings.exchange_max_pages,
                    log=get_logger("dispo_assistent.worker"),
                    heartbeat=heartbeat,
                    notifier=notifier,
                ),
                name="worker",
            )
        )
    if telegram is not None and notifier is not None:
        bot_log = get_logger("dispo_assistent.telegram")
        actions = Actions(sessions, clock, chat_id=notifier.chat_id, log=bot_log, routing=routing)
        handlers = BotHandlers(actions, telegram.transport, chat_id=notifier.chat_id, log=bot_log)
        tasks.append(
            asyncio.create_task(
                run_bot(stop, parts=telegram, handlers=handlers, log=bot_log), name="bot"
            )
        )
    app.state.background_tasks = tasks

    log.info(
        "startup",
        version=__version__,
        environment=settings.app_env,
        api_enabled=settings.api_enabled,
        bot_enabled=settings.bot_enabled,
        worker_enabled=settings.worker_enabled,
        web_enabled=settings.web_enabled,
        exchange_provider=settings.exchange_provider,
        routing_provider=routing.name if routing is not None else None,
    )
    try:
        yield
    finally:
        stop.set()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if routing is not None:
            await close_routing_provider(routing)
        if telegram is not None:
            await telegram.shutdown()
        await engine.dispose()
        log.info("shutdown")


def create_app(
    settings: Settings | None = None, *, telegram_factory: TelegramFactory = ptb_parts
) -> FastAPI:
    """Build the app. API docs stay off: the API is internal (SECURITY 4.2)."""
    app = FastAPI(
        title="dispo-assistent",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings if settings is not None else Settings()
    app.state.telegram_factory = telegram_factory
    app.include_router(health_router)
    return app


class RoleServer(uvicorn.Server):
    """A uvicorn server without signal handling of its own: `run_roles` stops all servers."""

    @contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


def build_servers(settings: Settings, app: FastAPI, web: FastAPI | None) -> list[RoleServer]:
    """The internal API (`API_ENABLED`) and the web app (`WEB_ENABLED`), each on its own port."""
    servers: list[RoleServer] = []
    if settings.api_enabled:
        servers.append(_server(app, settings.api_host, settings.api_port))
    if web is not None:
        servers.append(_server(web, settings.web_host, settings.web_port))
    return servers


def _server(app: FastAPI, host: str, port: int) -> RoleServer:
    # No access log: it would carry IP addresses and device data (J63, RULES.md rule 14).
    return RoleServer(uvicorn.Config(app, host=host, port=port, log_config=None, access_log=False))


async def _hold_lifespan(app: FastAPI, stop: asyncio.Event) -> None:
    """Bot and worker without the internal API: the lifespan stays open until `stop`."""
    async with app.router.lifespan_context(app):
        await stop.wait()


async def run_roles(
    servers: list[RoleServer], app: FastAPI, *, hold_lifespan: bool, stop: asyncio.Event
) -> None:
    """Serve until `stop` is set; then every server shuts down gracefully."""

    async def stop_servers() -> None:
        await stop.wait()
        for server in servers:
            server.should_exit = True

    jobs: list[Coroutine[Any, Any, None]] = [server.serve() for server in servers]
    if hold_lifespan:
        jobs.append(_hold_lifespan(app, stop))
    watcher = asyncio.create_task(stop_servers())
    try:
        await asyncio.gather(*jobs)
    finally:
        stop.set()
        await watcher


async def serve(settings: Settings, app: FastAPI, web: FastAPI | None) -> None:
    """Run the enabled roles until SIGINT or SIGTERM."""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()

    def request_stop(_signal: int, _frame: object) -> None:
        loop.call_soon_threadsafe(stop.set)

    previous = {sig: signal.signal(sig, request_stop) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        await run_roles(
            build_servers(settings, app, web),
            app,
            hold_lifespan=not settings.api_enabled,
            stop=stop,
        )
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def web_freight_search(settings: Settings) -> FreightSearch | None:
    """The lookup of offer numbers for the tour page (WP 2.3); None until a source is approved."""
    try:
        return build_freight_search(settings, SystemClock())
    except NotConfiguredError:
        return None


def main() -> None:
    settings = Settings()
    app = create_app(settings)
    web = (
        create_web_app(settings, freight_search=web_freight_search(settings))
        if settings.web_enabled
        else None
    )
    use_selector_loop_policy()
    run_async(serve(settings, app, web))


if __name__ == "__main__":
    main()
