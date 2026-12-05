"""The tour page of the web app against PostgreSQL (WP 2.3; mockup "Touren";
ARCHITECTURE 24.2, 24.3; RULES.md rules 3, 4, 13; OPEN_QUESTIONS J70, E2)."""

from __future__ import annotations

import copy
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
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from dispo_assistent.audit.models import AuditEvent
from dispo_assistent.bootstrap import bootstrap
from dispo_assistent.core.clock import FixedClock
from dispo_assistent.core.logging import get_logger
from dispo_assistent.db.session import session_factory
from dispo_assistent.exchange.mock import MockFreightSearch, load_fixture_offers
from dispo_assistent.exchange.schemas import RawOffer
from dispo_assistent.geo.geonames import parse_geonames
from dispo_assistent.geo.repository import upsert_postal_codes
from dispo_assistent.persons.permissions import seed_permissions
from dispo_assistent.persons.schemas import Role
from dispo_assistent.seed import seed
from dispo_assistent.telegram.models import AdminActionRecord
from dispo_assistent.tours.models import Gap, Tour
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.web.accounts import create_account
from dispo_assistent.web.app import create_web_app
from dispo_assistent.worker import tour_views
from dispo_assistent.worker.loop import process_due_tours
from dispo_assistent.worker.repository import claim_due_tour
from tests.integration.conftest import a1_routing

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
OFFERS = ROOT / "fixtures" / "exchange" / "freight-offers"
PASSWORD = "richtig-langes-Passwort-1"
CSRF = re.compile(r'name="csrf_token" value="([0-9a-f]{64})"')
RELOAD = 'aria-label="Erneut laden"'
UNKNOWN_ID = "01a23c14-0000-7000-8000-000000000000"
D0 = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)  # Monday 10:00 in Berlin, reference day of fixtures
EVIL = "<script>alert(1)</script>"

FORM = {
    "source": "DIALOG",
    "source_ref": "A-4711",
    "pickup_country": "DE",
    "pickup_postal_code": "20095",
    "pickup_city": "",
    "pickup_from": "2026-12-07T06:00",
    "pickup_to": "2026-12-07T08:00",
    "delivery_country": "DE",
    "delivery_postal_code": "50667",
    "delivery_city": "",
    "delivery_from": "2026-12-07T13:00",
    "delivery_to": "2026-12-07T15:00",
    "weight_kg": "900",
    "loading_meters": "3,6",
}


class EvilSearch(MockFreightSearch):
    """The mock whose offer texts and city carry HTML, as a foreign offer might."""

    async def lookup_offer(self, public_id: str) -> RawOffer | None:
        payload = copy.deepcopy(
            next(o for o in load_fixture_offers(OFFERS) if o["id"] == "MOCK-0001")
        )
        payload["id"] = public_id
        payload["freightDescription"] = EVIL
        payload["loadingPlaces"][0]["address"]["city"] = "<b>Dortmund</b>"
        return RawOffer.from_payload(payload, D0)


@dataclass
class Web:
    client: TestClient
    clock: FixedClock
    sessions: async_sessionmaker[AsyncSession]
    vehicles: dict[str, uuid.UUID]


