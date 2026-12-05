"""Overview (dashboard) and offers page of the web app against PostgreSQL (WP 2.4;
mockup "Uebersicht", "Angebote"; ARCHITECTURE 9, 24; SECURITY T3 to T6, 4.12;
RULES.md rules 3 and 13; OPEN_QUESTIONS J65, J70).

The world: seed with T-01 (XX-TS 001) and T-02 (XX-TS 002), T-01 searched with the mock, the
worker's dashboard choice made (bot off), web accounts for the seed admin and a member."""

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
from dispo_assistent.telegram.models import AdminActionRecord
from dispo_assistent.tours.models import Tour
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.web.accounts import create_account
from dispo_assistent.web.app import create_web_app
from dispo_assistent.web.models import WebUser
from dispo_assistent.web.security import SESSION_COOKIE, action_token
from dispo_assistent.worker import offer_views
from dispo_assistent.worker.display import display_pending

from .conftest import ADMIN_TELEGRAM_ID, MEMBER_TELEGRAM_ID, ROOT, TelegramWorld

pytestmark = pytest.mark.integration

OFFERS = ROOT / "fixtures" / "exchange" / "freight-offers"
PASSWORD = "richtig-langes-Passwort-1"
CSRF = re.compile(r'name="csrf_token" value="([0-9a-f]{64})"')
TOKEN = re.compile(
    r'action="/angebote/([0-9a-f-]{36})/entscheidung">\s*'
    r'<input type="hidden" name="csrf_token" value="([0-9a-f]{64})">\s*'
    r'<input type="hidden" name="aktion_token" value="([0-9a-f.]+)">'
)
RELOAD = 'aria-label="Erneut laden"'
REVIEW = '<span class="status-chip is-review">Prüffall</span>'
WAIT_CARD = re.compile(r'<article class="wait-card rise">.*?</article>', re.DOTALL)
EVIL = "<script>alert(1)</script>"
UNKNOWN_ID = "01a23c14-0000-7000-8000-000000000000"
SHOWN = {"MOCK-0001", "MOCK-0003", "MOCK-0004", "MOCK-0005", "MOCK-0010"}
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


async def candidates(web: Web) -> dict[str, Candidate]:
    async with web.world.sessions() as session:
        rows = await session.execute(
            select(Offer.public_id, Candidate).join(Offer, Offer.id == Candidate.offer_id)
        )
        return {str(public_id): candidate for public_id, candidate in rows.all()}


async def candidate_id(web: Web, public_id: str) -> str:
    return str((await candidates(web))[public_id].id)


async def plates(web: Web) -> dict[str, uuid.UUID]:
    async with web.world.sessions() as session:
        return {v.plate: v.id for v in (await session.scalars(select(Vehicle))).all()}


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


def forms(page: str) -> dict[str, tuple[str, str]]:
    """Decision forms of a page: candidate id -> (csrf token, action token)."""
    return {m[1]: (m[2], m[3]) for m in TOKEN.finditer(page)}


def decide(
    web: Web,
    candidate: str,
    form: tuple[str, str],
    choice: str = "uebernehmen",
    back: str = "uebersicht",
    **extra: str,
) -> httpx2.Response:
    csrf, token = form
    return web.client.post(
        f"/angebote/{candidate}/entscheidung",
        data={
            "csrf_token": csrf,
            "aktion_token": token,
            "entscheidung": choice,
            "zurueck": back,
            **extra,
        },
    )


def offer_row(page: str, candidate: str) -> str:
    """The row of a candidate in the list of the offers page."""
    found = re.search(rf'id="angebot-{candidate}".*?</a>', page, re.DOTALL)
    assert found is not None
    return found[0]


async def set_offer(web: Web, public_id: str, **values: Any) -> None:
    async with web.world.sessions() as session, session.begin():
        await session.execute(update(Offer).where(Offer.public_id == public_id).values(**values))


# --- without a session -------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/", "/angebote", "/angebote?status=neu&fahrzeug=x"])
async def test_every_page_without_session_redirects_to_sign_in(web: Web, path: str) -> None:
    response = web.client.get(path)
    assert (response.status_code, response.headers["location"]) == (303, "/anmelden")


