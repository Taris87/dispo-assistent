"""Control of the main tour in the web app against PostgreSQL (WP 2.7; J22, J43, J45, J79 to J81;
ARCHITECTURE 9, 10, 24.2, 24.3; SECURITY T3 to T6; RULES.md rule 13).

The world: seed with T-01 (XX-TS 001) and T-02 (XX-TS 002), T-01 searched with the mock and the
dashboard choice made (bot off); web accounts for the seed admin, a second admin and a member."""

from __future__ import annotations

import re
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from dispo_assistent.audit.models import AuditEvent
from dispo_assistent.core.logging import get_logger
from dispo_assistent.exchange.mock import MockFreightSearch
from dispo_assistent.matching.models import Candidate
from dispo_assistent.offers.models import Offer
from dispo_assistent.persons.schemas import Role
from dispo_assistent.settings.service import SettingsService
from dispo_assistent.telegram.models import AdminActionRecord
from dispo_assistent.tours.models import Gap, Tour
from dispo_assistent.web.accounts import create_account
from dispo_assistent.web.app import create_web_app
from dispo_assistent.web.security import SESSION_COOKIE, action_token
from dispo_assistent.worker.display import display_pending
from dispo_assistent.worker.models import Job
from dispo_assistent.worker.search import search_tour

from .conftest import ADMIN_TELEGRAM_ID, MEMBER_TELEGRAM_ID, ROOT, TelegramWorld

pytestmark = pytest.mark.integration

OFFERS = ROOT / "fixtures" / "exchange" / "freight-offers"
PASSWORD = "richtig-langes-Passwort-1"
CSRF = re.compile(r'name="csrf_token" value="([0-9a-f]{64})"')
CONTROL = re.compile(
    r'action="(/touren/[0-9a-f-]{36}/(?:steuerung|luecken/[0-9a-f-]{36}/suche))">\s*'
    r'<input type="hidden" name="csrf_token" value="([0-9a-f]{64})">\s*'
    r'<input type="hidden" name="aktion" value="([a-z-]+)">\s*'
    r'<input type="hidden" name="aktion_token" value="([0-9a-f.]+)">'
)
DECISION = re.compile(
    r'action="/angebote/([0-9a-f-]{36})/entscheidung">\s*'
    r'<input type="hidden" name="csrf_token" value="([0-9a-f]{64})">\s*'
    r'<input type="hidden" name="aktion_token" value="([0-9a-f.]+)">'
)
EVIL = "<script>alert(1)</script>"
UNKNOWN_ID = "01a23c14-0000-7000-8000-000000000000"
LOG = get_logger("dispo_assistent.worker")


@dataclass
class Web:
    client: TestClient
    world: TelegramWorld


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
    await display_pending(world.sessions, world.clock, log=LOG)
    app = create_web_app(
        settings_factory(database_url=database_url),
        clock=world.clock,
        freight_search=MockFreightSearch(world.clock, OFFERS),
    )
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as client:
        yield Web(client, world)


def log_in(web: Web, username: str = "admin") -> None:
    token = CSRF.search(web.client.get("/anmelden").text)
    assert token is not None
    response = web.client.post(
        "/anmelden", data={"username": username, "password": PASSWORD, "csrf_token": token[1]}
    )
    assert response.status_code == 303


async def tour(web: Web, label: str = "T-01") -> Tour:
    async with web.world.sessions() as session:
        found = await session.scalar(select(Tour).where(Tour.source_ref == f"SEED:{label}"))
    assert found is not None
    return found


async def open_gap(web: Web, label: str = "T-01") -> Gap:
    wanted = await tour(web, label)
    async with web.world.sessions() as session:
        found = await session.scalar(
            select(Gap).where(Gap.tour_id == wanted.id, Gap.status == "OFFEN")
        )
    assert found is not None
    return found


async def candidate(web: Web, public_id: str, label: str = "T-01") -> Candidate:
    wanted = await tour(web, label)
    async with web.world.sessions() as session:
        found = await session.scalar(
            select(Candidate)
            .join(Offer, Offer.id == Candidate.offer_id)
            .join(Gap, Gap.id == Candidate.gap_id)
            .where(Offer.public_id == public_id, Gap.tour_id == wanted.id)
        )
    assert found is not None
    return found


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


