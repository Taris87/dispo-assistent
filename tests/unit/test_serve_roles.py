"""The process serves the internal API and the web app on separate ports (ARCHITECTURE 3.1,
I66): a reverse proxy that forwards only the web port can never reach the internal API (T8)."""

import asyncio
import urllib.request
from collections.abc import Callable
from typing import Any

import pytest

from dispo_assistent.core.logging import configure_logging
from dispo_assistent.main import build_servers, create_app, run_roles
from dispo_assistent.web.app import create_web_app


def test_api_and_web_app_get_their_own_servers(settings_factory: Callable[..., Any]) -> None:
    settings = settings_factory(api_port=18000, web_host="0.0.0.0", web_port=18080)  # noqa: S104
    app, web = create_app(settings), create_web_app(settings)

    api_server, web_server = build_servers(settings, app, web)

    assert (api_server.config.app, api_server.config.port) == (app, 18000)
    assert (web_server.config.app, web_server.config.host, web_server.config.port) == (
        web,
        "0.0.0.0",  # noqa: S104 - inside the container; the host publishes 127.0.0.1 only
        18080,
    )
    assert not api_server.config.access_log and not web_server.config.access_log  # J63


def test_disabled_roles_get_no_server(settings_factory: Callable[..., Any]) -> None:
    settings = settings_factory(api_enabled=False, web_enabled=False)
    assert build_servers(settings, create_app(settings), None) == []
    only_web = settings_factory(api_enabled=False)
    (server,) = build_servers(only_web, create_app(only_web), create_web_app(only_web))
    assert server.config.port == only_web.web_port


async def test_both_servers_run_until_stop(settings_factory: Callable[..., Any]) -> None:
    settings = settings_factory()
    app = create_app(settings)
    servers = build_servers(settings, app, create_web_app(settings))
    for server in servers:
        server.config.port = 0  # a free port chosen by the system
    stop = asyncio.Event()
    running = asyncio.create_task(run_roles(servers, app, hold_lifespan=False, stop=stop))
    for _ in range(200):
        if all(server.started for server in servers):
            break
        await asyncio.sleep(0.02)
    assert all(server.started for server in servers)

    stop.set()
    await asyncio.wait_for(running, timeout=10)
    assert all(server.should_exit for server in servers)


async def test_without_servers_the_lifespan_is_held_until_stop(
    settings_factory: Callable[..., Any],
) -> None:
    settings = settings_factory(api_enabled=False, web_enabled=False)
    app = create_app(settings)
    stop = asyncio.Event()
    running = asyncio.create_task(run_roles([], app, hold_lifespan=True, stop=stop))
    for _ in range(200):
        if getattr(app.state, "engine", None) is not None:
            break
        await asyncio.sleep(0.01)
    assert app.state.engine is not None  # bot and worker would run now

    stop.set()
    await asyncio.wait_for(running, timeout=10)


def _status(url: str) -> int:
    with urllib.request.urlopen(url, timeout=5) as response:  # noqa: S310 - local test server
        return int(response.status)


async def test_served_requests_leave_no_client_address_in_the_log(
    settings_factory: Callable[..., Any], capsys: pytest.CaptureFixture[str]
) -> None:
    """J63, RULES.md rule 14: no IP address in the application's log, checked with real servers
    and real requests. uvicorn writes an access line with the client address whenever its access
    logger reaches a handler, also through the root logger, whatever `access_log` says; the app's
    lifespan configures logging (to stdout) after the servers are built."""
    try:
        settings = settings_factory()
        app = create_app(settings)
        servers = build_servers(settings, app, create_web_app(settings))
        for server in servers:
            server.config.port = 0
        stop = asyncio.Event()
        running = asyncio.create_task(run_roles(servers, app, hold_lifespan=False, stop=stop))
        for _ in range(200):
            if all(server.started for server in servers):
                break
            await asyncio.sleep(0.02)
        api_port, web_port = (s.servers[0].sockets[0].getsockname()[1] for s in servers)

        statuses = [
            await asyncio.to_thread(_status, f"http://127.0.0.1:{api_port}/health"),
            await asyncio.to_thread(_status, f"http://127.0.0.1:{web_port}/anmelden"),
        ]

        stop.set()
        await asyncio.wait_for(running, timeout=10)
    finally:
        configure_logging("INFO")
    assert statuses == [200, 200]
    log = capsys.readouterr().out
    assert '"event": "startup"' in log  # the lifespan's logging is what is checked here
    assert '"logger": "uvicorn.access"' not in log
    assert "GET /health" not in log and "GET /anmelden" not in log