async def test_a_decision_without_session_redirects_and_changes_nothing(web: Web) -> None:
    target = await candidate_id(web, "MOCK-0001")

    response = decide(web, target, ("0" * 64, "x"))

    assert (response.status_code, response.headers["location"]) == (303, "/anmelden")
    assert (await candidates(web))["MOCK-0001"].status == "GEMELDET"
    assert await actions(web) == []


# --- rights ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/", "/angebote"])
async def test_a_person_without_the_right_cannot_open_the_page(web: Web, path: str) -> None:
    log_in(web, "mitglied")

    response = web.client.get(path)

    assert response.status_code == 403
    assert "Nicht berechtigt" in response.text
    assert "MOCK-0001" not in response.text
    (event,) = await events(web, "ACTION_DENIED")
    assert (event.actor_type, event.details["page"]) == ("WEB", path)
    assert event.details["actions"] == ["UEBERNEHMEN", "ABLEHNEN"]
    assert await actions(web) == []


async def test_a_person_without_the_right_cannot_decide(web: Web) -> None:
    log_in(web, "mitglied")
    target = await candidate_id(web, "MOCK-0001")
    secret = web.client.cookies.get(SESSION_COOKIE)
    assert secret is not None
    csrf = CSRF.search(web.client.get("/").text)
    assert csrf is not None

    response = decide(web, target, (csrf[1], action_token(secret, target)))

    assert response.status_code == 403
    assert "Nicht berechtigt" in response.text
    assert (await candidates(web))["MOCK-0001"].status == "GEMELDET"
    (record,) = await actions(web)
    assert (record.source, record.action, record.result, record.payload) == (
        "WEB",
        "UEBERNEHMEN",
        "DENIED",
        {"reason": "NOT_ALLOWED"},
    )
    denied = [e for e in await events(web, "ACTION_DENIED") if "page" not in e.details]
    assert [(e.actor_type, e.details["action"]) for e in denied] == [("WEB", "UEBERNEHMEN")]


# --- offer texts are text (rule 13, T6) -----------------------------------------------------------


async def test_offer_texts_with_html_appear_as_text(web: Web) -> None:
    await set_offer(
        web,
        "MOCK-0001",
        free_text=EVIL,
        pickup_location={"country": "DE", "postal_code": "44135", "city": "<b>Dortmund</b>"},
    )
    log_in(web)
    target = await candidate_id(web, "MOCK-0001")

    pages = [web.client.get("/"), web.client.get(f"/angebote?angebot={target}")]

    for page in pages:
        assert page.status_code == 200
        assert "<b>Dortmund</b>" not in page.text
        assert "&lt;b&gt;Dortmund&lt;/b&gt;" in page.text
        assert EVIL not in page.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in pages[1].text  # the note of the offer


# --- the overview ---------------------------------------------------------------------------------


async def test_the_overview_shows_tiles_vehicles_and_what_waits(web: Web) -> None:
    log_in(web)

    response = web.client.get("/")

    page = response.text
    assert response.status_code == 200
    assert "Offene Angebote" in page
    assert 'class="kpi-value">5<' in page
    assert "Abdeckung 3 Tage im Voraus" in page
    assert "Fahrzeuge heute" in page
    assert "Hamburg → Köln" in page  # T-01 of XX-TS 001
    assert "Rückfahrt ab" in page
    assert "Warten auf Entscheidung" in page
    assert len(forms(page)) == 5
    assert page.count(">Übernehme ich</button>") == 5
    assert page.count(">Ablehnen</button>") == 5
    assert "Dortmund → Bremen" in page  # MOCK-0001
    assert "Abdeckung je Fahrzeug" in page
    assert "1 von 3 Tagen" in page
    assert "Frachtsuche aktiv" in page
    for later in ("Überschuss", "Annahmequote", "Telegram verbunden", "Beispieldaten"):
        assert later not in page
    assert 'href="/angebote"' in page and 'class="nav-badge"' in page
    assert not re.search(r'(src|href)="(https?:)?//', page)  # nothing from another source