async def events(web: Web, event_type: str) -> list[AuditEvent]:
    async with web.world.sessions() as session:
        return list(
            (
                await session.scalars(
                    select(AuditEvent)
                    .where(AuditEvent.event_type == event_type)
                    .order_by(AuditEvent.occurred_at, AuditEvent.id)
                )
            ).all()
        )


def controls(page: str) -> dict[str, tuple[str, str, str]]:
    """Control forms of a page: "<path>:<aktion>" -> (path, csrf token, action token)."""
    return {f"{m[1]}:{m[3]}": (m[1], m[2], m[4]) for m in CONTROL.finditer(page)}


def tour_page(web: Web, tour_id: uuid.UUID) -> str:
    response = web.client.get(f"/touren?tour={tour_id}")
    assert response.status_code == 200
    return response.text


def send(web: Web, form: tuple[str, str, str], aktion: str) -> httpx2.Response:
    path, csrf, token = form
    return web.client.post(path, data={"csrf_token": csrf, "aktion": aktion, "aktion_token": token})


def press(web: Web, tour_id: uuid.UUID, aktion: str) -> httpx2.Response:
    """Send the control as the page offers it now."""
    path = f"/touren/{tour_id}/steuerung"
    return send(web, controls(tour_page(web, tour_id))[f"{path}:{aktion}"], aktion)


# --- without a session, without the right (rule 13) ----------------------------------------------


@pytest.mark.parametrize(
    "path",
    [f"/touren/{UNKNOWN_ID}/steuerung", f"/touren/{UNKNOWN_ID}/luecken/{UNKNOWN_ID}/suche"],
)
async def test_a_control_without_session_redirects_and_changes_nothing(web: Web, path: str) -> None:
    response = web.client.post(
        path, data={"csrf_token": "0" * 64, "aktion": "voll", "aktion_token": "x"}
    )

    assert (response.status_code, response.headers["location"]) == (303, "/anmelden")
    assert await actions(web) == []


@pytest.mark.parametrize(("aktion", "on_gap"), [("voll", False), ("abbrechen", True)])
async def test_a_person_without_the_right_cannot_control(
    web: Web, aktion: str, on_gap: bool
) -> None:
    log_in(web, "mitglied")
    t01, gap = await tour(web), await open_gap(web)
    secret = web.client.cookies.get(SESSION_COOKIE)
    assert secret is not None
    csrf = CSRF.search(web.client.get("/").text)  # the refusal page carries the logout form
    assert csrf is not None
    target = gap.id if on_gap else t01.id
    path = f"/touren/{t01.id}/luecken/{gap.id}/suche" if on_gap else f"/touren/{t01.id}/steuerung"

    response = send(web, (path, csrf[1], action_token(secret, f"{target}:{aktion}")), aktion)

    assert response.status_code == 403
    assert "Nicht berechtigt" in response.text
    (record,) = await actions(web)
    assert (record.source, record.result, record.payload) == (
        "WEB",
        "DENIED",
        {"reason": "NOT_ALLOWED"},
    )
    denied = [e for e in await events(web, "ACTION_DENIED") if "page" not in e.details]
    assert [(e.actor_type, e.details["action"]) for e in denied] == [
        ("WEB", "SUCHE_ABBRECHEN" if on_gap else "VOLL")
    ]
    assert (await tour(web)).status == "AKTIV"
    assert (await open_gap(web)).search_stopped_at is None


# --- the tour page offers the controls ----------------------------------------------------------


async def test_the_tour_page_offers_the_controls_of_an_active_tour(web: Web) -> None:
    log_in(web)
    t01, gap = await tour(web), await open_gap(web)

    page = tour_page(web, t01.id)

    found = controls(page)
    assert set(found) == {
        f"/touren/{t01.id}/steuerung:weiter-suchen",
        f"/touren/{t01.id}/steuerung:voll",
        f"/touren/{t01.id}/luecken/{gap.id}/suche:abbrechen",
    }
    assert "Wieder im Takt suchen" not in page
    assert "Mehr anzeigen" not in page  # nothing held back


