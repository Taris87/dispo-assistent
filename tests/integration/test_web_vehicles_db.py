"""The vehicle page of the web app against PostgreSQL (WP 2.2; mockup "Fahrzeuge";
ARCHITECTURE 24.2, 24.3; RULES.md rules 3, 13; OPEN_QUESTIONS J70)."""

from __future__ import annotations

import re
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from dispo_assistent.audit.models import AuditEvent
from dispo_assistent.core.clock import FixedClock
from dispo_assistent.db.session import session_factory
from dispo_assistent.geo.geonames import parse_geonames
from dispo_assistent.geo.repository import upsert_postal_codes
from dispo_assistent.persons.models import Permission
from dispo_assistent.persons.permissions import seed_permissions
from dispo_assistent.persons.schemas import Role
from dispo_assistent.telegram.models import AdminActionRecord
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.web.accounts import create_account
from dispo_assistent.web.app import create_web_app
from dispo_assistent.worker import vehicles as vehicle_cases

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
PASSWORD = "richtig-langes-Passwort-1"
CSRF = re.compile(r'name="csrf_token" value="([0-9a-f]{64})"')
RELOAD = 'aria-label="Erneut laden"'
UNKNOWN_ID = "01a23c14-0000-7000-8000-000000000000"

VALID = {
    "plate": "XX-TS 007",
    "label": "TEST-07",
    "vehicle_class": "VAN",
    "body_type": "BOX",
    "tzgm_kg": "3500",
    "payload_kg": "1100",
    "loading_meters": "4,2",
    "has_tail_lift": "ja",
    "home_country": "DE",
    "home_postal_code": "50667",
    "countries": "DE",
    "is_active": "on",
}


@dataclass
class Web:
    client: TestClient
    clock: FixedClock
    sessions: async_sessionmaker[AsyncSession]


@pytest.fixture
async def web(
    committed_engine: AsyncEngine, settings_factory: Callable[..., Any], database_url: str
) -> AsyncIterator[Web]:
    clock = FixedClock(datetime(2026, 12, 7, 9, 0, tzinfo=UTC))
    sessions = session_factory(committed_engine)
    async with sessions() as session, session.begin():
        await seed_permissions(session, clock)
        await upsert_postal_codes(
            session,
            parse_geonames(
                (ROOT / "tests/fixtures/postal_codes/DE_sample.txt").read_text("utf-8").splitlines()
            ),
            source="test",
            source_date=date(2026, 12, 1),
        )
        for username, role in (("admin", Role.ADMIN), ("mitglied", Role.MITGLIED)):
            await create_account(
                session,
                clock,
                username=username,
                password=PASSWORD,
                display_name=f"TEST {username}",
                role=role,
            )
    app = create_web_app(settings_factory(database_url=database_url), clock=clock)
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as client:
        yield Web(client=client, clock=clock, sessions=sessions)


def csrf_of(response: httpx2.Response) -> str:
    match = CSRF.search(response.text)
    assert match is not None, response.text
    return match.group(1)


def log_in(web: Web, username: str = "admin") -> None:
    token = csrf_of(web.client.get("/anmelden"))
    response = web.client.post(
        "/anmelden", data={"username": username, "password": PASSWORD, "csrf_token": token}
    )
    assert response.status_code == 303


def post_form(web: Web, path: str, form: dict[str, Any], *, page: str = "/") -> httpx2.Response:
    return web.client.post(path, data={**form, "csrf_token": csrf_of(web.client.get(page))})


def create(web: Web, **changes: Any) -> httpx2.Response:
    return post_form(web, "/fahrzeuge", {**VALID, **changes})


async def vehicles(web: Web) -> list[Vehicle]:
    async with web.sessions() as session:
        return list((await session.scalars(select(Vehicle).order_by(Vehicle.plate))).all())


async def only_vehicle(web: Web) -> Vehicle:
    (vehicle,) = await vehicles(web)
    return vehicle


async def events(web: Web, event_type: str) -> list[AuditEvent]:
    async with web.sessions() as session:
        return list(
            (
                await session.scalars(
                    select(AuditEvent)
                    .where(AuditEvent.event_type == event_type)
                    .order_by(AuditEvent.occurred_at, AuditEvent.id)
                )
            ).all()
        )


async def actions(web: Web) -> list[AdminActionRecord]:
    async with web.sessions() as session:
        return list(
            (
                await session.scalars(
                    select(AdminActionRecord).order_by(
                        AdminActionRecord.received_at, AdminActionRecord.id
                    )
                )
            ).all()
        )