async def test_a_review_case_is_marked_as_such_on_every_page(web: Web) -> None:
    """A Prüffall waits for the dispatcher like a hit (J73), but carries its own mark."""
    async with web.world.sessions() as session, session.begin():
        await session.execute(update(Candidate).values(outcome="TREFFER"))
    review = await candidate_id(web, "MOCK-0001")
    hit = await candidate_id(web, "MOCK-0003")
    async with web.world.sessions() as session, session.begin():
        await session.execute(
            update(Candidate).where(Candidate.id == uuid.UUID(review)).values(outcome="PRUEFFALL")
        )
        t01 = await session.scalar(select(Tour.id).where(Tour.source_ref == "SEED:T-01"))
    log_in(web)

    overview = web.client.get("/").text
    detail = web.client.get(f"/angebote?angebot={review}").text
    other = web.client.get(f"/angebote?angebot={hit}").text
    tour_page = web.client.get(f"/touren?tour={t01}").text

    marked = [card for card in WAIT_CARD.findall(overview) if REVIEW in card]
    assert len(marked) == 1 and f"/angebote/{review}/entscheidung" in marked[0]
    assert REVIEW in offer_row(detail, review)
    assert REVIEW not in offer_row(detail, hit)
    assert detail.count(REVIEW) == 2  # its row and the detail
    assert other.count(REVIEW) == 1  # only its row in the list
    hits = re.findall(r'<li class="hit">.*?</li>', tour_page, re.DOTALL)
    assert next(h for h in hits if "Dortmund → Bremen" in h).count(" · Prüffall<") == 1
    assert sum(" · Prüffall<" in h for h in hits) == 1


