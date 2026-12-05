"""The settings page with accounts against PostgreSQL (WP 2.8; mockup "Einstellungen";
ARCHITECTURE 24.2, 24.3; SECURITY 4.12, S16; RULES.md rules 13 and 14; J82 to J87).

The world: seed with T-01 (XX-TS 001) and T-02 (XX-TS 002), T-01 searched with the mock; web
accounts for the seed admin, a second admin and a member without rights."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlencode

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from dispo_assistent.audit.models import AuditEvent
from dispo_assistent.exchange.mock import MockFreightSearch
from dispo_assistent.matching.models import Candidate
from dispo_assistent.offers.models import Offer
from dispo_assistent.persons.schemas import Role
from dispo_assistent.settings.models import Setting
from dispo_assistent.settings.schemas import SettingScope
from dispo_assistent.settings.service import SettingsService
from dispo_assistent.telegram.models import AdminActionRecord
from dispo_assistent.tours.models import Tour
from dispo_assistent.web import account_admin
from dispo_assistent.web.accounts import create_account
from dispo_assistent.web.app import create_web_app
from dispo_assistent.web.models import WebUser
from dispo_assistent.web.security import SESSION_COOKIE

from .conftest import ADMIN_TELEGRAM_ID, MEMBER_TELEGRAM_ID, ROOT, TelegramWorld

pytestmark = pytest.mark.integration

OFFERS = ROOT / "fixtures" / "exchange" / "freight-offers"
PASSWORD = "richtig-langes-Passwort-1"
NEW_PASSWORD = "neues-langes-Passwort-2"  # gitleaks:allow - invented test value
CSRF = re.compile(r'name="csrf_token" value="([0-9a-f]{64})"')
EVIL = "<script>alert(1)</script>"
UNKNOWN_ID = "01a23c14-0000-7000-8000-000000000000"
ROUTES = [
    ("GET", "/einstellungen"),
    ("POST", "/einstellungen"),
    ("POST", "/einstellungen/vorschau"),
    ("POST", "/einstellungen/exchange"),
    ("GET", "/einstellungen/konten/neu"),
    ("POST", "/einstellungen/konten"),
    ("GET", f"/einstellungen/konten/{UNKNOWN_ID}/passwort"),
    ("POST", f"/einstellungen/konten/{UNKNOWN_ID}/passwort"),
    ("POST", f"/einstellungen/konten/{UNKNOWN_ID}/deaktivieren"),
]


@dataclass
class Web:
    client: TestClient
    world: TelegramWorld
    app: Any


@pytest.fixture
async def web(
    telegram_world: TelegramWorld, settings_factory: Callable[..., Any], database_url: str
) -> AsyncIterator[Web]:
    world = telegram_world
    async with world.sessions() as session, session.begin():
        for username, telegram_id, role in (
            ("admin", ADMIN_TELEGRAM_ID, Role.ADMIN),
            ("admin2", None, Role.ADMIN),
            ("mitglied", MEMBER_TELEGRAM_ID, Role.MITGLIED),
        ):
            await create_account(
                session,
                world.clock,
                username=username,
                password=PASSWORD,
                display_name=f"TEST {username}",
                role=role,
                telegram_user_id=telegram_id,
            )
    app = create_web_app(
        settings_factory(database_url=database_url),
        clock=world.clock,
        freight_search=MockFreightSearch(world.clock, OFFERS),
    )
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as client:
        yield Web(client, world, app)


def other_client(web: Web) -> TestClient:
    return TestClient(web.app, base_url="https://testserver", follow_redirects=False)


def log_in(client: TestClient, username: str = "admin", password: str = PASSWORD) -> None:
    token = CSRF.search(client.get("/anmelden").text)
    assert token is not None
    response = client.post(
        "/anmelden", data={"username": username, "password": password, "csrf_token": token[1]}
    )
    assert response.status_code == 303, response.text


def csrf(response: httpx2.Response) -> str:
    found = CSRF.search(response.text)
    assert found is not None, response.text
    return found[1]


class FormFields(HTMLParser):
    """The fields a browser would send with the form `form_id` (text, checked boxes, selects)."""

    def __init__(self, form_id: str) -> None:
        super().__init__()
        self.form_id = form_id
        self.inside = False
        self.fields: list[tuple[str, str]] = []
        self._select: str | None = None
        self._first: str | None = None
        self._chosen: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        found = {name: value or "" for name, value in attrs}
        if tag == "form":
            self.inside = found.get("id") == self.form_id
        if not self.inside:
            return
        if tag == "input" and found.get("name"):
            if found.get("type") in ("checkbox", "radio"):
                if "checked" in found:
                    self.fields.append((found["name"], found.get("value", "on")))
            else:
                self.fields.append((found["name"], found.get("value", "")))
        elif tag == "select":
            self._select, self._first, self._chosen = found.get("name"), None, None
        elif tag == "option" and self._select:
            if self._first is None:
                self._first = found.get("value", "")
            if "selected" in found:
                self._chosen = found.get("value", "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self.inside = False
        if tag == "select" and self._select:
            self.fields.append((self._select, self._chosen or self._first or ""))
            self._select = None


def page_form(response: httpx2.Response) -> list[tuple[str, str]]:
    parser = FormFields("settings-form")
    parser.feed(response.text)
    assert parser.fields, "the settings form is missing"
    return parser.fields


def replaced(fields: list[tuple[str, str]], **values: str) -> list[tuple[str, str]]:
    names = {name.replace("__", "."): value for name, value in values.items()}
    return [(name, names.get(name, value)) for name, value in fields]


def post_form(client: TestClient, path: str, fields: list[tuple[str, str]]) -> httpx2.Response:
    """Send repeated fields (checkbox groups) like a browser does."""
    return client.post(
        path,
        content=urlencode(fields),
        headers={"content-type": "application/x-www-form-urlencoded"},
    )


async def count(web: Web, model: Any, *where: Any) -> int:
    async with web.world.sessions() as session:
        return int(await session.scalar(select(func.count()).select_from(model).where(*where)) or 0)


async def actions(web: Web) -> list[AdminActionRecord]:
    async with web.world.sessions() as session:
        return list(
            (
                await session.scalars(
                    select(AdminActionRecord).order_by(
                        AdminActionRecord.received_at, AdminActionRecord.id
                    )
                )
            ).all()
        )


async def account(web: Web, username: str) -> WebUser:
    async with web.world.sessions() as session:
        found = await session.scalar(select(WebUser).where(WebUser.username == username))
    assert found is not None
    return found


async def tour(web: Web, label: str = "T-01") -> Tour:
    async with web.world.sessions() as session:
        found = await session.scalar(select(Tour).where(Tour.source_ref == f"SEED:{label}"))
    assert found is not None
    return found


# --- without a session, without a right -------------------------------------------------------


@pytest.mark.parametrize(("method", "path"), ROUTES)
async def test_every_settings_route_without_session_goes_to_sign_in(
    web: Web, method: str, path: str
) -> None:
    response = web.client.request(method, path, data={"csrf_token": "0" * 64})
    assert (response.status_code, response.headers["location"]) == (303, "/anmelden")


async def test_a_member_without_right_is_refused_on_every_route_with_audit(web: Web) -> None:
    log_in(web.client, "mitglied")
    page = web.client.get("/einstellungen")
    assert page.status_code == 403
    token = csrf(page)
    admin2 = await account(web, "admin2")
    posts = [
        ("/einstellungen", {"corridor.max_distance_km": "40"}),
        ("/einstellungen/vorschau", {"corridor.max_distance_km": "40"}),
        ("/einstellungen/exchange", {}),
        ("/einstellungen/konten", {"username": "neu", "password": NEW_PASSWORD}),
        (f"/einstellungen/konten/{admin2.id}/passwort", {"password": NEW_PASSWORD}),
        (f"/einstellungen/konten/{admin2.id}/deaktivieren", {}),
    ]
    for path, data in posts:
        response = web.client.post(path, data={"csrf_token": token, **data})
        assert response.status_code == 403, path
        assert "Nicht berechtigt" in response.text
    for path in ("/einstellungen/konten/neu", f"/einstellungen/konten/{admin2.id}/passwort"):
        assert web.client.get(path).status_code == 403
    assert [(a.action, a.result) for a in await actions(web)] == [
        ("EINSTELLUNG_AENDERN", "DENIED"),
        ("EINSTELLUNG_AENDERN", "DENIED"),
        ("EINSTELLUNG_AENDERN", "DENIED"),
        ("KONTO_ANLEGEN", "DENIED"),
        ("PASSWORT_ZURUECKSETZEN", "DENIED"),
        ("KONTO_DEAKTIVIEREN", "DENIED"),
    ]
    denied = await count(web, AuditEvent, AuditEvent.event_type == "ACTION_DENIED")
    assert denied == 9  # three pages and six actions
    assert (await account(web, "admin2")).is_active


async def test_without_csrf_token_nothing_happens(web: Web) -> None:
    log_in(web.client)
    response = web.client.post("/einstellungen", data={"corridor.max_distance_km": "40"})
    assert response.status_code == 403
    assert await actions(web) == []


# --- the page -----------------------------------------------------------------------------------


async def test_the_page_shows_values_placeholders_scopes_and_accounts(web: Web) -> None:
    log_in(web.client)
    response = web.client.get("/einstellungen")
    assert response.status_code == 200
    text = response.text
    for part in (
        "Suche &amp; Filter",
        "Planung",
        "Regeln",
        "Frachtbörse",
        "Benutzerkonten",
        "Platzhalter · C14",  # corridor, start value
        "Startwert · Version",
        "Fahrzeug XX-TS 001",
        "Testdaten (Mock)",
        'admin <span class="account-self">(du)</span>',
        "So wirkt der Puffer",
        "Rückfahrt ab",
        'aria-current="page"><svg',  # the navigation marks the page
    ):
        assert part in text, part
    assert "seit der Web-App ohne Wirkung (J65)" in text
    assert 'name="telegram.fields"' not in text, "Telegram keys are shown only"


async def test_the_unchanged_form_saves_nothing(web: Web) -> None:
    log_in(web.client)
    fields = page_form(web.client.get("/einstellungen"))
    versions = await count(web, Setting)

    response = post_form(web.client, "/einstellungen", fields)

    assert (response.status_code, response.headers["location"]) == (
        303,
        "/einstellungen?art=unveraendert",
    )
    assert await count(web, Setting) == versions
    assert await actions(web) == []
    assert "Keine Änderung" in web.client.get(response.headers["location"]).text


async def test_a_change_is_a_new_version_with_audit_and_a_note(web: Web) -> None:
    log_in(web.client)
    fields = page_form(web.client.get("/einstellungen"))
    versions = await count(web, Setting)

    response = post_form(
        web.client, "/einstellungen", replaced(fields, corridor__max_distance_km="42,5")
    )

    assert response.headers["location"] == "/einstellungen?art=gespeichert"
    assert await count(web, Setting) == versions + 1
    async with web.world.sessions() as session:
        found = await SettingsService(session, web.world.clock).require("corridor.max_distance_km")
    assert found.value == 42.5
    (action,) = await actions(web)
    assert (action.action, action.result, action.payload["key"]) == (
        "EINSTELLUNG_AENDERN",
        "APPLIED",
        "corridor.max_distance_km",
    )
    event = await count(
        web,
        AuditEvent,
        AuditEvent.event_type == "SETTING_CHANGED",
        AuditEvent.actor_type == "WEB",
    )
    assert event == 1
    page = web.client.get(response.headers["location"]).text
    assert "Einstellungen gespeichert" in page
    assert "42,5 km" in page
    assert "Platzhalter · C14" not in page, "a value set by a person is no placeholder"


async def test_a_new_buffer_after_unloading_says_the_gaps_were_derived_again(web: Web) -> None:
    log_in(web.client)
    fields = page_form(web.client.get("/einstellungen"))
    response = post_form(
        web.client, "/einstellungen", replaced(fields, gaps__start_buffer_min="45")
    )
    assert response.headers["location"] == "/einstellungen?art=luecken"
    assert "Lücken neu berechnet" in web.client.get(response.headers["location"]).text


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("corridor.max_distance_km", "0", "Bitte einen Wert über 0 eingeben."),
        ("corridor.max_distance_km", "viel", "Bitte eine Zahl eingeben, z. B. 12,5."),
        ("search.interval_min", "2,5", "Bitte eine ganze Zahl eingeben."),
        ("notify.results_per_run", "", "Bitte einen Wert eingeben."),
        ("search.area_radius_km", "250", "Bitte höchstens 200 eingeben."),
    ],
)
async def test_wrong_values_are_rejected_and_nothing_is_saved(
    web: Web, field: str, value: str, message: str
) -> None:
    log_in(web.client)
    fields = page_form(web.client.get("/einstellungen"))
    versions = await count(web, Setting)

    response = post_form(
        web.client, "/einstellungen", replaced(fields, **{field.replace(".", "__"): value})
    )

    assert response.status_code == 422
    assert message in response.text
    assert "gespeichert wurde nichts" in response.text
    assert f'value="{value}"' in response.text, "the typed value stays in the field"
    assert await count(web, Setting) == versions
    assert await actions(web) == []


# --- preview ------------------------------------------------------------------------------------


async def test_the_preview_shows_the_effect_and_changes_nothing(web: Web) -> None:
    log_in(web.client)
    fields = page_form(web.client.get("/einstellungen"))
    async with web.world.sessions() as session:
        before = [
            tuple(row)
            for row in (
                await session.execute(
                    select(Candidate.id, Candidate.status, Candidate.evaluated_at).order_by(
                        Candidate.id
                    )
                )
            ).all()
        ]
    counts = [await count(web, model) for model in (Setting, AuditEvent, AdminActionRecord)]

    response = post_form(
        web.client, "/einstellungen/vorschau", replaced(fields, gaps__start_buffer_min="1440")
    )

    assert response.status_code == 200
    assert "Vorschau – nichts gespeichert" in response.text
    assert "4 angezeigte oder wartende Angebote fielen weg" in response.text
    assert "fällt weg" in response.text
    assert 'value="1440"' in response.text, "the typed value stays for saving"
    assert "Rückfahrt ab 08.12. 15:00" in response.text, "the example uses the new buffer"
    assert [await count(web, model) for model in (Setting, AuditEvent, AdminActionRecord)] == (
        counts
    )
    async with web.world.sessions() as session:
        after = [
            tuple(row)
            for row in (
                await session.execute(
                    select(Candidate.id, Candidate.status, Candidate.evaluated_at).order_by(
                        Candidate.id
                    )
                )
            ).all()
        ]
    assert after == before


async def test_offer_places_with_html_appear_as_text_in_the_preview(web: Web) -> None:
    async with web.world.sessions() as session, session.begin():
        await session.execute(
            update(Offer)
            .where(Offer.public_id == "MOCK-0001")
            .values(pickup_location={"country": "DE", "postal_code": "44135", "city": EVIL})
        )
    log_in(web.client)
    fields = page_form(web.client.get("/einstellungen"))
    response = post_form(
        web.client, "/einstellungen/vorschau", replaced(fields, gaps__start_buffer_min="1440")
    )
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in response.text
    assert EVIL not in response.text


async def test_a_wrong_value_in_the_preview_is_shown_at_its_field(web: Web) -> None:
    log_in(web.client)
    fields = page_form(web.client.get("/einstellungen"))
    response = post_form(
        web.client, "/einstellungen/vorschau", replaced(fields, detour__max_km="-5")
    )
    assert response.status_code == 422
    assert "Bitte eine Zahl eingeben" in response.text
    assert "Vorschau – nichts gespeichert" not in response.text


# --- vehicle and tour ---------------------------------------------------------------------------


async def test_a_vehicle_value_is_set_and_taken_back_on_its_own_page(web: Web) -> None:
    log_in(web.client)
    vehicle = (await tour(web)).vehicle_id
    url = f"/einstellungen?fuer=fahrzeug%3A{vehicle}"
    page = web.client.get(url)
    assert page.status_code == 200
    assert "gilt hier: allgemein" in page.text
    assert "wie allgemein: 100 km" in page.text
    assert 'name="planning.target_days"' not in page.text, "only for all vehicles"

    response = post_form(
        web.client, "/einstellungen", replaced(page_form(page), detour__max_km="60")
    )
    assert (
        response.headers["location"] == f"/einstellungen?fuer=fahrzeug%3A{vehicle}&art=gespeichert"
    )
    async with web.world.sessions() as session:
        found = await SettingsService(session, web.world.clock).require(
            "detour.max_km", vehicle_id=vehicle
        )
    assert (found.value, found.scope) == (60.0, SettingScope.VEHICLE)
    shown = web.client.get(url)
    assert "gilt hier: Fahrzeug" in shown.text

    post_form(web.client, "/einstellungen", replaced(page_form(shown), detour__max_km=""))
    async with web.world.sessions() as session:
        found = await SettingsService(session, web.world.clock).require(
            "detour.max_km", vehicle_id=vehicle
        )
    assert (found.value, found.scope) == (100, SettingScope.GLOBAL)
    assert [a.payload["removed"] for a in await actions(web)] == [False, True]


async def test_a_tour_page_shows_the_tour_and_its_vehicle_value(web: Web) -> None:
    log_in(web.client)
    found = await tour(web)
    page = web.client.get(f"/einstellungen?fuer=tour%3A{found.id}")
    assert page.status_code == 200
    assert "Tour XX-TS 001 · " in page.text
    assert 'name="notify.results_per_run"' not in page.text, "N is chosen per vehicle"


@pytest.mark.parametrize(
    "token", ["quatsch", f"fahrzeug:{UNKNOWN_ID}", f"tour:{UNKNOWN_ID}", "tour:x"]
)
async def test_an_unknown_scope_is_not_found(web: Web, token: str) -> None:
    log_in(web.client)
    assert web.client.get("/einstellungen", params={"fuer": token}).status_code == 404


# --- exchange -------------------------------------------------------------------------------------


async def test_the_connection_test_asks_the_source_and_shows_the_answer(web: Web) -> None:
    log_in(web.client)
    token = csrf(web.client.get("/einstellungen"))
    response = web.client.post("/einstellungen/exchange", data={"csrf_token": token})
    assert response.status_code == 200
    assert "Erreichbar – Antwort in" in response.text
    assert await actions(web) == [], "a read-only test is no change"


async def test_without_a_source_the_connection_test_says_so(
    web: Web, settings_factory: Callable[..., Any], database_url: str
) -> None:
    app = create_web_app(settings_factory(database_url=database_url), clock=web.world.clock)
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as client:
        log_in(client)
        token = csrf(client.get("/einstellungen"))
        response = client.post("/einstellungen/exchange", data={"csrf_token": token})
    assert "Keine Anbindung eingerichtet" in response.text


# --- accounts ------------------------------------------------------------------------------------


async def test_an_account_is_created_and_can_sign_in(web: Web) -> None:
    log_in(web.client)
    form = web.client.get("/einstellungen/konten/neu")
    assert form.status_code == 200
    assert "Konto hinzufügen" in form.text
    response = web.client.post(
        "/einstellungen/konten",
        data={
            "csrf_token": csrf(form),
            "username": "dispo",
            "person": "neu",
            "display_name": EVIL,
            "telegram_user_id": "",
            "password": NEW_PASSWORD,
            "password_repeat": NEW_PASSWORD,
        },
    )
    assert response.status_code == 303
    page = web.client.get(response.headers["location"]).text
    assert "Konto „dispo“ angelegt" in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page and EVIL not in page
    fresh = other_client(web)
    log_in(fresh, "dispo", NEW_PASSWORD)


async def test_a_wrong_account_form_keeps_no_password(web: Web) -> None:
    log_in(web.client)
    form = web.client.get("/einstellungen/konten/neu")
    response = web.client.post(
        "/einstellungen/konten",
        data={
            "csrf_token": csrf(form),
            "username": "admin2",
            "person": "neu",
            "display_name": "TEST neu",
            "telegram_user_id": "12a",
            "password": NEW_PASSWORD,
            "password_repeat": NEW_PASSWORD,
        },
    )
    assert response.status_code == 422
    assert "Den Benutzernamen „admin2“ gibt es schon." in response.text
    assert "Bitte die Telegram-Nutzer-ID als Zahl eingeben." in response.text
    assert NEW_PASSWORD not in response.text
    assert await actions(web) == []


async def test_deactivating_ends_the_sessions_of_the_account(web: Web) -> None:
    second = other_client(web)
    log_in(second, "admin2")
    assert second.get("/einstellungen").status_code == 200
    log_in(web.client)
    admin2 = await account(web, "admin2")
    token = csrf(web.client.get("/einstellungen"))

    response = web.client.post(
        f"/einstellungen/konten/{admin2.id}/deaktivieren", data={"csrf_token": token}
    )

    assert response.status_code == 303
    assert "Konto „admin2“ deaktiviert" in web.client.get(response.headers["location"]).text
    assert second.get("/einstellungen").status_code == 303, "its session is gone"
    fresh = other_client(web)
    login = CSRF.search(fresh.get("/anmelden").text)
    assert login is not None
    refused = fresh.post(
        "/anmelden", data={"username": "admin2", "password": PASSWORD, "csrf_token": login[1]}
    )
    assert refused.status_code == 200 and "Anmeldung nicht möglich" in refused.text


async def test_the_own_account_cannot_be_deactivated(web: Web) -> None:
    log_in(web.client)
    admin = await account(web, "admin")
    token = csrf(web.client.get("/einstellungen"))
    response = web.client.post(
        f"/einstellungen/konten/{admin.id}/deaktivieren", data={"csrf_token": token}
    )
    assert response.status_code == 409
    assert "Das eigene Konto kann man nicht deaktivieren." in response.text
    assert (await account(web, "admin")).is_active


async def test_a_reset_password_replaces_the_old_one(web: Web) -> None:
    second = other_client(web)
    log_in(second, "admin2")
    log_in(web.client)
    admin2 = await account(web, "admin2")
    form = web.client.get(f"/einstellungen/konten/{admin2.id}/passwort")
    assert "Neues Passwort für „admin2“" in form.text

    response = web.client.post(
        f"/einstellungen/konten/{admin2.id}/passwort",
        data={"csrf_token": csrf(form), "password": NEW_PASSWORD, "password_repeat": NEW_PASSWORD},
    )

    assert response.status_code == 303
    assert (
        "Neues Passwort für „admin2“ gesetzt" in web.client.get(response.headers["location"]).text
    )
    assert second.get("/einstellungen").status_code == 303
    log_in(other_client(web), "admin2", NEW_PASSWORD)
    async with web.world.sessions() as session:
        stored = [str(e.details) for e in (await session.scalars(select(AuditEvent))).all()]
    assert not any(NEW_PASSWORD in item for item in stored)


async def test_a_new_own_password_signs_out(web: Web) -> None:
    log_in(web.client)
    admin = await account(web, "admin")
    token = csrf(web.client.get("/einstellungen"))
    response = web.client.post(
        f"/einstellungen/konten/{admin.id}/passwort",
        data={"csrf_token": token, "password": NEW_PASSWORD, "password_repeat": NEW_PASSWORD},
    )
    assert (response.status_code, response.headers["location"]) == (303, "/anmelden")
    assert SESSION_COOKIE in response.headers["set-cookie"]
    assert web.client.get("/einstellungen").status_code == 303
    log_in(web.client, "admin", NEW_PASSWORD)


async def test_a_deactivated_account_comes_back_with_a_new_password(web: Web) -> None:
    log_in(web.client)
    admin2 = await account(web, "admin2")
    token = csrf(web.client.get("/einstellungen"))
    web.client.post(f"/einstellungen/konten/{admin2.id}/deaktivieren", data={"csrf_token": token})
    page = web.client.get("/einstellungen").text
    assert "Wieder aktivieren" in page

    form = web.client.get(f"/einstellungen/konten/{admin2.id}/passwort")
    assert "„admin2“ wieder aktivieren" in form.text
    mismatch = web.client.post(
        f"/einstellungen/konten/{admin2.id}/passwort",
        data={"csrf_token": csrf(form), "password": NEW_PASSWORD, "password_repeat": "anders"},
    )
    assert mismatch.status_code == 422
    assert "Die Passwörter stimmen nicht überein." in mismatch.text
    response = web.client.post(
        f"/einstellungen/konten/{admin2.id}/passwort",
        data={"csrf_token": csrf(form), "password": NEW_PASSWORD, "password_repeat": NEW_PASSWORD},
    )
    assert response.status_code == 303
    assert "Konto „admin2“ wieder aktiviert" in web.client.get(response.headers["location"]).text
    log_in(other_client(web), "admin2", NEW_PASSWORD)


async def test_an_unknown_account_is_not_found(web: Web) -> None:
    log_in(web.client)
    token = csrf(web.client.get("/einstellungen"))
    assert web.client.get(f"/einstellungen/konten/{UNKNOWN_ID}/passwort").status_code == 404
    for path in (
        f"/einstellungen/konten/{UNKNOWN_ID}/passwort",
        f"/einstellungen/konten/{UNKNOWN_ID}/deaktivieren",
        "/einstellungen/konten/kein-konto/deaktivieren",
    ):
        response = web.client.post(path, data={"csrf_token": token, "password": NEW_PASSWORD})
        assert response.status_code == 404, path


# --- missing data (J70) -------------------------------------------------------------------------


async def test_a_part_that_fails_shows_a_note_and_the_rest_of_the_page(
    web: Web, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_: Any) -> Any:
        raise RuntimeError("test")

    monkeypatch.setattr(account_admin, "list_accounts", broken)
    log_in(web.client)
    response = web.client.get("/einstellungen")
    assert response.status_code == 200
    assert "Die Benutzerkonten konnten gerade nicht geladen werden." in response.text
    assert "Suche &amp; Filter" in response.text


async def test_a_form_drawn_before_another_change_does_not_write_it_back(web: Web) -> None:
    log_in(web.client)
    stale = page_form(web.client.get("/einstellungen"))
    other = other_client(web)
    log_in(other, "admin2")
    post_form(
        other,
        "/einstellungen",
        replaced(page_form(other.get("/einstellungen")), detour__max_km="80"),
    )

    response = post_form(
        web.client, "/einstellungen", replaced(stale, corridor__max_distance_km="35")
    )

    assert response.status_code == 422
    assert "Inzwischen hat jemand diesen Wert geändert" in response.text
    async with web.world.sessions() as session:
        service = SettingsService(session, web.world.clock)
        assert (await service.require("detour.max_km")).value == 80.0
        assert (await service.require("corridor.max_distance_km")).value == 30
    again = post_form(web.client, "/einstellungen", page_form(response))
    assert again.status_code == 303, "drawn anew, the form saves"
