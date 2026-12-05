"""Every route of the web app needs a session, every writing route a CSRF token (WP 3.0, E1;
RULES.md rule 13; ARCHITECTURE 24.3; SECURITY 4.12, T19, T20).

The routes come from the app itself, so a page added later is checked without a new test:

- Without a session every route except the sign-in leads to the sign-in page (303).
- Every writing route refuses a missing, an invalid and another session's CSRF token with 403.

Path parameters are filled with an id that exists nowhere, so a writing route has to check the
token before it looks at its target (I126). Static files (CSS, scripts, icons) are no page: the
sign-in page needs them, and they hold no data (I126). A test with two unprotected routes shows
that the check finds what it is meant to find.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, Response
from fastapi.routing import APIRoute, iter_route_contexts
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from starlette.routing import Mount

from dispo_assistent.audit.models import AuditEvent
from dispo_assistent.bootstrap import bootstrap
from dispo_assistent.core.clock import FixedClock
from dispo_assistent.db.session import session_factory
from dispo_assistent.persons.schemas import Role
from dispo_assistent.telegram.models import AdminActionRecord
from dispo_assistent.web.accounts import create_account
from dispo_assistent.web.app import create_web_app
from dispo_assistent.web.common import SIGN_IN_PATH, SignedIn, redirect
from dispo_assistent.web.security import CSRF_FIELD

from .conftest import ROOT

pytestmark = pytest.mark.integration

PASSWORD = "richtig-langes-Passwort-1"  # gitleaks:allow - invented test value
CSRF = re.compile(r'name="csrf_token" value="([0-9a-f]{64})"')
PARAMETER = re.compile(r"\{[^}]+\}")
UNKNOWN_ID = "01a23c14-0000-7000-8000-000000000000"
PUBLIC = {("GET", SIGN_IN_PATH), ("POST", SIGN_IN_PATH)}  # the sign-in itself
WRITING = {"POST", "PUT", "PATCH", "DELETE"}
INVALID_TOKEN = "0" * 64
# Ordinary fields of the forms, so a refusal is about the token and not about an empty form.
FIELDS = {"aktion": "voll", "aktion_token": "x", "entscheidung": "ablehnen", "zurueck": "angebote"}


@dataclass
class Web:
    app: FastAPI
    client: TestClient
    sessions: async_sessionmaker[AsyncSession]


@pytest.fixture
async def web(
    committed_engine: AsyncEngine, settings_factory: Callable[..., Any], database_url: str
) -> AsyncIterator[Web]:
    clock = FixedClock(datetime(2026, 12, 7, 7, 0, tzinfo=UTC))
    sessions = session_factory(committed_engine)
    async with sessions() as session, session.begin():
        # settings and permission table as after the first start; an admin has every right
        await bootstrap(session, clock=clock, defaults_path=ROOT / "config" / "defaults.yaml")
        await create_account(
            session,
            clock,
            username="admin",
            password=PASSWORD,
            display_name="Admin TEST",
            role=Role.ADMIN,
        )
    app = create_web_app(settings_factory(database_url=database_url), clock=clock)
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as client:
        yield Web(app, client, sessions)


def routes(app: FastAPI) -> list[tuple[str, str]]:
    """(method, path) of every route of the app; path parameters hold an unknown id."""
    found: list[tuple[str, str]] = []
    for context in iter_route_contexts(app.routes):  # also the routes of included routers
        route = context.original_route
        if isinstance(route, Mount) and route.path == "/static":
            continue
        assert isinstance(route, APIRoute), f"a new kind of route, decide here: {route!r}"
        assert context.path_format is not None and context.methods is not None
        path = PARAMETER.sub(UNKNOWN_ID, context.path_format)
        found.extend((method, path) for method in sorted(context.methods - {"HEAD"}))
    return found


def answer(response: Any) -> str:
    return f"{response.status_code} {response.headers.get('location', '')}".strip()


def open_without_session(client: TestClient, app: FastAPI) -> list[str]:
    """Routes that answer a visitor without a session with anything but the sign-in page."""
    client.cookies.clear()
    failures: list[str] = []
    for method, path in routes(app):
        if (method, path) in PUBLIC:
            continue
        form = {CSRF_FIELD: INVALID_TOKEN, **FIELDS} if method in WRITING else None
        response = client.request(method, path, data=form)
        if (response.status_code, response.headers.get("location")) != (303, SIGN_IN_PATH):
            failures.append(f"{method} {path}: {answer(response)}")
    return failures


def log_in(client: TestClient) -> str:
    """Sign in as the admin; the CSRF token of the new session."""
    token = CSRF.search(client.get(SIGN_IN_PATH).text)
    assert token is not None
    response = client.post(
        SIGN_IN_PATH, data={"username": "admin", "password": PASSWORD, CSRF_FIELD: token[1]}
    )
    assert response.status_code == 303
    page = CSRF.search(client.get("/").text)
    assert page is not None
    return page[1]


def accepted_without_csrf(client: TestClient, app: FastAPI) -> list[str]:
    """Writing routes that a signed-in admin reaches with a missing or wrong CSRF token."""
    client.cookies.clear()
    other_session = log_in(client)  # valid, but for a session that is no longer the browser's
    client.cookies.clear()
    log_in(client)
    tokens: dict[str, str | None] = {
        "missing": None,
        "invalid": INVALID_TOKEN,
        "another session's": other_session,
    }
    failures: list[str] = []
    for method, path in routes(app):
        if method not in WRITING:
            continue
        for kind, token in tokens.items():
            form = dict(FIELDS) if token is None else {CSRF_FIELD: token, **FIELDS}
            response = client.request(method, path, data=form)
            if response.status_code != 403:
                failures.append(f"{method} {path} with {kind} token: {answer(response)}")
    return failures


async def count(web: Web, model: type[Any]) -> int:
    async with web.sessions() as session:
        return int(await session.scalar(select(func.count()).select_from(model)) or 0)


async def events_but_sign_ins(web: Web) -> int:
    async with web.sessions() as session:
        found = await session.scalar(
            select(func.count()).select_from(AuditEvent).where(AuditEvent.event_type != "WEB_LOGIN")
        )
    return int(found or 0)


# --- the app --------------------------------------------------------------------------------------


async def test_the_app_has_pages_and_writing_routes(web: Web) -> None:
    """The check below runs over something: the pages of stage 2 are there."""
    found = routes(web.app)
    for expected in (("GET", "/"), ("GET", "/angebote"), ("POST", "/abmelden")):
        assert expected in found
    assert ("POST", f"/touren/{UNKNOWN_ID}/rueckfahrt") in found  # once without a test (E1)
    assert len([r for r in found if r[0] in WRITING]) >= 20


async def test_every_route_but_the_sign_in_needs_a_session(web: Web) -> None:
    assert open_without_session(web.client, web.app) == []
    assert await count(web, AdminActionRecord) == 0


async def test_every_writing_route_refuses_a_missing_or_wrong_csrf_token(web: Web) -> None:
    before = await events_but_sign_ins(web)

    assert accepted_without_csrf(web.client, web.app) == []
    assert await count(web, AdminActionRecord) == 0
    assert await events_but_sign_ins(web) == before  # nothing was done, nothing audited
    assert web.client.get("/").status_code == 200  # the session survived every refusal


# --- the check finds an unprotected route ---------------------------------------------------------


async def _open_page() -> HTMLResponse:
    return HTMLResponse("<p>ohne Anmeldung</p>")


async def _write_without_csrf(_principal: SignedIn) -> Response:
    return redirect("/")


async def test_the_check_finds_a_route_without_session_or_csrf_token(web: Web) -> None:
    web.app.add_api_route("/test-ungeschuetzt", _open_page, methods=["GET"])
    web.app.add_api_route("/test-ohne-csrf", _write_without_csrf, methods=["POST"])

    assert open_without_session(web.client, web.app) == ["GET /test-ungeschuetzt: 200"]
    assert accepted_without_csrf(web.client, web.app) == [
        f"POST /test-ohne-csrf with {kind} token: 303 /"
        for kind in ("missing", "invalid", "another session's")
    ]