async def allow(web: Web, role: str, action: str) -> None:
    async with web.sessions() as session, session.begin():
        permission = await session.get(Permission, (role, action))
        assert permission is not None
        permission.allowed = True


def card_of(page: str, plate: str) -> str:
    start = rf'<article class="vehicle-card[^"]*" aria-label="Fahrzeug {re.escape(plate)}"'
    match = re.search(rf"{start}.*?</article>", page, re.S)
    assert match is not None, page
    return match.group(0)


# --- without a session -----------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/fahrzeuge", "/fahrzeuge/neu", f"/fahrzeuge/{UNKNOWN_ID}"])
async def test_every_vehicle_page_without_session_redirects_to_sign_in(web: Web, path: str) -> None:
    response = web.client.get(path)
    assert (response.status_code, response.headers["location"]) == (303, "/anmelden")


@pytest.mark.parametrize(
    "path", ["/fahrzeuge", f"/fahrzeuge/{UNKNOWN_ID}", f"/fahrzeuge/{UNKNOWN_ID}/aktiv"]
)
async def test_every_vehicle_form_without_session_redirects_to_sign_in(web: Web, path: str) -> None:
    response = web.client.post(path, data={**VALID, "csrf_token": "0" * 64})
    assert (response.status_code, response.headers["location"]) == (303, "/anmelden")
    assert await vehicles(web) == []


# --- rights ----------------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/fahrzeuge", "/fahrzeuge/neu"])
async def test_a_person_without_the_right_cannot_open_the_page(web: Web, path: str) -> None:
    log_in(web, "mitglied")

    response = web.client.get(path)

    assert response.status_code == 403
    assert "Nicht berechtigt" in response.text
    assert "XX-TS" not in response.text
    (event,) = await events(web, "ACTION_DENIED")
    assert event.actor_type == "WEB"
    assert event.details["page"] == path
    assert await actions(web) == []


async def test_a_person_without_the_right_cannot_create(web: Web) -> None:
    log_in(web, "mitglied")

    response = create(web)

    assert response.status_code == 403
    assert await vehicles(web) == []
    (action,) = await actions(web)
    assert (action.source, action.action, action.result) == ("WEB", "FAHRZEUG_ANLEGEN", "DENIED")
    # the form's CSRF token comes from the overview, which refuses the member as a page (WP 2.4)
    (event,) = [e for e in await events(web, "ACTION_DENIED") if "page" not in e.details]
    assert event.details["action"] == "FAHRZEUG_ANLEGEN"


async def test_a_person_without_the_right_cannot_change_or_switch(web: Web) -> None:
    log_in(web)
    create(web)
    vehicle = await only_vehicle(web)
    web.client.cookies.clear()
    log_in(web, "mitglied")

    changed = post_form(web, f"/fahrzeuge/{vehicle.id}", {**VALID, "payload_kg": ""})
    switched = post_form(web, f"/fahrzeuge/{vehicle.id}/aktiv", {"aktiv": "nein"})

    assert (changed.status_code, switched.status_code) == (403, 403)
    stored = await only_vehicle(web)
    assert (stored.payload_kg, stored.is_active) == (1100, True)
    denied = [a.action for a in await actions(web) if a.result == "DENIED"]
    assert denied == ["FAHRZEUG_AENDERN", "FAHRZEUG_AENDERN"]


async def test_changing_without_creating_shows_the_list_without_the_create_button(
    web: Web,
) -> None:
    await allow(web, "MITGLIED", "FAHRZEUG_AENDERN")
    log_in(web, "mitglied")

    page = web.client.get("/fahrzeuge")
    form = web.client.get("/fahrzeuge/neu")

    assert page.status_code == 200
    assert 'href="/fahrzeuge/neu"' not in page.text
    assert form.status_code == 403


# --- list --------------------------------------------------------------------------------------


async def test_the_navigation_leads_to_the_vehicles(web: Web) -> None:
    log_in(web)
    overview = web.client.get("/").text
    page = web.client.get("/fahrzeuge").text
    assert 'href="/fahrzeuge"' in overview
    assert re.search(r'href="/fahrzeuge"[^>]*aria-current="page"', page)


async def test_an_empty_fleet_says_so(web: Web) -> None:
    log_in(web)
    response = web.client.get("/fahrzeuge")
    assert response.status_code == 200
    assert "Noch keine Fahrzeuge" in response.text
    assert RELOAD not in response.text  # nothing failed (J70)