async def _world(engine: AsyncEngine, clock: FixedClock) -> dict[str, uuid.UUID]:
    sessions = session_factory(engine)
    async with sessions() as session, session.begin():
        await upsert_postal_codes(
            session,
            parse_geonames(
                (ROOT / "tests/fixtures/postal_codes/DE_sample.txt").read_text("utf-8").splitlines()
            ),
            source="test",
            source_date=date(2026, 12, 1),
        )
        await bootstrap(session, clock=clock, defaults_path=ROOT / "config" / "defaults.yaml")
        await seed_permissions(session, clock)
        await seed(
            session,
            clock=clock,
            fixtures_dir=ROOT / "fixtures" / "vehicles",
            admin_telegram_id=None,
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
        vehicles = (await session.scalars(select(Vehicle))).all()
        return {vehicle.plate: vehicle.id for vehicle in vehicles}


def _client(
    settings_factory: Callable[..., Any], database_url: str, clock: FixedClock, search: Any
) -> TestClient:
    app = create_web_app(
        settings_factory(database_url=database_url), clock=clock, freight_search=search
    )
    return TestClient(app, base_url="https://testserver", follow_redirects=False)


@pytest.fixture
async def web(
    committed_engine: AsyncEngine, settings_factory: Callable[..., Any], database_url: str
) -> AsyncIterator[Web]:
    clock = FixedClock(D0)
    vehicles = await _world(committed_engine, clock)
    with _client(settings_factory, database_url, clock, MockFreightSearch(clock, OFFERS)) as client:
        yield Web(client, clock, session_factory(committed_engine), vehicles)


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


def post_form(web: Web, path: str, form: dict[str, Any]) -> httpx2.Response:
    return web.client.post(path, data={**form, "csrf_token": csrf_of(web.client.get("/"))})


def create(web: Web, **changes: str) -> httpx2.Response:
    return post_form(
        web, "/touren", {**FORM, "vehicle_id": str(web.vehicles["XX-TS 001"]), **changes}
    )


async def tours(web: Web) -> list[Tour]:
    async with web.sessions() as session:
        return list((await session.scalars(select(Tour).order_by(Tour.created_at))).all())


async def only_tour(web: Web) -> Tour:
    (tour,) = await tours(web)
    return tour


async def gaps(web: Web, tour_id: uuid.UUID) -> list[Gap]:
    async with web.sessions() as session:
        return list(
            (
                await session.scalars(
                    select(Gap).where(Gap.tour_id == tour_id).order_by(Gap.created_at, Gap.id)
                )
            ).all()
        )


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


async def search_now(web: Web) -> None:
    """One worker pass with the mock search and the A1 route of the return Köln -> Hamburg."""
    await process_due_tours(
        web.sessions,
        web.clock,
        freight_search=MockFreightSearch(web.clock, OFFERS),
        routing=a1_routing(),
        max_pages=1,
        log=get_logger("dispo_assistent.worker"),
    )


# --- without a session -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path", ["/touren", "/touren/neu", f"/touren/{UNKNOWN_ID}/aendern", "/touren?alle=1"]
)
async def test_every_tour_page_without_session_redirects_to_sign_in(web: Web, path: str) -> None:
    response = web.client.get(path)
    assert (response.status_code, response.headers["location"]) == (303, "/anmelden")


@pytest.mark.parametrize(
    "path",
    [
        "/touren",
        "/touren/abruf",
        f"/touren/{UNKNOWN_ID}",
        f"/touren/{UNKNOWN_ID}/luecken",
        f"/touren/{UNKNOWN_ID}/stornieren",
    ],
)
async def test_every_tour_form_without_session_redirects_to_sign_in(web: Web, path: str) -> None:
    response = web.client.post(path, data={**FORM, "csrf_token": "0" * 64, "angebot": "MOCK-0001"})
    assert (response.status_code, response.headers["location"]) == (303, "/anmelden")
    assert await tours(web) == []


async def test_a_form_without_the_csrf_token_is_refused(web: Web) -> None:
    log_in(web)
    response = web.client.post(
        "/touren", data={**FORM, "vehicle_id": str(web.vehicles["XX-TS 001"])}
    )
    assert response.status_code == 403
    assert await tours(web) == []


# --- rights --------------------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/touren", "/touren/neu", f"/touren/{UNKNOWN_ID}/aendern"])
async def test_a_person_without_the_right_cannot_open_the_page(web: Web, path: str) -> None:
    log_in(web, "mitglied")

    response = web.client.get(path)

    assert response.status_code == 403
    assert "Nicht berechtigt" in response.text
    (event,) = await events(web, "ACTION_DENIED")
    assert (event.actor_type, event.details["page"]) == ("WEB", path)
    assert await actions(web) == []