async def test_voll_and_wieder_im_takt_from_the_tour_page(web: Web) -> None:
    log_in(web)
    t01 = await tour(web)
    page = tour_page(web, t01.id)
    full_form = controls(page)[f"/touren/{t01.id}/steuerung:voll"]

    response = send(web, full_form, "voll")

    assert (response.status_code, response.headers["location"]) == (
        303,
        f"/touren?tour={t01.id}&art=voll",
    )
    assert ((await tour(web)).status, (await tour(web)).next_search_at) == ("VOLL", None)
    page = web.client.get(response.headers["location"]).text
    assert "Als voll gemeldet" in page
    assert "Voll gemeldet: kein Suchlauf im Takt." in page
    assert f"/touren/{t01.id}/steuerung:takt" in controls(page)
    again = send(web, full_form, "voll")  # the same form a second time
    assert again.headers["location"].endswith("art=doppelt")

    resumed = press(web, t01.id, "takt")

    assert resumed.headers["location"].endswith("art=takt")
    assert (await tour(web)).status == "AKTIV"
    assert [(r.action, r.result) for r in await actions(web)] == [
        ("VOLL", "APPLIED"),
        ("TAKT_FORTSETZEN", "APPLIED"),
    ]


async def test_weiter_suchen_from_the_tour_page(web: Web) -> None:
    log_in(web)
    t01 = await tour(web)

    response = press(web, t01.id, "weiter-suchen")

    assert response.headers["location"].endswith("art=weiter-suchen")
    async with web.world.sessions() as session:
        (job,) = (await session.scalars(select(Job).where(Job.job_type == "SUCHLAUF"))).all()
    assert job.payload["tour_id"] == str(t01.id)
    page = web.client.get(response.headers["location"]).text
    assert "Suchlauf angestoßen" in page
    assert re.search(r'<button type="submit" class="btn btn-secondary" disabled>', page)


async def test_the_search_of_a_gap_stops_and_resumes_from_the_tour_page(web: Web) -> None:
    log_in(web)
    t01, gap = await tour(web), await open_gap(web)
    path = f"/touren/{t01.id}/luecken/{gap.id}/suche"

    stopped = send(web, controls(tour_page(web, t01.id))[f"{path}:abbrechen"], "abbrechen")

    assert stopped.headers["location"].endswith("art=abgebrochen")
    assert (await open_gap(web)).search_stopped_at is not None
    page = tour_page(web, t01.id)
    assert "Suche abgebrochen bis zum Endpunkt" in page
    resumed = send(web, controls(page)[f"{path}:fortsetzen"], "fortsetzen")
    assert resumed.headers["location"].endswith("art=fortgesetzt")
    assert (await open_gap(web)).search_stopped_at is None
    assert [(r.action, r.result, r.source) for r in await actions(web)] == [
        ("SUCHE_ABBRECHEN", "APPLIED", "WEB"),
        ("SUCHE_FORTSETZEN", "APPLIED", "WEB"),
    ]
    applied = (await events(web, "ACTION_APPLIED"))[-1]
    assert (applied.actor_type, applied.details["action"]) == ("WEB", "SUCHE_FORTSETZEN")
    assert (applied.gap_id, applied.tour_id) == (gap.id, t01.id)


async def test_a_token_of_another_control_target_or_session_is_refused(web: Web) -> None:
    log_in(web)
    t01, t02 = await tour(web), await tour(web, "T-02")
    path, csrf, token = controls(tour_page(web, t01.id))[f"/touren/{t01.id}/steuerung:voll"]

    other_control = send(web, (path, csrf, token), "weiter-suchen")
    other_tour = send(web, (f"/touren/{t02.id}/steuerung", csrf, token), "voll")
    web.client.cookies.clear()
    log_in(web)  # a new session of the same person
    csrf_now = CSRF.search(web.client.get("/").text)
    assert csrf_now is not None
    other_session = send(web, (path, csrf_now[1], token), "voll")

    for response in (other_control, other_tour, other_session):
        assert response.status_code == 403
        assert "Aktion abgelehnt" in response.text
    assert [r.payload for r in await actions(web)] == [{"reason": "INVALID_TOKEN"}] * 3
    assert {(await tour(web)).status, (await tour(web, "T-02")).status} == {"AKTIV"}


