"""Sign-in, sessions, CSRF and lock of the web app against PostgreSQL (WP 2.1; ARCHITECTURE
22, 24.3; SECURITY T19, T20; RULES.md rules 13 and 14)."""

from __future__ import annotations

import re
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from dispo_assistent.audit.models import AuditEvent
from dispo_assistent.bootstrap import bootstrap
from dispo_assistent.core.clock import FixedClock
from dispo_assistent.db.session import session_factory
from dispo_assistent.persons.schemas import Role
from dispo_assistent.web import auth, passwords
from dispo_assistent.web.accounts import create_account
from dispo_assistent.web.app import create_web_app
from dispo_assistent.web.models import WebSession, WebUser
from dispo_assistent.web.security import LOGIN_COOKIE, SESSION_COOKIE, token_hash

PASSWORD = "richtig-langes-Passwort-1"
WRONG = "falsches-Passwort-123"
MAX_FAILURES = 3
GENERIC_FAILURE = "Anmeldung nicht möglich"
PAGES = ("/", "/angebote")  # every page except the sign-in page (the dashboard since WP 2.4)
ROOT = Path(__file__).resolve().parents[2]
CSRF = re.compile(r'name="csrf_token" value="([0-9a-f]{64})"')


@dataclass
class Web:
    client: TestClient
    clock: FixedClock
    sessions: async_sessionmaker[AsyncSession]


@pytest.fixture
async def web(
    committed_engine: AsyncEngine, settings_factory: Callable[..., Any], database_url: str
) -> AsyncIterator[Web]:
    clock = FixedClock(datetime(2026, 12, 3, 7, 0, tzinfo=UTC))
    settings = settings_factory(
        database_url=database_url,
        web_login_max_failures=MAX_FAILURES,
        web_login_lock_minutes=15,
        web_session_idle_minutes=30,
        web_session_max_hours=8,
    )
    sessions = session_factory(committed_engine)
    async with sessions() as session, session.begin():
        # settings and permission table as after the first start: the dashboard needs both
        await bootstrap(session, clock=clock, defaults_path=ROOT / "config" / "defaults.yaml")
        await create_account(
            session,
            clock,
            username="admin",
            password=PASSWORD,
            display_name="Admin TEST",
            role=Role.ADMIN,
        )
    app = create_web_app(settings, clock=clock)
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as client:
        yield Web(client=client, clock=clock, sessions=sessions)


def csrf_of(response: httpx2.Response) -> str:
    match = CSRF.search(response.text)
    assert match is not None, response.text
    return match.group(1)


def log_in(
    client: TestClient, username: str = "admin", password: str = PASSWORD, *, remember: bool = False
) -> httpx2.Response:
    form = {
        "username": username,
        "password": password,
        "csrf_token": csrf_of(client.get("/anmelden")),
    }
    if remember:
        form["remember"] = "on"
    return client.post("/anmelden", data=form)


def log_out(client: TestClient) -> httpx2.Response:
    return client.post("/abmelden", data={"csrf_token": csrf_of(client.get("/"))})


async def events(web: Web, event_type: str) -> list[AuditEvent]:
    async with web.sessions() as session:
        return list(
            (
                await session.scalars(
                    select(AuditEvent)
                    .where(AuditEvent.event_type == event_type)
                    .order_by(AuditEvent.occurred_at)
                )
            ).all()
        )


async def account(web: Web, username: str = "admin") -> WebUser:
    async with web.sessions() as session:
        user = await session.scalar(select(WebUser).where(WebUser.username == username))
        assert user is not None
        return user


async def stored_sessions(web: Web) -> list[WebSession]:
    async with web.sessions() as session:
        return list((await session.scalars(select(WebSession))).all())


# --- without a session ---------------------------------------------------------------------


@pytest.mark.parametrize("path", PAGES)
async def test_every_page_without_session_redirects_to_sign_in(web: Web, path: str) -> None:
    response = web.client.get(path)
    assert response.status_code == 303
    assert response.headers["location"] == "/anmelden"


async def test_sign_out_without_session_redirects_to_sign_in(web: Web) -> None:
    response = web.client.post("/abmelden", data={"csrf_token": "0" * 64})
    assert (response.status_code, response.headers["location"]) == (303, "/anmelden")


async def test_a_forged_session_cookie_is_no_session(web: Web) -> None:
    web.client.cookies.set(SESSION_COOKIE, "forged-token")
    assert web.client.get("/").status_code == 303


# --- sign-in -------------------------------------------------------------------------------