async def test_a_person_without_the_right_cannot_create_change_or_cancel(web: Web) -> None:
    log_in(web)
    assert create(web).status_code == 303
    tour = await only_tour(web)
    web.client.cookies.clear()
    log_in(web, "mitglied")

    responses = [
        create(web),
        post_form(web, f"/touren/{tour.id}", {**FORM, "vehicle_id": str(tour.vehicle_id)}),
        post_form(web, f"/touren/{tour.id}/luecken", {"auswahl": "standard"}),
        post_form(web, f"/touren/{tour.id}/stornieren", {}),
        post_form(web, "/touren/abruf", {"angebot": "MOCK-0001"}),
    ]

    assert [r.status_code for r in responses] == [403] * 5
    denied = [a for a in await actions(web) if a.result == "DENIED"]
    assert [a.action for a in denied] == [
        "TOUR_ANLEGEN",
        "TOUR_AENDERN",
        "TOUR_AENDERN",
        "TOUR_STORNIEREN",
        "TOUR_ANLEGEN",
    ]
    assert all(a.source == "WEB" for a in denied)
    # the forms' CSRF tokens come from the overview, which refuses the member as a page (WP 2.4)
    assert len([e for e in await events(web, "ACTION_DENIED") if "page" not in e.details]) == 5
    assert (await only_tour(web)).status == "AKTIV"


# --- creating: offer number with the mock lookup -----------------------------------------------


async def test_the_new_tour_starts_with_the_offer_number(web: Web) -> None:
    log_in(web)

    response = web.client.get("/touren/neu")

    assert response.status_code == 200
    assert 'action="/touren/abruf"' in response.text
    assert "Ohne Angebotsnummer" in response.text


async def test_the_lookup_fills_the_form_and_the_confirmation_creates_the_tour(web: Web) -> None:
    log_in(web)

    checked = post_form(web, "/touren/abruf", {"angebot": " MOCK-0001 "})

    assert checked.status_code == 200
    page = checked.text
    assert "Angebot <strong>MOCK-0001</strong> aus dem Einzelabruf" in page
    assert 'name="source" value="EXCHANGE_LOOKUP"' in page
    assert 'name="source_ref" value="MOCK-0001"' in page
    assert 'name="pickup_postal_code" value="44135"' in page
    assert 'name="pickup_from" value="2026-12-08T08:00"' in page
    assert 'name="delivery_postal_code" value="28195"' in page
    assert 'name="weight_kg" value="800"' in page
    assert await tours(web) == []  # looking up stores nothing

    values = {
        name: value
        for name, value in re.findall(r'name="([a-z_]+)" value="([^"]*)"', page)
        if name != "csrf_token"
    }
    confirmed = post_form(web, "/touren", {**values, "vehicle_id": str(web.vehicles["XX-TS 001"])})

    assert confirmed.status_code == 303
    tour = await only_tour(web)
    assert confirmed.headers["location"] == f"/touren?tour={tour.id}&art=neu"
    assert (tour.source, tour.source_ref, tour.status) == ("EXCHANGE_LOOKUP", "MOCK-0001", "AKTIV")
    assert tour.next_search_at == D0
    (action,) = await actions(web)
    assert (action.source, action.action, action.result) == ("WEB", "TOUR_ANLEGEN", "APPLIED")
    shown = web.client.get(confirmed.headers["location"])
    assert "Haupttour gespeichert · Suche entlang der Route gestartet" in shown.text
    assert "Dortmund → Bremen" in shown.text


async def test_an_unknown_offer_number_says_so(web: Web) -> None:
    log_in(web)

    response = post_form(web, "/touren/abruf", {"angebot": "MOCK-9999"})

    assert response.status_code == 200
    assert "Zu dieser Angebotsnummer gibt es kein Angebot" in response.text
    assert 'value="MOCK-9999"' in response.text


async def test_an_offer_number_that_is_no_number_is_refused(web: Web) -> None:
    log_in(web)

    response = post_form(web, "/touren/abruf", {"angebot": EVIL})

    assert response.status_code == 422
    assert "Bitte eine Angebotsnummer eingeben" in response.text
    assert EVIL not in response.text