@pytest.mark.parametrize("aktion", ["buchen", "", "abbrechen"])
async def test_a_control_the_page_does_not_offer_is_refused(web: Web, aktion: str) -> None:
    log_in(web)
    t01 = await tour(web)
    _path, csrf, token = controls(tour_page(web, t01.id))[f"/touren/{t01.id}/steuerung:voll"]

    response = send(web, (f"/touren/{t01.id}/steuerung", csrf, token), aktion)

    assert response.status_code == 403
    assert await actions(web) == []


async def test_a_control_without_the_csrf_token_is_refused(web: Web) -> None:
    log_in(web)
    t01 = await tour(web)
    _path, _csrf, token = controls(tour_page(web, t01.id))[f"/touren/{t01.id}/steuerung:voll"]

    response = web.client.post(
        f"/touren/{t01.id}/steuerung", data={"aktion": "voll", "aktion_token": token}
    )

    assert response.status_code == 403
    assert (await tour(web)).status == "AKTIV"


async def test_an_unknown_tour_is_not_found(web: Web) -> None:
    log_in(web)
    csrf = CSRF.search(web.client.get("/").text)
    assert csrf is not None
    secret = web.client.cookies.get(SESSION_COOKIE)
    assert secret is not None

    response = send(
        web,
        (
            f"/touren/{UNKNOWN_ID}/steuerung",
            csrf[1],
            action_token(secret, f"{UNKNOWN_ID}:voll"),
        ),
        "voll",
    )
    broken = send(web, ("/touren/kein-uuid/steuerung", csrf[1], "x"), "voll")

    assert (response.status_code, broken.status_code) == (404, 404)
    assert [r.payload for r in await actions(web)] == [{"reason": "TARGET"}]


# --- „Mehr anzeigen“ (J79) -----------------------------------------------------------------------


async def hold_back(web: Web) -> None:
    """Two hits of T-01 held back (-0004 ranked over -0005), N = 1."""
    async with web.world.sessions() as session, session.begin():
        await SettingsService(session, web.world.clock).set(
            "notify.results_per_run", 1, changed_by=None, comment="test"
        )
        for public_id, rank in (("MOCK-0004", "0.2000"), ("MOCK-0005", "0.1000")):
            await session.execute(
                update(Candidate)
                .where(Candidate.id == (await candidate(web, public_id)).id)
                .values(status="ZURUECKGESTELLT", outcome="TREFFER", rank_score=rank)
            )


async def test_mehr_anzeigen_from_the_tour_page_with_a_hint_on_the_overview(web: Web) -> None:
    await hold_back(web)
    log_in(web)
    t01 = await tour(web)

    overview = web.client.get("/").text
    assert "XX-TS 001: 2 weitere Treffer zurückgestellt" in overview
    assert f'href="/touren?tour={t01.id}"' in overview
    page = tour_page(web, t01.id)
    assert "noch 2 Treffer zurückgestellt" in page

    response = press(web, t01.id, "mehr")

    assert response.headers["location"].endswith("art=mehr")
    assert (await candidate(web, "MOCK-0004")).status == "GEMELDET"
    assert (await candidate(web, "MOCK-0005")).status == "ZURUECKGESTELLT"
    assert "XX-TS 001: 1 weitere Treffer zurückgestellt" in web.client.get("/").text
    shown = DECISION.findall(web.client.get("/").text)
    assert str((await candidate(web, "MOCK-0004")).id) in {m[0] for m in shown}

    press(web, t01.id, "mehr")
    assert "Mehr anzeigen" not in tour_page(web, t01.id)
    assert "weitere Treffer zurückgestellt" not in web.client.get("/").text


# --- Mehrfachtreffer: „vergeben an“ (ARCHITECTURE 9) ----------------------------------------------


async def at_both(web: Web, public_id: str = "MOCK-0003") -> tuple[Candidate, Candidate]:
    world = web.world
    t02 = await tour(web, "T-02")
    async with world.sessions() as session, session.begin():
        locked = await session.get(Tour, t02.id, with_for_update=True)
        assert locked is not None
        await search_tour(
            session,
            world.clock,
            locked,
            freight_search=MockFreightSearch(world.clock, OFFERS),
            routing=world.routing,
            max_pages=5,
            log=LOG,
        )
    there = await candidate(web, public_id, "T-02")
    async with world.sessions() as session, session.begin():
        await session.execute(
            update(Candidate)
            .where(Candidate.id == there.id)
            .values(status="GEMELDET", outcome="PRUEFFALL")
        )
    return await candidate(web, public_id), await candidate(web, public_id, "T-02")