async def test_unknown_values_show_as_unknown_on_the_card(web: Web) -> None:
    log_in(web)
    create(
        web,
        plate="XX-TS 008",
        tzgm_kg="",
        payload_kg="",
        loading_meters="",
        body_type="",
        home_postal_code="",
        has_tail_lift="",
    )

    card = card_of(web.client.get("/fahrzeuge").text, "XX-TS 008")

    for label in ("Nutzlast", "F.1", "Lademeter", "Standort"):
        assert re.search(rf">{re.escape(label)}</span>\s*<span class=\"unknown\"", card), label
    assert "Aufbau" in card and "Hebebühne" in card  # listed as unknown
    assert RELOAD not in card  # asking again does not fill a value nobody entered


async def test_a_known_vehicle_shows_its_values(web: Web) -> None:
    log_in(web)
    create(web, side_loading="ja", working_days=["1", "2", "3", "4", "5"])

    card = card_of(web.client.get("/fahrzeuge").text, "XX-TS 007")

    for text in (
        "1,1 t",
        "3,5 t",
        "4,2",
        "50667 Köln",
        "Hebebühne",
        "Seitenbeladung",
        "Mo–Fr",
        "Transporter",
        "Koffer",
        "Aktiv",
    ):
        assert text in card, text
    assert 'aria-checked="true"' in card


async def test_the_list_filters_by_vehicle_class(web: Web) -> None:
    log_in(web)
    create(web)
    create(web, plate="XX-TS 008", vehicle_class="TRUCK")

    vans = web.client.get("/fahrzeuge?klasse=VAN").text
    every = web.client.get("/fahrzeuge?klasse=unsinn").text

    assert "XX-TS 007" in vans and "XX-TS 008" not in vans
    assert "XX-TS 007" in every and "XX-TS 008" in every
    assert re.search(r'aria-current="true"[^>]*>\s*Transporter · 1', vans)
    assert re.search(r">\s*Alle · 2", vans)


async def test_names_with_html_appear_as_text(web: Web) -> None:
    log_in(web)
    create(web, label="<script>alert(1)</script>")

    page = web.client.get("/fahrzeuge").text
    form = web.client.get(f"/fahrzeuge/{(await only_vehicle(web)).id}").text

    for html in (page, form):
        assert "<script>alert(1)</script>" not in html
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


async def test_the_pages_load_nothing_from_foreign_sources(web: Web) -> None:
    log_in(web)
    create(web)
    vehicle = await only_vehicle(web)
    for path in ("/fahrzeuge", "/fahrzeuge/neu", f"/fahrzeuge/{vehicle.id}"):
        html = web.client.get(path).text
        assert not re.search(r'(src|href|action)="(https?:)?//', html), path
        assert " style=" not in html, path  # the CSP allows no inline styles


# --- create ----------------------------------------------------------------------------------


async def test_the_create_form_starts_with_germany_and_active(web: Web) -> None:
    log_in(web)
    form = web.client.get("/fahrzeuge/neu").text
    assert 'name="countries"' in form and 'value="DE"' in form
    assert re.search(r'name="is_active"[^>]*checked', form)
    assert 'action="/fahrzeuge"' in form


async def test_create_stores_the_vehicle_and_shows_it(web: Web) -> None:
    log_in(web)

    response = create(web)

    vehicle = await only_vehicle(web)
    assert response.status_code == 303
    assert response.headers["location"] == f"/fahrzeuge?gespeichert={vehicle.id}&art=neu"
    assert (vehicle.plate, vehicle.payload_kg, vehicle.zgg_kg) == ("XX-TS 007", 1100, None)
    assert vehicle.data_sources["payload_kg"]["source"] == "WEB"
    (event,) = await events(web, "VEHICLE_CHANGED")
    assert event.actor_type == "WEB"
    (action,) = await actions(web)
    assert (action.source, action.action, action.result) == ("WEB", "FAHRZEUG_ANLEGEN", "APPLIED")
    page = web.client.get(response.headers["location"]).text
    assert "XX-TS 007 angelegt" in page
    assert 'role="status"' in page


async def test_wrong_input_is_shown_at_its_field_and_nothing_is_stored(web: Web) -> None:
    log_in(web)

    response = create(web, payload_kg="viel", countries="")

    assert response.status_code == 422
    assert "Bitte die markierten Felder prüfen" in response.text
    assert re.search(r'id="payload_kg-error"[^>]*>[^<]*ganze Zahl', response.text)
    assert re.search(r'name="payload_kg"[^>]*aria-invalid="true"', response.text)
    assert re.search(r'id="countries-error"[^>]*>[^<]*mindestens ein Land', response.text)
    assert 'value="XX-TS 007"' in response.text  # what was typed stays
    assert 'value="viel"' in response.text
    assert await vehicles(web) == []
    assert await events(web, "VEHICLE_CHANGED") == []