async def test_offer_texts_with_html_appear_as_text(
    committed_engine: AsyncEngine, settings_factory: Callable[..., Any], database_url: str
) -> None:
    clock = FixedClock(D0)
    vehicles = await _world(committed_engine, clock)
    with _client(settings_factory, database_url, clock, EvilSearch(clock, OFFERS)) as client:
        web = Web(client, clock, session_factory(committed_engine), vehicles)
        log_in(web)

        response = post_form(web, "/touren/abruf", {"angebot": "MOCK-0001"})

    assert response.status_code == 200
    assert EVIL not in response.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in response.text
    assert "<b>Dortmund</b>" not in response.text
    assert "&lt;b&gt;Dortmund&lt;/b&gt;" in response.text


async def test_without_a_lookup_source_the_page_offers_the_form(
    committed_engine: AsyncEngine, settings_factory: Callable[..., Any], database_url: str
) -> None:
    clock = FixedClock(D0)
    vehicles = await _world(committed_engine, clock)
    with _client(settings_factory, database_url, clock, None) as client:
        web = Web(client, clock, session_factory(committed_engine), vehicles)
        log_in(web)

        response = web.client.get("/touren/neu")
        lookup = post_form(web, "/touren/abruf", {"angebot": "MOCK-0001"})

    assert "Der Einzelabruf ist hier nicht eingerichtet" in response.text
    assert 'name="pickup_postal_code"' in response.text
    assert (lookup.status_code, lookup.headers["location"]) == (303, "/touren/neu?formular=1")


# --- creating: the form as fallback --------------------------------------------------------------


async def test_the_form_creates_a_tour_that_is_searched_right_away(web: Web) -> None:
    log_in(web)
    assert 'name="pickup_postal_code"' in web.client.get("/touren/neu?formular=1").text

    response = create(web)

    assert response.status_code == 303
    tour = await only_tour(web)
    assert (tour.source, tour.source_ref) == ("DIALOG", "A-4711")
    async with web.sessions() as session:
        due = await claim_due_tour(session, D0)
        assert due is not None and due.id == tour.id
    (created,) = await events(web, "TOUR_CREATED")
    assert (created.actor_type, created.details["source"]) == ("WEB", "DIALOG")
    page = web.client.get(response.headers["location"]).text
    assert "Hamburg Altstadt → Köln" in page
    assert "Suche läuft" in page


async def test_wrong_fields_come_back_with_their_messages_and_escaped(web: Web) -> None:
    log_in(web)

    response = create(web, pickup_postal_code="", pickup_city=EVIL, weight_kg="viel")

    assert response.status_code == 422
    assert "Bitte die markierten Felder prüfen." in response.text
    assert "PLZ fehlt." in response.text
    assert "Bitte eine ganze Zahl" in response.text
    assert EVIL not in response.text
    assert "&lt;script&gt;" in response.text
    assert await tours(web) == []


async def test_a_postal_code_outside_the_table_is_refused_at_its_field(web: Web) -> None:
    log_in(web)

    response = create(web, delivery_postal_code="99999")

    assert response.status_code == 422
    assert "Die PLZ 99999 (DE) steht nicht in der PLZ-Tabelle." in response.text


async def test_unknown_times_and_load_show_as_unknown(web: Web) -> None:
    log_in(web)
    create(
        web,
        pickup_from="",
        pickup_to="",
        delivery_from="",
        delivery_to="",
        weight_kg="",
        loading_meters="",
    )
    tour = await only_tour(web)

    page = web.client.get(f"/touren?tour={tour.id}").text

    assert "Zeiten unbekannt" in page
    assert "Zeitfenster unbekannt" in page
    assert "Frei ab unbekannt" in page


# --- the map --------------------------------------------------------------------------------------


async def test_the_map_draws_route_corridor_and_hits_without_foreign_sources(web: Web) -> None:
    log_in(web)
    create(web, pickup_from="2026-12-07T06:00", delivery_to="2026-12-07T15:00")
    tour = await only_tour(web)
    await search_now(web)

    response = web.client.get(f"/touren?tour={tour.id}")

    page = response.text
    assert 'class="tour-map"' in page
    assert re.search(r'class="route-draw" d="M[\d. L]+"', page)  # the routed line
    corridor = re.search(r'stroke-opacity="0.22" stroke-width="([\d.]+)"', page)
    assert corridor is not None and float(corridor.group(1)) > 0
    assert "Suchkorridor 30 km" in page
    assert "max. Umweg 100 km" in page
    async with web.sessions() as session:
        detail = await tour_views.tour_detail(session, web.clock, tour.id)
    assert detail is not None
    pins = len([hit for hit in detail.hits if hit.pickup_point is not None])
    assert pins >= 1
    assert page.count('class="ping"') == pins
    assert "Dortmund → Bremen" in page  # MOCK-0001 on the way back (fixtures/exchange)
    assert 'class="hit-number">1<' in page
    assert not re.search(r'(src|href)="(https?:)?//', page)  # nothing from another source
    assert "https://" not in response.headers["content-security-policy"]