def decide(web: Web, form: tuple[str, str, str], back: str = "uebersicht") -> httpx2.Response:
    target, csrf, token = form
    return web.client.post(
        f"/angebote/{target}/entscheidung",
        data={
            "csrf_token": csrf,
            "aktion_token": token,
            "entscheidung": "uebernehmen",
            "zurueck": back,
        },
    )


async def test_two_sessions_the_second_click_finds_the_offer_given_away(web: Web) -> None:
    """Two dispatchers, each in their own session, see the offer at their vehicle; the first
    takes it, the second click changes nothing and says it is given away."""
    here, there = await at_both(web)
    log_in(web, "admin2")
    second_page = web.client.get("/").text
    second = {m[0]: m for m in DECISION.findall(second_page)}[str(there.id)]
    second_cookies = httpx2.Cookies(web.client.cookies)
    web.client.cookies.clear()
    log_in(web, "admin")
    first = {m[0]: m for m in DECISION.findall(web.client.get("/").text)}[str(here.id)]

    taken = decide(web, first)

    assert taken.headers["location"] == "/?art=uebernommen"
    web.client.cookies = second_cookies
    late = decide(web, second)

    assert late.headers["location"] == "/?art=vergeben"
    assert "an ein anderes Fahrzeug vergeben" in web.client.get(late.headers["location"]).text
    assert (await candidate(web, "MOCK-0003", "T-02")).status == "VERGEBEN"
    assert [(r.action, r.result) for r in await actions(web)] == [
        ("UEBERNEHMEN", "APPLIED"),
        ("UEBERNEHMEN", "INVALID_STATE"),
    ]


async def test_vergeben_an_appears_on_the_offers_and_tour_pages_as_text(web: Web) -> None:
    here, there = await at_both(web)
    async with web.world.sessions() as session, session.begin():
        await session.execute(
            update(Offer)
            .where(Offer.id == here.offer_id)
            .values(
                free_text=EVIL,
                pickup_location={"country": "DE", "postal_code": "44135", "city": "<b>Dort</b>"},
            )
        )
    log_in(web)
    first = {m[0]: m for m in DECISION.findall(web.client.get("/").text)}[str(here.id)]
    assert decide(web, first).status_code == 303

    detail = web.client.get(f"/angebote?angebot={there.id}").text
    t02 = tour_page(web, (await tour(web, "T-02")).id)

    assert "Vergeben an XX-TS 001" in detail
    assert "Vergeben an XX-TS 001" in t02
    for page in (detail, t02):
        assert "<b>Dort</b>" not in page
        assert "&lt;b&gt;Dort&lt;/b&gt;" in page
        assert EVIL not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in detail
    assert f'action="/angebote/{there.id}/entscheidung"' not in detail  # not decidable


async def test_after_a_withdrawal_the_offer_says_so(web: Web) -> None:
    """J80: until the next search finds it, the given-away offer says the order was withdrawn."""
    here, there = await at_both(web)
    log_in(web)
    first = {m[0]: m for m in DECISION.findall(web.client.get("/").text)}[str(here.id)]
    assert decide(web, first).status_code == 303
    detail = web.client.get(f"/angebote?angebot={here.id}").text
    withdraw = re.search(
        r'action="/angebote/' + str(here.id) + r'/entscheidung">\s*'
        r'<input type="hidden" name="csrf_token" value="([0-9a-f]{64})">\s*'
        r'<input type="hidden" name="aktion_token" value="([0-9a-f.]+)">\s*'
        r'(?:(?!</form>).)*?name="entscheidung" value="zurueckziehen">',
        detail,
        re.DOTALL,
    )
    assert withdraw is not None
    response = web.client.post(
        f"/angebote/{here.id}/entscheidung",
        data={
            "csrf_token": withdraw[1],
            "aktion_token": withdraw[2],
            "entscheidung": "zurueckziehen",
            "zurueck": "angebote",
        },
    )
    assert response.status_code == 303

    page = web.client.get(f"/angebote?angebot={there.id}").text

    assert "Vergeben an XX-TS 001 · zurückgezogen" in page