async def test_a_part_of_the_overview_that_fails_shows_a_note_and_a_reload_symbol(
    web: Web, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_in(web)

    async def broken(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("database hiccup")

    monkeypatch.setattr(offer_views, "vehicles_today", broken)
    response = web.client.get("/")

    assert response.status_code == 200
    assert "Die Fahrzeuge konnten gerade nicht geladen werden." in response.text
    assert response.text.count(RELOAD) == 1
    assert len(forms(response.text)) == 5  # the rest still shows


# --- deciding ------------------------------------------------------------------------------------


async def test_taking_over_in_the_overview(web: Web) -> None:
    log_in(web)
    target = await candidate_id(web, "MOCK-0001")

    response = decide(web, target, forms(web.client.get("/").text)[target])

    assert (response.status_code, response.headers["location"]) == (303, "/?art=uebernommen")
    assert (await candidates(web))["MOCK-0001"].status == "UEBERNOMMEN"
    (record,) = await actions(web)
    assert (record.source, record.action, record.result) == ("WEB", "UEBERNEHMEN", "APPLIED")
    assert record.callback_id is not None and record.callback_id.startswith("web:")
    after = web.client.get(response.headers["location"]).text
    assert (
        "Übernommen und vorläufig eingeplant · Bitte das Angebot in der Frachtbörse anfragen"
        in after
    )
    # J44: the order plans this stretch; the other offers of its gap wait no longer (I91).
    assert forms(after) == {}


async def test_a_person_without_telegram_can_decide(web: Web) -> None:
    """J61: a web account without a Telegram ID decides like any admin, in its own name."""
    async with web.world.sessions() as session, session.begin():
        await create_account(
            session,
            web.world.clock,
            username="buero",
            password=PASSWORD,
            display_name="TEST buero",
            role=Role.ADMIN,
        )
        person = await session.scalar(select(WebUser.person_id).where(WebUser.username == "buero"))
    log_in(web, "buero")
    target = await candidate_id(web, "MOCK-0001")

    response = decide(web, target, forms(web.client.get("/").text)[target])

    assert (response.status_code, response.headers["location"]) == (303, "/?art=uebernommen")
    assert (await candidates(web))["MOCK-0001"].status == "UEBERNOMMEN"
    (record,) = await actions(web)
    assert (record.source, record.action, record.result) == ("WEB", "UEBERNEHMEN", "APPLIED")
    assert (record.person_id, record.telegram_user_id) == (person, None)
    (applied,) = await events(web, "ACTION_APPLIED")
    assert (applied.actor_type, applied.actor_id) == ("WEB", person)
    assert "telegram_user_id" not in applied.details
    changed = [
        e for e in await events(web, "CANDIDATE_STATUS_CHANGED") if e.status_after == "UEBERNOMMEN"
    ]
    assert [(e.actor_type, e.actor_id) for e in changed] == [("WEB", person)]


async def test_sending_the_same_form_twice_acts_once(web: Web) -> None:
    log_in(web)
    target = await candidate_id(web, "MOCK-0001")
    form = forms(web.client.get("/").text)[target]

    first = decide(web, target, form)
    second = decide(web, target, form)
    third = decide(web, target, form, "ablehnen")

    assert [r.headers["location"] for r in (first, second, third)] == [
        "/?art=uebernommen",
        "/?art=doppelt",
        "/?art=doppelt",
    ]
    assert (await candidates(web))["MOCK-0001"].status == "UEBERNOMMEN"
    assert [a.result for a in await actions(web)] == ["APPLIED"]
    assert len(await events(web, "ACTION_DUPLICATE")) == 2
    assert "Bereits erledigt" in web.client.get("/?art=doppelt").text


async def test_a_decision_drawn_twice_acts_once(web: Web) -> None:
    log_in(web)
    target = await candidate_id(web, "MOCK-0001")
    first_view = forms(web.client.get("/").text)[target]
    second_view = forms(web.client.get(f"/angebote?angebot={target}").text)[target]
    assert first_view[1] != second_view[1]  # a new token for every drawing

    decide(web, target, first_view)
    late = decide(web, target, second_view, "ablehnen", "angebote")

    assert late.headers["location"] == f"/angebote?angebot={target}&art=nicht-moeglich"
    assert (await candidates(web))["MOCK-0001"].status == "UEBERNOMMEN"
    assert [a.result for a in await actions(web)] == ["APPLIED", "INVALID_STATE"]


@pytest.mark.parametrize("change", ["mac", "nonce", "other-candidate", "empty"])
async def test_a_manipulated_token_is_refused_with_audit(web: Web, change: str) -> None:
    log_in(web)
    target = await candidate_id(web, "MOCK-0001")
    other = await candidate_id(web, "MOCK-0003")
    page_forms = forms(web.client.get("/").text)
    csrf, token = page_forms[target]
    nonce, mac = token.split(".")
    token = {
        "mac": f"{nonce}.{mac[::-1]}",
        "nonce": f"{nonce[::-1]}.{mac}",
        "other-candidate": page_forms[other][1],
        "empty": "",
    }[change]

    response = decide(web, target, (csrf, token))

    assert response.status_code == 403
    assert "Aktion abgelehnt" in response.text
    assert (await candidates(web))["MOCK-0001"].status == "GEMELDET"
    (record,) = await actions(web)
    assert (record.result, record.payload, record.source) == (
        "DENIED",
        {"reason": "INVALID_TOKEN"},
        "WEB",
    )
    (denied,) = await events(web, "ACTION_DENIED")
    assert denied.details["reason"] == "INVALID_TOKEN"


async def test_a_token_of_another_session_is_refused(web: Web) -> None:
    log_in(web)
    target = await candidate_id(web, "MOCK-0001")
    form = forms(web.client.get("/").text)[target]
    web.client.cookies.clear()
    log_in(web)  # a new session of the same person
    csrf = CSRF.search(web.client.get("/").text)
    assert csrf is not None

    response = decide(web, target, (csrf[1], form[1]))

    assert response.status_code == 403
    assert (await candidates(web))["MOCK-0001"].status == "GEMELDET"


@pytest.mark.parametrize(
    "fields",
    [
        {"entscheidung": "buchen"},
        {"zurueck": "https://evil.example/"},
        {"zurueck": ""},
    ],
)
async def test_a_manipulated_form_is_refused(web: Web, fields: dict[str, str]) -> None:
    log_in(web)
    target = await candidate_id(web, "MOCK-0001")
    csrf, token = forms(web.client.get("/").text)[target]
    data = {
        "csrf_token": csrf,
        "aktion_token": token,
        "entscheidung": "uebernehmen",
        "zurueck": "uebersicht",
        **fields,
    }

    response = web.client.post(f"/angebote/{target}/entscheidung", data=data)

    assert response.status_code == 403
    assert (await candidates(web))["MOCK-0001"].status == "GEMELDET"
    assert await actions(web) == []


async def test_a_decision_without_the_csrf_token_is_refused(web: Web) -> None:
    log_in(web)
    target = await candidate_id(web, "MOCK-0001")
    _, token = forms(web.client.get("/").text)[target]

    response = decide(web, target, ("0" * 64, token))

    assert response.status_code == 403
    assert await actions(web) == []


async def test_an_unknown_offer_is_not_found(web: Web) -> None:
    log_in(web)
    secret = web.client.cookies.get(SESSION_COOKIE)
    assert secret is not None
    csrf = CSRF.search(web.client.get("/").text)
    assert csrf is not None

    unknown = decide(web, UNKNOWN_ID, (csrf[1], action_token(secret, UNKNOWN_ID)))
    broken = decide(web, "kein-uuid", (csrf[1], "x"))

    assert [unknown.status_code, broken.status_code] == [404, 404]
    assert "Angebot nicht gefunden" in unknown.text


async def test_a_decision_in_the_overview_acts_like_one_on_the_offers_page(web: Web) -> None:
    """The same form, the same endpoint, the same use case: equal rows and events."""
    log_in(web)
    first = await candidate_id(web, "MOCK-0001")
    second = await candidate_id(web, "MOCK-0003")

    # Both offers lie in the same gap: after a first "Übernehme ich" the second could no longer
    # be decided (J44), so both are rejected here.
    from_overview = decide(web, first, forms(web.client.get("/").text)[first], "ablehnen")
    on_page = web.client.get(f"/angebote?status=neu&angebot={second}").text
    from_offers = decide(
        web, second, forms(on_page)[second], "ablehnen", back="angebote", status="neu"
    )

    # WP 2.6: the questions after "Ablehnen" follow on the overview (J30)
    assert from_overview.headers["location"] == f"/?art=abgelehnt&nachfrage={first}"
    assert from_offers.headers["location"] == (
        f"/angebote?status=neu&angebot={second}&art=abgelehnt"
    )
    found = await candidates(web)
    assert found["MOCK-0001"].status == found["MOCK-0003"].status == "ABGELEHNT"
    records = {str(a.candidate_id): a for a in await actions(web)}

    def shape(record: AdminActionRecord) -> tuple[Any, ...]:
        return (
            record.source,
            record.action,
            record.result,
            record.person_id,
            record.telegram_user_id,
            record.payload,
            (record.callback_id or "")[:4],
        )

    assert shape(records[first]) == shape(records[second])

    async def trail(candidate: str) -> list[tuple[Any, ...]]:
        async with web.world.sessions() as session:
            rows = await session.scalars(
                select(AuditEvent)
                .where(
                    AuditEvent.candidate_id == uuid.UUID(candidate),
                    AuditEvent.event_type.in_(["CANDIDATE_STATUS_CHANGED", "ACTION_APPLIED"]),
                )
                .order_by(AuditEvent.occurred_at, AuditEvent.id)
            )
            return [
                (e.event_type, e.actor_type, e.actor_id, e.status_before, e.status_after)
                for e in rows.all()
                if e.actor_type == "WEB"
            ]

    assert await trail(first) == await trail(second)
    assert len(await trail(first)) == 2


# --- the offers page -------------------------------------------------------------------------


async def test_the_offers_page_lists_filters_and_shows_the_detail(web: Web) -> None:
    log_in(web)
    target = await candidate_id(web, "MOCK-0001")

    response = web.client.get(f"/angebote?angebot={target}")

    page = response.text
    assert response.status_code == 200
    assert page.count('class="offer-row') == 1 + len(SHOWN)  # head and rows
    assert re.search(r">Neu<span class=\"segment-count\">5<", page)
    assert re.search(r">Übernommen<span class=\"segment-count\">0<", page)
    assert "Dortmund → Bremen" in page
    assert "Prüfung" in page and "Kalkulation" in page
    assert "Erlös je km" in page
    assert "Anfahrt ab Köln" in page
    assert 'href="https://mock.exchange.test/freight/MOCK-0001"' in page
    assert 'rel="noopener noreferrer"' in page
    assert len(forms(page)) == 1  # the decision of the selected offer
    assert 'href="/angebote" aria-current="page"' in page
    for later in ("Überschuss</", "Diesel", "Maut"):
        assert later not in page


async def test_a_hit_appears_only_with_the_matching_vehicle(web: Web) -> None:
    log_in(web)
    vehicles = await plates(web)

    own = web.client.get(f"/angebote?fahrzeug={vehicles['XX-TS 001']}").text
    other = web.client.get(f"/angebote?fahrzeug={vehicles['XX-TS 002']}").text

    assert own.count('class="offer-row') == 1 + len(SHOWN)
    assert "Keine Angebote in diesem Filter." in other
    assert "Dortmund → Bremen" not in other
    assert ">XX-TS 002<" not in own.split('class="offer-table"')[1]


async def test_the_status_filter_follows_the_decisions(web: Web) -> None:
    log_in(web)
    target = await candidate_id(web, "MOCK-0003")
    decide(web, target, forms(web.client.get("/").text)[target], "ablehnen")

    rejected = web.client.get("/angebote?status=abgelehnt").text
    new = web.client.get("/angebote?status=neu").text
    wrong = web.client.get("/angebote?status=kaputt&fahrzeug=kaputt")

    assert rejected.count('class="offer-row') == 2
    assert "Abgelehnt</span>" in rejected
    assert new.count('class="offer-row') == len(SHOWN)
    assert wrong.status_code == 200  # an unknown filter shows everything
    assert wrong.text.count('class="offer-row') == 1 + len(SHOWN)


async def test_unknown_values_and_foreign_links_of_an_offer(web: Web) -> None:
    await set_offer(
        web,
        "MOCK-0001",
        price_amount=None,
        price_currency=None,
        deep_link="https://evil.example/freight/MOCK-0001",
    )
    log_in(web)
    target = await candidate_id(web, "MOCK-0001")

    page = web.client.get(f"/angebote?angebot={target}").text

    assert 'title="Preis fehlt im Angebot">unbekannt<' in page
    assert "evil.example" not in page
    assert "In der Frachtbörse öffnen" not in page


async def test_a_part_of_the_offers_page_that_fails_shows_a_note(
    web: Web, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_in(web)

    async def broken(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("database hiccup")

    monkeypatch.setattr(offer_views, "offer_detail", broken)
    response = web.client.get("/angebote")

    assert response.status_code == 200
    assert "Die Angebotsdaten konnten gerade nicht geladen werden." in response.text
    assert RELOAD in response.text
    assert "Dortmund → Bremen" in response.text


async def test_a_taken_over_offer_shows_what_comes_next(web: Web) -> None:
    log_in(web)
    target = await candidate_id(web, "MOCK-0001")
    decide(web, target, forms(web.client.get("/").text)[target])

    page = web.client.get(f"/angebote?status=uebernommen&angebot={target}").text

    assert "Vorläufig eingeplant: Die weitere Planung und Suche geht von diesem Auftrag aus" in page
    assert "Bitte das Angebot in der Frachtbörse anfragen bzw. buchen." in page
    # WP 2.5: the order's own forms; the decision forms of "Neu" are gone.
    assert 'value="in-tour">In Tour übernehmen</button>' in page
    assert 'value="zurueckziehen">Zurückziehen</button>' in page
    assert 'value="uebernehmen"' not in page
    assert "In der Frachtbörse öffnen" in page