async def test_sign_in_page_carries_a_csrf_token_bound_to_a_login_cookie(web: Web) -> None:
    response = web.client.get("/anmelden")
    assert response.status_code == 200
    assert "Anmelden" in response.text
    assert csrf_of(response)
    cookie = response.headers["set-cookie"]
    assert cookie.startswith(f"{LOGIN_COOKIE}=")
    for attribute in ("httponly", "secure", "samesite=strict", "path=/"):
        assert attribute in cookie.lower()


async def test_sign_in_creates_a_server_side_session_with_a_hardened_cookie(web: Web) -> None:
    response = log_in(web.client)

    assert (response.status_code, response.headers["location"]) == (303, "/")
    cookie = next(
        c for c in response.headers.get_list("set-cookie") if c.startswith(SESSION_COOKIE)
    )
    for attribute in ("httponly", "secure", "samesite=strict", "path=/"):
        assert attribute in cookie.lower()
    assert "max-age" not in cookie.lower()  # without "Angemeldet bleiben": ends with the browser
    token = web.client.cookies[SESSION_COOKIE]
    (stored,) = await stored_sessions(web)
    assert stored.id_hash == token_hash(token) != token  # only the hash is stored
    page = web.client.get("/")
    assert page.status_code == 200
    assert "Admin TEST" in page.text
    assert 'aria-label="Erneut laden"' not in page.text  # nothing failed: no reload (J70)
    user = await account(web)
    (event,) = await events(web, "WEB_LOGIN")
    assert (event.actor_type, event.actor_id) == ("WEB", user.person_id)
    assert user.last_login_at == web.clock.now()


async def test_stay_signed_in_keeps_the_cookie_until_the_session_ends(web: Web) -> None:
    response = log_in(web.client, remember=True)
    cookie = next(
        c for c in response.headers.get_list("set-cookie") if c.startswith(SESSION_COOKIE)
    )
    assert f"max-age={8 * 3600}" in cookie.lower()


async def test_signed_in_visitor_of_the_sign_in_page_goes_to_the_overview(web: Web) -> None:
    log_in(web.client)
    response = web.client.get("/anmelden")
    assert (response.status_code, response.headers["location"]) == (303, "/")


async def test_sign_in_issues_a_new_session_id_and_ends_the_old_one(web: Web) -> None:
    log_in(web.client)
    first = web.client.cookies[SESSION_COOKIE]
    # The browser still presents the first session when it signs in again (session fixation).
    web.client.cookies.delete(SESSION_COOKIE)
    token = csrf_of(web.client.get("/anmelden"))
    domain = next(c.domain for c in web.client.cookies.jar if c.name == LOGIN_COOKIE)
    web.client.cookies.set(SESSION_COOKIE, first, domain=domain)

    response = web.client.post(
        "/anmelden", data={"username": "admin", "password": PASSWORD, "csrf_token": token}
    )

    assert response.status_code == 303
    second = web.client.cookies[SESSION_COOKIE]
    assert second != first
    by_hash = {s.id_hash: s for s in await stored_sessions(web)}
    assert by_hash[token_hash(first)].revoked_at is not None
    assert by_hash[token_hash(second)].revoked_at is None


async def test_an_unknown_previous_session_is_simply_replaced(web: Web) -> None:
    token = csrf_of(web.client.get("/anmelden"))
    domain = next(c.domain for c in web.client.cookies.jar if c.name == LOGIN_COOKIE)
    web.client.cookies.set(SESSION_COOKIE, "never-issued", domain=domain)
    response = web.client.post(
        "/anmelden", data={"username": "admin", "password": PASSWORD, "csrf_token": token}
    )
    assert response.status_code == 303
    assert web.client.cookies[SESSION_COOKIE] != "never-issued"


async def test_an_outdated_password_hash_is_renewed_at_sign_in(web: Web) -> None:
    weak = PasswordHasher(time_cost=1, memory_cost=8 * 1024, parallelism=1).hash(PASSWORD)
    async with web.sessions() as session, session.begin():
        user = await session.scalar(select(WebUser).where(WebUser.username == "admin"))
        assert user is not None
        user.password_hash = weak

    assert log_in(web.client).status_code == 303

    renewed = (await account(web)).password_hash
    assert renewed != weak
    assert not passwords.needs_rehash(renewed)


async def test_username_ignores_case_and_surrounding_spaces(web: Web) -> None:
    assert log_in(web.client, username="  ADMIN ").status_code == 303


async def test_a_person_without_telegram_can_sign_in(web: Web) -> None:
    async with web.sessions() as session, session.begin():
        await create_account(
            session,
            web.clock,
            username="buchhaltung",
            password=PASSWORD,
            display_name="Buchhaltung TEST",
            role=Role.ADMIN,
        )
    assert log_in(web.client, username="buchhaltung").status_code == 303
    assert "Buchhaltung TEST" in web.client.get("/").text