async def test_a_message_with_typed_html_appears_as_text(web: Web) -> None:
    log_in(web)
    response = create(web, countries="<b>")
    assert response.status_code == 422
    assert "<b>" not in response.text.split('id="countries-error"')[1].split("</p>")[0]
    assert "&lt;B&gt;" in response.text


async def test_a_postal_code_outside_the_table_is_refused(web: Web) -> None:
    log_in(web)
    response = create(web, home_postal_code="12345")
    assert response.status_code == 422
    assert re.search(r'id="home_postal_code-error"[^>]*>[^<]*PLZ-Tabelle', response.text)
    assert await vehicles(web) == []


async def test_a_second_vehicle_with_the_same_plate_is_refused(web: Web) -> None:
    log_in(web)
    create(web)
    response = create(web, plate="xx-ts  007")
    assert response.status_code == 422
    assert "gibt es schon" in response.text
    assert len(await vehicles(web)) == 1


@pytest.mark.parametrize("token", [None, "0" * 64])
async def test_forms_without_a_valid_csrf_token_are_refused(web: Web, token: str | None) -> None:
    log_in(web)
    create(web)
    vehicle = await only_vehicle(web)
    extra = {} if token is None else {"csrf_token": token}

    responses = [
        web.client.post("/fahrzeuge", data={**VALID, "plate": "XX-TS 009", **extra}),
        web.client.post(f"/fahrzeuge/{vehicle.id}", data={**VALID, "payload_kg": "", **extra}),
        web.client.post(f"/fahrzeuge/{vehicle.id}/aktiv", data={"aktiv": "nein", **extra}),
    ]

    assert [r.status_code for r in responses] == [403, 403, 403]
    stored = await only_vehicle(web)
    assert (stored.payload_kg, stored.is_active) == (1100, True)
    assert len(await events(web, "VEHICLE_CHANGED")) == 1


# --- change ----------------------------------------------------------------------------------


async def test_the_edit_form_shows_the_stored_values(web: Web) -> None:
    log_in(web)
    create(web, working_days=["1", "3"], equipment=["STRAPS"])
    vehicle = await only_vehicle(web)

    form = web.client.get(f"/fahrzeuge/{vehicle.id}").text

    assert f'action="/fahrzeuge/{vehicle.id}"' in form
    assert 'value="XX-TS 007"' in form and 'value="1100"' in form and 'value="4,2"' in form
    assert re.search(r'<option value="ja" selected>', form)
    assert re.search(r'name="working_days" value="1"[^>]*checked', form)
    assert not re.search(r'name="working_days" value="2"[^>]*checked', form)
    assert re.search(r'name="equipment" value="STRAPS"[^>]*checked', form)


async def test_a_cleared_field_becomes_null(web: Web) -> None:
    log_in(web)
    create(web)
    vehicle = await only_vehicle(web)

    response = post_form(
        web, f"/fahrzeuge/{vehicle.id}", {**VALID, "payload_kg": "", "has_tail_lift": ""}
    )

    assert response.status_code == 303
    assert response.headers["location"] == f"/fahrzeuge?gespeichert={vehicle.id}&art=gespeichert"
    stored = await only_vehicle(web)
    assert (stored.payload_kg, stored.has_tail_lift) == (None, None)
    changes = (await events(web, "VEHICLE_CHANGED"))[-1].details["changes"]
    assert changes["payload_kg"] == {"before": 1100, "after": None}
    card = card_of(web.client.get("/fahrzeuge").text, "XX-TS 007")
    assert re.search(r'>Nutzlast</span>\s*<span class="unknown"', card)


async def test_saving_without_a_change_says_so(web: Web) -> None:
    log_in(web)
    create(web)
    vehicle = await only_vehicle(web)

    response = post_form(web, f"/fahrzeuge/{vehicle.id}", VALID)

    assert response.headers["location"] == f"/fahrzeuge?gespeichert={vehicle.id}&art=unveraendert"
    assert "XX-TS 007: keine Änderung" in web.client.get(response.headers["location"]).text
    assert len(await events(web, "VEHICLE_CHANGED")) == 1