async def test_the_map_names_the_places_has_a_scale_and_can_be_zoomed(web: Web) -> None:
    log_in(web)
    create(web, pickup_from="2026-12-07T06:00", delivery_to="2026-12-07T15:00")
    tour = await only_tour(web)
    await search_now(web)

    page = web.client.get(f"/touren?tour={tour.id}").text

    places = re.findall(r'class="map-place"[^>]*>([^<]+)<', page)
    assert {"Hamburg", "Köln"} <= set(places)  # the stops, and the end of the way back
    assert re.search(r'class="map-scale-text"[^>]*>\d+ km<', page)
    assert re.search(r'data-px-per-km="[\d.]+"', page)
    assert 'class="map-controls" role="group" aria-label="Karte zoomen" hidden' in page
    marks = re.findall(r'class="map-mark" data-x="-?[\d.]+" data-y="-?[\d.]+"', page)
    assert len(marks) >= 3  # stops, pins and names keep their size when zoomed
    assert 'data-stroke="4"' in page  # the route keeps its width on screen


async def test_without_a_route_the_map_says_so_instead_of_a_line(web: Web) -> None:
    log_in(web)
    create(web)

    page = web.client.get("/touren").text

    assert "Route noch nicht berechnet" in page
    assert 'class="route-draw"' not in page