# --- CSRF ----------------------------------------------------------------------------------


@pytest.mark.parametrize("token", [None, "", "0" * 64])
async def test_sign_in_without_valid_csrf_token_is_refused(web: Web, token: str | None) -> None:
    web.client.get("/anmelden")
    form = {"username": "admin", "password": PASSWORD}
    if token is not None:
        form["csrf_token"] = token
    response = web.client.post("/anmelden", data=form)
    assert response.status_code == 403
    assert await stored_sessions(web) == []


async def test_sign_in_without_login_cookie_is_refused(web: Web) -> None:
    token = csrf_of(web.client.get("/anmelden"))
    web.client.cookies.clear()
    response = web.client.post(
        "/anmelden", data={"username": "admin", "password": PASSWORD, "csrf_token": token}
    )
    assert response.status_code == 403


@pytest.mark.parametrize("token", [None, "0" * 64])
async def test_sign_out_without_valid_csrf_token_is_refused(web: Web, token: str | None) -> None:
    log_in(web.client)
    response = web.client.post("/abmelden", data={} if token is None else {"csrf_token": token})
    assert response.status_code == 403
    assert web.client.get("/").status_code == 200  # the session is still valid


async def test_a_form_that_is_not_urlencoded_is_refused(web: Web) -> None:
    token = csrf_of(web.client.get("/anmelden"))
    response = web.client.post(
        "/anmelden",
        content=f"username=admin&password={PASSWORD}&csrf_token={token}",
        headers={"content-type": "text/plain"},
    )
    assert response.status_code == 403


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b"username=admin&csrf_token=" + b"x" * (9 * 1024), "too large"),
        (b"username=%FF%FE&csrf_token=x", "not UTF-8"),
        (b"&".join(b"f%d=1" % i for i in range(30)), "too many fields"),
    ],
)
async def test_unacceptable_forms_are_refused(web: Web, content: bytes, reason: str) -> None:
    web.client.get("/anmelden")
    response = web.client.post(
        "/anmelden",
        content=content,
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert response.status_code == 403, reason


# --- failed attempts and lock ----------------------------------------------------------------


async def test_wrong_password_counts_and_locks_after_the_limit(web: Web) -> None:
    for attempt in range(1, MAX_FAILURES):
        response = log_in(web.client, password=WRONG)
        assert response.status_code == 200
        assert GENERIC_FAILURE in response.text
        assert (await account(web)).failed_logins == attempt

    log_in(web.client, password=WRONG)

    user = await account(web)
    assert user.locked_until is not None and user.locked_until > web.clock.now()
    assert len(await events(web, "WEB_LOGIN_FAILED")) == MAX_FAILURES
    (locked,) = await events(web, "WEB_USER_LOCKED")
    assert locked.actor_id == user.person_id
    # Locked: even the right password fails, with the same answer.
    response = log_in(web.client)
    assert response.status_code == 200
    assert GENERIC_FAILURE in response.text
    assert await stored_sessions(web) == []
    # After the lock time the right password works again.
    web.clock.advance(minutes=16)
    assert log_in(web.client).status_code == 303
    assert (await account(web)).failed_logins == 0


async def test_unknown_user_gets_the_same_answer_as_a_wrong_password(web: Web) -> None:
    wrong_password = log_in(web.client, password=WRONG)
    unknown_user = log_in(web.client, username="niemand", password=WRONG)

    assert unknown_user.status_code == wrong_password.status_code == 200
    assert _message(unknown_user) == _message(wrong_password)
    failures = await events(web, "WEB_LOGIN_FAILED")
    assert [event.details["reason"] for event in failures] == ["WRONG_PASSWORD", "UNKNOWN_USER"]
    assert "niemand" not in str(failures[1].details)  # typed names may be passwords


async def test_deactivated_account_cannot_sign_in(web: Web) -> None:
    async with web.sessions() as session, session.begin():
        user = await session.scalar(select(WebUser).where(WebUser.username == "admin"))
        assert user is not None
        user.is_active = False
    response = log_in(web.client)
    assert response.status_code == 200
    assert GENERIC_FAILURE in response.text


async def test_password_appears_in_no_log_and_no_audit_event(
    web: Web, capsys: pytest.CaptureFixture[str]
) -> None:
    log_in(web.client, password=WRONG)
    log_in(web.client)
    captured = capsys.readouterr()
    assert PASSWORD not in captured.out + captured.err
    assert WRONG not in captured.out + captured.err
    async with web.sessions() as session:
        details = [str(e.details) for e in (await session.scalars(select(AuditEvent))).all()]
    assert details
    assert not any(PASSWORD in d or WRONG in d for d in details)


def _message(response: httpx2.Response) -> str:
    match = re.search(r'role="alert"[^>]*>(.*?)<', response.text, re.S)
    assert match is not None
    return match.group(1).strip()


# --- sign-out and expiry ---------------------------------------------------------------------


async def test_sign_out_ends_the_session(web: Web) -> None:
    log_in(web.client)
    token = web.client.cookies[SESSION_COOKIE]

    response = log_out(web.client)

    assert (response.status_code, response.headers["location"]) == (303, "/anmelden")
    (stored,) = await stored_sessions(web)
    assert stored.revoked_at == web.clock.now()
    (event,) = await events(web, "WEB_LOGOUT")
    assert event.actor_type == "WEB"
    web.client.cookies.set(SESSION_COOKIE, token)  # the old cookie is worthless now
    assert web.client.get("/").status_code == 303


async def test_session_ends_after_inactivity(web: Web) -> None:
    log_in(web.client)
    web.clock.advance(minutes=29)
    assert web.client.get("/").status_code == 200  # activity moves the idle limit
    web.clock.advance(minutes=29)
    assert web.client.get("/").status_code == 200
    web.clock.advance(minutes=31)
    assert web.client.get("/").status_code == 303


async def test_session_ends_after_its_maximum_age_despite_activity(web: Web) -> None:
    log_in(web.client)
    for _ in range(16):  # 8 h of activity every 29 minutes
        web.clock.advance(minutes=29)
        web.client.get("/")
    web.clock.advance(minutes=29)
    assert web.client.get("/").status_code == 303


async def test_deactivating_the_account_ends_its_sessions(web: Web) -> None:
    log_in(web.client)
    async with web.sessions() as session, session.begin():
        user = await session.scalar(select(WebUser).where(WebUser.username == "admin"))
        assert user is not None
        user.is_active = False
    assert web.client.get("/").status_code == 303


async def test_revoking_ends_every_open_session_of_the_account_and_only_those(web: Web) -> None:
    # WP 2.8: deactivating an account or resetting its password ends all its sessions (J83, J84).
    log_in(web.client)
    log_out(web.client)  # an ended session keeps its end time
    log_in(web.client)
    other = TestClient(web.client.app, base_url="https://testserver", follow_redirects=False)
    log_in(other)
    user = await account(web)
    web.clock.advance(minutes=1)
    async with web.sessions() as session, session.begin():
        revoked = await auth.revoke_sessions(session, user.id, web.clock.now())
        again = await auth.revoke_sessions(session, user.id, web.clock.now())
        nobody = await auth.revoke_sessions(session, uuid.uuid4(), web.clock.now())
    assert (revoked, again, nobody) == (2, 0, 0)
    ended = [s.revoked_at for s in await stored_sessions(web) if s.revoked_at is not None]
    assert sorted(ended) == sorted([web.clock.now() - timedelta(minutes=1), *[web.clock.now()] * 2])
    assert web.client.get("/").status_code == 303
    assert other.get("/").status_code == 303


# --- page content and headers ----------------------------------------------------------------


async def test_names_with_html_appear_as_text(web: Web) -> None:
    async with web.sessions() as session, session.begin():
        await create_account(
            session,
            web.clock,
            username="html",
            password=PASSWORD,
            display_name="<script>alert(1)</script>",
            role=Role.ADMIN,
        )
    log_in(web.client, username="html")
    page = web.client.get("/").text
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page


async def test_security_headers_on_every_kind_of_response(web: Web) -> None:
    responses = {
        "sign-in page": web.client.get("/anmelden"),
        "redirect": web.client.get("/"),
        "stylesheet": web.client.get("/static/app.css"),
        "not found": web.client.get("/gibt-es-nicht"),
        "refused": web.client.post("/anmelden", data={}),
    }
    log_in(web.client)
    responses["page"] = web.client.get("/")
    for name, response in responses.items():
        headers = response.headers
        assert "default-src 'none'" in headers["content-security-policy"], name
        assert headers["x-frame-options"] == "DENY", name
        assert headers["x-content-type-options"] == "nosniff", name
    assert responses["page"].headers["cache-control"] == "no-store"


async def test_pages_load_nothing_from_foreign_sources(web: Web) -> None:
    sign_in = web.client.get("/anmelden").text
    log_in(web.client)
    page = web.client.get("/").text
    for html in (sign_in, page):
        assert not re.search(r'(src|href)="(https?:)?//', html)