async def test_wrong_input_on_change_keeps_the_stored_values(web: Web) -> None:
    log_in(web)
    create(web)
    vehicle = await only_vehicle(web)
    response = post_form(web, f"/fahrzeuge/{vehicle.id}", {**VALID, "loading_meters": "4,255"})
    assert response.status_code == 422
    assert "Nachkommastellen" in response.text
    assert f'action="/fahrzeuge/{vehicle.id}"' in response.text
    assert (await only_vehicle(web)).loading_meters is not None


@pytest.mark.parametrize("path", [f"/fahrzeuge/{UNKNOWN_ID}", "/fahrzeuge/kein-schluessel"])
async def test_an_unknown_vehicle_is_not_found(web: Web, path: str) -> None:
    log_in(web)
    page = web.client.get(path)
    changed = post_form(web, path, VALID)
    switched = post_form(web, f"{path}/aktiv", {"aktiv": "nein"})
    assert [page.status_code, changed.status_code, switched.status_code] == [404, 404, 404]
    assert "Fahrzeug nicht gefunden" in page.text


# --- active and inactive ---------------------------------------------------------------------


async def test_switching_a_vehicle_off_and_on(web: Web) -> None:
    log_in(web)
    create(web)
    create(web, plate="XX-TS 008", vehicle_class="TRUCK")
    vehicle = (await vehicles(web))[0]

    off = post_form(
        web, f"/fahrzeuge/{vehicle.id}/aktiv", {"aktiv": "nein", "klasse": "VAN"}, page="/fahrzeuge"
    )

    assert off.status_code == 303
    assert off.headers["location"] == (
        f"/fahrzeuge?klasse=VAN&gespeichert={vehicle.id}&art=deaktiviert"
    )
    assert (await vehicles(web))[0].is_active is False
    page = web.client.get(off.headers["location"]).text
    assert "XX-TS 007 deaktiviert – Suche pausiert" in page
    card = card_of(page, "XX-TS 007")
    assert "Inaktiv · keine Suche" in card
    assert 'aria-checked="false"' in card
    assert "is-inactive" in card

    on = post_form(web, f"/fahrzeuge/{vehicle.id}/aktiv", {"aktiv": "ja", "klasse": "x"})
    assert on.headers["location"] == f"/fahrzeuge?gespeichert={vehicle.id}&art=aktiviert"
    assert "XX-TS 007 aktiviert – Suche läuft wieder" in web.client.get(on.headers["location"]).text
    assert len(await events(web, "VEHICLE_CHANGED")) == 4


async def test_a_switch_with_an_unexpected_value_is_refused(web: Web) -> None:
    log_in(web)
    create(web)
    vehicle = await only_vehicle(web)
    response = post_form(web, f"/fahrzeuge/{vehicle.id}/aktiv", {"aktiv": "vielleicht"})
    assert response.status_code == 403
    assert (await only_vehicle(web)).is_active is True


# --- missing data (J70) ----------------------------------------------------------------------


async def test_a_part_that_fails_shows_a_note_and_the_rest_of_the_page(
    web: Web, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_in(web)
    create(web)

    async def broken(_session: AsyncSession) -> dict[uuid.UUID, int]:
        raise ConnectionError("tours away")

    monkeypatch.setattr(vehicle_cases, "active_tour_counts", broken)
    page = web.client.get("/fahrzeuge")

    assert page.status_code == 200
    assert "Die Haupttouren konnten gerade nicht geladen werden." in page.text
    assert RELOAD in page.text
    card = card_of(page.text, "XX-TS 007")
    assert "Aktiv" in card and "1,1 t" in card  # the vehicles are still there


async def test_a_failing_vehicle_list_keeps_the_page(
    web: Web, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_in(web)

    async def broken(_session: AsyncSession) -> list[Vehicle]:
        raise ConnectionError("vehicles away")

    monkeypatch.setattr(vehicle_cases, "list_vehicles", broken)
    page = web.client.get("/fahrzeuge")

    assert page.status_code == 200
    assert "Die Fahrzeuge konnten gerade nicht geladen werden." in page.text
    assert RELOAD in page.text
    assert "Noch keine Fahrzeuge" not in page.text  # not loaded is not empty


async def test_active_tours_show_on_the_card(web: Web) -> None:
    log_in(web)
    create(web)
    vehicle = await only_vehicle(web)
    async with web.sessions() as session:
        counts = await vehicle_cases.active_tour_counts(session)
        assert counts == {}
        assert await session.scalar(select(func.count()).select_from(Vehicle)) == 1
    card = card_of(web.client.get("/fahrzeuge").text, "XX-TS 007")
    assert "Keine aktive Haupttour" in card
    assert "Aktiv · ohne Haupttour" in card
    assert vehicle.id