async def test_a_part_that_cannot_be_loaded_shows_a_note_and_a_reload_symbol(
    web: Web, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_in(web)
    create(web)

    async def broken(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("database hiccup")

    monkeypatch.setattr(tour_views, "tour_detail", broken)
    response = web.client.get("/touren")

    assert response.status_code == 200
    assert "Die Tourdaten konnten gerade nicht geladen werden." in response.text
    assert RELOAD in response.text
    assert "Hamburg Altstadt → Köln" in response.text  # the list still shows


async def test_vehicles_without_a_tour_appear_as_dashed_cards(web: Web) -> None:
    log_in(web)
    create(web)

    page = web.client.get("/touren").text

    assert 'aria-label="XX-TS 002 ohne Haupttour"' in page
    assert 'aria-label="XX-TS 001 ohne Haupttour"' not in page
    assert f"/touren/neu?formular=1&amp;fahrzeug={web.vehicles['XX-TS 002']}" in page


# --- changing, gaps, cancelling ----------------------------------------------------------------


async def test_changing_replaces_the_gaps(web: Web) -> None:
    log_in(web)
    create(web)
    tour = await only_tour(web)
    form = web.client.get(f"/touren/{tour.id}/aendern")
    assert form.status_code == 200
    assert 'name="pickup_postal_code" value="20095"' in form.text
    assert 'name="pickup_from" value="2026-12-07T06:00"' in form.text

    response = post_form(
        web,
        f"/touren/{tour.id}",
        {**FORM, "vehicle_id": str(tour.vehicle_id), "delivery_postal_code": "60311"},
    )

    assert (response.status_code, response.headers["location"]) == (
        303,
        f"/touren?tour={tour.id}&art=gespeichert",
    )
    old, new = await gaps(web, tour.id)
    assert (old.status, new.status) == ("ERSETZT", "OFFEN")
    assert new.start_location["postal_code"] == "60311"
    (changed,) = await events(web, "TOUR_CHANGED")
    assert changed.actor_type == "WEB"
    applied = [(a.action, a.source, a.result) for a in await actions(web)]
    assert ("TOUR_AENDERN", "WEB", "APPLIED") in applied


async def test_saving_the_same_values_changes_nothing(web: Web) -> None:
    log_in(web)
    create(web)
    tour = await only_tour(web)

    response = post_form(web, f"/touren/{tour.id}", {**FORM, "vehicle_id": str(tour.vehicle_id)})

    assert response.headers["location"] == f"/touren?tour={tour.id}&art=unveraendert"
    assert await events(web, "TOUR_CHANGED") == []


async def test_the_gap_choice_is_saved_per_tour(web: Web) -> None:
    log_in(web)
    create(web)
    tour = await only_tour(web)

    own = post_form(web, f"/touren/{tour.id}/luecken", {"auswahl": "eigene", "luecke": "ZULADUNG"})
    empty = post_form(web, f"/touren/{tour.id}/luecken", {"auswahl": "eigene"})
    standard = post_form(web, f"/touren/{tour.id}/luecken", {"auswahl": "standard"})

    assert own.headers["location"] == f"/touren?tour={tour.id}&art=luecken"
    assert empty.headers["location"] == f"/touren?tour={tour.id}&luecken=leer"
    assert "Bitte mindestens einen Lückentyp" in web.client.get(empty.headers["location"]).text
    assert standard.headers["location"] == f"/touren?tour={tour.id}&art=luecken"
    assert [g.status for g in await gaps(web, tour.id)] == ["ERSETZT", "OFFEN"]


@pytest.mark.parametrize(
    "form", [{"auswahl": "alle"}, {"auswahl": "eigene", "luecke": "FREIER_TAG"}]
)
async def test_a_manipulated_gap_choice_is_refused(web: Web, form: dict[str, str]) -> None:
    log_in(web)
    create(web)
    tour = await only_tour(web)

    response = post_form(web, f"/touren/{tour.id}/luecken", form)

    assert response.status_code == 403
    assert (await only_tour(web)).gap_types is None


async def test_cancelling_stops_the_search_and_is_audited(web: Web) -> None:
    log_in(web)
    create(web)
    tour = await only_tour(web)

    response = post_form(web, f"/touren/{tour.id}/stornieren", {})

    assert response.headers["location"] == f"/touren?tour={tour.id}&art=storniert&alle=1"
    cancelled = await only_tour(web)
    assert (cancelled.status, cancelled.next_search_at) == ("STORNIERT", None)
    assert [g.status for g in await gaps(web, tour.id)] == ["ERSETZT"]
    async with web.sessions() as session:
        assert await claim_due_tour(session, D0) is None
    (status,) = await events(web, "TOUR_STATUS_CHANGED")
    assert (status.actor_type, status.status_after) == ("WEB", "STORNIERT")
    page = web.client.get(response.headers["location"]).text
    assert "Haupttour storniert · Suche beendet" in page
    assert "Storniert" in page
    assert f'action="/touren/{tour.id}/stornieren"' not in page
    assert "Keine geplante Haupttour" in web.client.get("/touren").text


async def test_a_cancelled_tour_cannot_be_cancelled_again(web: Web) -> None:
    log_in(web)
    create(web)
    tour = await only_tour(web)
    post_form(web, f"/touren/{tour.id}/stornieren", {})

    again = post_form(web, f"/touren/{tour.id}/stornieren", {})

    assert again.status_code == 409
    assert "Nicht mehr möglich" in again.text
    (invalid,) = await events(web, "ACTION_INVALID_STATE")
    assert invalid.details["action"] == "TOUR_STORNIEREN"


async def test_unknown_tours_are_not_found(web: Web) -> None:
    log_in(web)

    edit = web.client.get(f"/touren/{UNKNOWN_ID}/aendern")
    broken = web.client.get("/touren/kein-uuid/aendern")
    cancel = post_form(web, f"/touren/{UNKNOWN_ID}/stornieren", {})

    assert [r.status_code for r in (edit, broken, cancel)] == [404, 404, 404]
    assert "Haupttour nicht gefunden" in edit.text


async def test_the_navigation_links_the_tour_page(web: Web) -> None:
    log_in(web)

    page = web.client.get("/touren").text

    assert 'href="/touren" aria-current="page"' in page
