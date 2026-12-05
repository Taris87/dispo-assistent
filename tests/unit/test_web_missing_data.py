"""Missing data never breaks a page (J70): the note stands where the data belongs, and only
then a reload symbol offers to ask again. Without a database, without a part of the data and
with an unexpected error, every answer keeps the security headers."""

from __future__ import annotations

import io
import json
import re
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient

from dispo_assistent.core.logging import configure_logging
from dispo_assistent.web.app import TEMPLATES, create_web_app, reload_href
from dispo_assistent.web.sections import Section, load_section
from dispo_assistent.web.security import LOGIN_COOKIE, SESSION_COOKIE

UNREACHABLE = "postgresql+psycopg://u:p@127.0.0.1:1/dispo_assistent"
RELOAD = 'aria-label="Erneut laden"'
CSRF = re.compile(r'name="csrf_token" value="([0-9a-f]{64})"')


# --- loading one part of a page ------------------------------------------------------------


async def test_a_loaded_part_carries_its_value() -> None:
    async def vehicles() -> list[str]:
        return ["XX-TS 001"]

    section = await load_section("vehicles", "Die Fahrzeuge", vehicles)

    assert section == Section(value=["XX-TS 001"], failed=None)
    assert section.ok


async def test_a_failing_part_becomes_a_note_and_a_log_entry() -> None:
    buffer = io.StringIO()
    configure_logging("INFO", stream=buffer)

    async def vehicles() -> list[str]:
        raise ConnectionError("db at 10.0.0.5 refused")

    section = await load_section("vehicles", "Die Fahrzeuge", vehicles)

    assert not section.ok
    assert section.value is None
    assert section.failed == "Die Fahrzeuge konnten gerade nicht geladen werden."
    assert "10.0.0.5" not in section.failed  # technical details stay in the log
    (entry,) = [json.loads(line) for line in buffer.getvalue().splitlines() if line.strip()]
    assert (entry["event"], entry["section"], entry["level"]) == (
        "page part failed",
        "vehicles",
        "error",
    )


def _render(source: str, **context: Any) -> str:
    return TEMPLATES.env.from_string(source).render(**context)


def test_the_note_of_a_failed_part_offers_a_reload() -> None:
    html = _render(
        '{% from "parts.html" import load_failed %}{{ load_failed(section, "/fahrzeuge?x=1") }}',
        section=Section(value=None, failed="Die Fahrzeuge konnten gerade nicht geladen werden."),
    )
    assert "Die Fahrzeuge konnten gerade nicht geladen werden." in html
    assert RELOAD in html
    assert 'href="/fahrzeuge?x=1"' in html
    assert 'role="status"' in html


def test_a_loaded_part_shows_no_reload() -> None:
    html = _render(
        '{% from "parts.html" import load_failed %}{{ load_failed(section, "/") }}',
        section=Section(value=[], failed=None),
    )
    assert html.strip() == ""


def test_an_unknown_value_is_named_where_it_belongs() -> None:
    html = _render('{% from "parts.html" import unknown %}{{ unknown("Nutzlast fehlt") }}')
    assert ">unbekannt<" in html
    assert 'title="Nutzlast fehlt"' in html
    assert RELOAD not in html  # asking again does not fill a value that nobody entered


# --- without a database --------------------------------------------------------------------


@pytest.fixture
def offline(settings_factory: Callable[..., Any]) -> TestClient:
    return TestClient(
        create_web_app(settings_factory(database_url=UNREACHABLE)),
        base_url="https://testserver",
        follow_redirects=False,
    )


def _assert_headers(response: Any) -> None:
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert response.headers["x-frame-options"] == "DENY"


def test_a_page_without_database_explains_itself_and_offers_a_reload(
    offline: TestClient,
) -> None:
    with offline as client:
        client.cookies.set(SESSION_COOKIE, "some-session")
        response = client.get("/")

    assert response.status_code == 503
    assert "nicht erreichbar" in response.text
    assert RELOAD in response.text
    assert 'href="/"' in response.text
    assert "127.0.0.1" not in response.text
    _assert_headers(response)


def test_the_sign_in_page_still_shows_without_database(offline: TestClient) -> None:
    with offline as client:
        client.cookies.set(SESSION_COOKIE, "some-session")
        response = client.get("/anmelden")

    assert response.status_code == 200
    assert "Anmelden" in response.text
    assert RELOAD not in response.text  # nothing failed yet


def test_sign_in_without_database_says_so_in_the_form(offline: TestClient) -> None:
    with offline as client:
        page = client.get("/anmelden")
        match = CSRF.search(page.text)
        assert match is not None and client.cookies.get(LOGIN_COOKIE)
        response = client.post(
            "/anmelden",
            data={"username": "admin", "password": "egal-wie-lang", "csrf_token": match.group(1)},
        )

    assert response.status_code == 503
    assert "Anmelden" in response.text  # the form stays
    assert "Datenbank antwortet gerade nicht" in response.text
    assert RELOAD in response.text
    assert 'href="/anmelden"' in response.text
    _assert_headers(response)


# --- unexpected errors ---------------------------------------------------------------------


def test_an_unexpected_error_explains_itself_and_offers_a_reload(
    settings_factory: Callable[..., Any],
) -> None:
    app = create_web_app(settings_factory())

    async def broken() -> None:
        raise RuntimeError("geheimer Zustand")

    app.add_api_route("/kaputt", broken)
    with TestClient(app, base_url="https://testserver") as client:
        response = client.get("/kaputt?seite=2")

    assert response.status_code == 500
    assert "konnte gerade nicht angezeigt werden" in response.text
    assert RELOAD in response.text
    assert 'href="/kaputt?seite=2"' in response.text
    assert "geheimer Zustand" not in response.text
    _assert_headers(response)


@pytest.mark.parametrize(
    ("path", "query", "expected"),
    [
        ("/", "", "/"),
        ("/angebote", "status=offen&fahrzeug=1", "/angebote?status=offen&fahrzeug=1"),
        ("//fremde-seite.example/x", "", "/fremde-seite.example/x"),  # never leaves the site
    ],
)
def test_the_reload_symbol_asks_the_same_local_page_again(
    path: str, query: str, expected: str
) -> None:
    assert reload_href(path, query) == expected
