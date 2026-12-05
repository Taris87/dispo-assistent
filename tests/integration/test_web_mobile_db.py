"""The phone view of sign-in, overview and offers against PostgreSQL (WP 2.9; J54; ARCHITECTURE
24.4; mockup "Mobil-Anmeldung", "Mobil-Uebersicht", "Mobil-Angebote";
RULES.md rule 13).

One responsive layout for every size (J54): a phone gets the same pages and the same forms as a
PC, and the stylesheet draws the navigation bar at the bottom, the offer cards and the detail as a
sheet from below. These tests show what the phone needs in the HTML and that the forms work from a
phone as they do from a PC. The widths 375, 768 and 1440 px are checked in the browser (report).

The world: seed with T-01 (XX-TS 001) and T-02 (XX-TS 002), T-01 searched with the mock, the
worker's dashboard choice made (bot off), web accounts for the seed admin and a member. Every
request carries the user agent of a phone; the server does not look at it."""

from __future__ import annotations

import re
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qs, urlsplit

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
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.web.accounts import create_account
from dispo_assistent.web.app import create_web_app
from dispo_assistent.web.security import SESSION_COOKIE
from dispo_assistent.worker.display import display_pending

from .conftest import ADMIN_TELEGRAM_ID, MEMBER_TELEGRAM_ID, ROOT, TelegramWorld

pytestmark = pytest.mark.integration

OFFERS = ROOT / "fixtures" / "exchange" / "freight-offers"
PASSWORD = "richtig-langes-Passwort-1"  # gitleaks:allow - invented test value
PHONE = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0 Mobile Safari/537.36"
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
    with TestClient(
        app, base_url="https://testserver", follow_redirects=False, headers={"User-Agent": PHONE}
    ) as client:
        yield Web(client, world)


# --- reading pages like a browser -------------------------------------------------------------


@dataclass
class Form:
    action: str
    method: str
    fields: dict[str, str] = field(default_factory=dict)  # hidden inputs
    buttons: list[tuple[str, str]] = field(default_factory=list)  # named submit buttons
    labels: list[str] = field(default_factory=list)  # text of every button


class _FormReader(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.forms: list[Form] = []
        self._form: Form | None = None
        self._button = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        found = {name: value or "" for name, value in attrs}
        if tag == "form":
            self._form = Form(found.get("action", ""), found.get("method", "get").lower())
            self.forms.append(self._form)
        elif self._form is not None and tag == "input" and found.get("type") == "hidden":
            self._form.fields[found["name"]] = found.get("value", "")
        elif self._form is not None and tag == "button" and found.get("type") == "submit":
            self._button = True
            self._form.labels.append("")
            if "name" in found:
                self._form.buttons.append((found["name"], found.get("value", "")))

    def handle_data(self, data: str) -> None:
        if self._form is not None and self._button:
            self._form.labels[-1] += data.strip()

    def handle_endtag(self, tag: str) -> None:
        if tag == "button":
            self._button = False
        elif tag == "form":
            self._form = None


def forms_of(page: str) -> list[Form]:
    reader = _FormReader()
    reader.feed(page)
    return reader.forms


def decision_forms(page: str, candidate: str) -> list[Form]:
    return [f for f in forms_of(page) if f.action == f"/angebote/{candidate}/entscheidung"]


def submit(web: Web, form: Form, **chosen: str) -> httpx2.Response:
    """Send a form as the browser does: its hidden fields and the pressed button."""
    return web.client.post(form.action, data={**form.fields, **chosen})


def between(page: str, start: str, end: str) -> str:
    """The part of the page from the first `start` up to the next `end`."""
    _, found, rest = page.partition(start)
    assert found, start
    return rest.partition(end)[0]


def hrefs(part: str) -> list[str]:
    return re.findall(r'href="([^"]*)"', part)


def detail_of(page: str) -> str:
    return between(page, '<aside class="card offer-detail', "</aside>")


def log_in(web: Web, username: str = "admin") -> httpx2.Response:
    (form,) = forms_of(web.client.get("/anmelden").text)
    response = submit(web, form, username=username, password=PASSWORD)
    assert response.status_code == 303
    return response


async def candidate_ids(web: Web) -> dict[str, str]:
    async with web.world.sessions() as session:
        rows = await session.execute(
            select(Offer.public_id, Candidate.id).join(Offer, Offer.id == Candidate.offer_id)
        )
        return {str(public_id): str(key) for public_id, key in rows.all()}


async def status_of(web: Web, candidate: str) -> str:
    async with web.world.sessions() as session:
        found = await session.get(Candidate, uuid.UUID(candidate))
        assert found is not None
        return found.status


async def plate_id(web: Web, plate: str) -> str:
    async with web.world.sessions() as session:
        found = await session.scalar(select(Vehicle.id).where(Vehicle.plate == plate))
        return str(found)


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


# --- without a session, without the right ------------------------------------------------------


@pytest.mark.parametrize("path", ["/", "/angebote", f"/angebote?angebot={UNKNOWN_ID}"])
async def test_a_phone_without_session_is_sent_to_sign_in(web: Web, path: str) -> None:
    response = web.client.get(path)

    assert (response.status_code, response.headers["location"]) == (303, "/anmelden")
    assert await actions(web) == []
    assert await events(web, "ACTION_DENIED") == []


@pytest.mark.parametrize("path", ["/", "/angebote"])
async def test_a_person_without_the_right_is_refused_on_a_phone_with_audit(
    web: Web, path: str
) -> None:
    log_in(web, "mitglied")

    response = web.client.get(path)

    assert response.status_code == 403
    assert "Nicht berechtigt" in response.text
    assert "MOCK-0001" not in response.text
    (event,) = await events(web, "ACTION_DENIED")
    assert (event.actor_type, event.details["page"]) == ("WEB", path)


# --- sign-in ("Mobil-Anmeldung") ----------------------------------------------------------


async def test_the_sign_in_page_brings_what_a_phone_needs(web: Web) -> None:
    page = web.client.get("/anmelden").text

    assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in page
    assert "Treffer prüfen und entscheiden – auch unterwegs." in page  # the phone's claim
    assert 'class="login-map-phone"' in page  # the small route drawing of the phone
    assert 'data-toggle-password="pw"' in page  # show the password, 44 px (CSS)
    assert "Angemeldet bleiben" in page
    (form,) = forms_of(page)
    assert (form.action, form.method) == ("/anmelden", "post")
    assert "csrf_token" in form.fields


async def test_signing_in_on_a_phone_opens_the_overview(web: Web) -> None:
    response = log_in(web)

    assert response.headers["location"] == "/"
    page = web.client.get("/")
    assert page.status_code == 200
    assert '<nav class="bottom-nav" aria-label="Navigation">' in page.text


# --- the navigation bar at the bottom ("Mobil-Uebersicht", J54) -----------------------------


@pytest.mark.parametrize(("path", "current"), [("/", "/"), ("/angebote", "/angebote")])
async def test_the_bar_holds_overview_offers_and_more(web: Web, path: str, current: str) -> None:
    log_in(web)

    page = web.client.get(path).text

    bar = between(page, '<nav class="bottom-nav"', "</nav>")
    in_bar, _, more = bar.partition('class="more-sheet"')
    assert hrefs(in_bar) == ["/", "/angebote"]
    assert f'href="{current}" aria-current="page"' in in_bar
    assert 'class="nav-badge"' in in_bar  # the count of open offers at "Angebote"
    assert ">Mehr</span></summary>" in in_bar
    assert "Weitere Bereiche · öffnen die Desktop-Ansicht" in more
    assert hrefs(more) == ["/touren", "/fahrzeuge", "/einstellungen"]
    (sign_out,) = forms_of(more)
    assert (sign_out.action, sign_out.method) == ("/abmelden", "post")
    assert "csrf_token" in sign_out.fields
    assert sign_out.labels == ["Abmelden"]
    name = re.search(r'class="user-name">([^<]+)<', page)  # as in the sidebar of the PC
    assert name is not None
    assert f'<p class="more-user">Angemeldet als {name[1]}</p>' in more


async def test_signing_out_from_the_more_sheet_ends_the_session(web: Web) -> None:
    log_in(web)
    token = web.client.cookies[SESSION_COOKIE]
    more = between(web.client.get("/").text, 'class="more-sheet"', "</nav>")
    (sign_out,) = forms_of(more)

    response = submit(web, sign_out)

    assert (response.status_code, response.headers["location"]) == (303, "/anmelden")
    (event,) = await events(web, "WEB_LOGOUT")
    assert event.actor_type == "WEB"
    web.client.cookies.set(SESSION_COOKIE, token)  # the old cookie is worthless now
    assert web.client.get("/").headers["location"] == "/anmelden"


# --- the overview ("Mobil-Uebersicht") --------------------------------------------------


async def test_the_overview_shows_the_open_decisions_before_the_vehicles(web: Web) -> None:
    log_in(web)

    page = web.client.get("/").text

    main = between(page, '<main class="main">', "</main>")
    head = between(main, '<header class="page-head is-hero">', "</header>")
    assert "Dispo-Assistent" in head  # the brand above the greeting, as on the phone
    order = [
        main.index(title)
        for title in ("Offene Angebote", "Warten auf Entscheidung", "Fahrzeuge heute")
    ]
    assert order == sorted(order)
    assert main.index("Fahrzeuge heute") < main.index("Abdeckung je Fahrzeug")
    assert main.count(">Übernehme ich</button>") == 5


async def test_taking_over_on_the_phone_overview_acts_as_on_the_pc(web: Web) -> None:
    log_in(web)
    target = (await candidate_ids(web))["MOCK-0001"]
    (form,) = decision_forms(web.client.get("/").text, target)
    assert form.buttons == [("entscheidung", "uebernehmen"), ("entscheidung", "ablehnen")]

    response = submit(web, form, entscheidung="uebernehmen")

    assert (response.status_code, response.headers["location"]) == (303, "/?art=uebernommen")
    assert await status_of(web, target) == "UEBERNOMMEN"
    (record,) = await actions(web)
    assert (record.source, record.action, record.result) == ("WEB", "UEBERNEHMEN", "APPLIED")
    after = web.client.get(response.headers["location"]).text
    assert "Übernommen und vorläufig eingeplant" in after


async def test_rejecting_on_the_phone_overview_asks_there_as_on_the_pc(web: Web) -> None:
    log_in(web)
    target = (await candidate_ids(web))["MOCK-0001"]
    (form,) = decision_forms(web.client.get("/").text, target)

    rejected = submit(web, form, entscheidung="ablehnen")

    location = rejected.headers["location"]
    assert parse_qs(urlsplit(location).query) == {"art": ["abgelehnt"], "nachfrage": [target]}
    (question,) = decision_forms(web.client.get(location).text, target)
    assert question.labels == ["Nur diese Tour", "Alle Fahrzeuge", "Nein"]
    answered = submit(web, question, entscheidung="alle")
    assert answered.status_code == 303
    assert await status_of(web, target) == "ABGELEHNT"
    assert [(r.source, r.action, r.result) for r in await actions(web)] == [
        ("WEB", "ABLEHNEN", "APPLIED"),
        ("WEB", "AUSSCHLIESSEN_ALLE", "APPLIED"),
    ]


# --- the offers ("Mobil-Angebote") ------------------------------------------------------


async def test_the_offer_list_brings_its_cards_and_no_sheet_until_one_is_picked(web: Web) -> None:
    log_in(web)
    target = (await candidate_ids(web))["MOCK-0001"]

    page = web.client.get("/angebote").text

    assert f'id="angebot-{target}"' in page  # the way back from the sheet lands here
    row = between(page, f'id="angebot-{target}"', "</a>")
    assert 'class="offer-price-label">Preis<' in row  # labels of the card on a phone
    assert 'class="offer-perkm-label">Erlös je km<' in row
    assert 'class="card offer-detail rise delay-2"' in page  # beside the list on a PC
    assert "is-picked" not in page
    assert "sheet-backdrop" not in page
    assert "sheet-close" not in page


async def test_a_picked_offer_opens_as_a_sheet_with_a_way_back_to_the_same_list(
    web: Web,
) -> None:
    log_in(web)
    target = (await candidate_ids(web))["MOCK-0001"]
    vehicle = await plate_id(web, "XX-TS 001")
    back = f"/angebote?status=neu&amp;fahrzeug={vehicle}#angebot-{target}"

    page = web.client.get(f"/angebote?status=neu&fahrzeug={vehicle}&angebot={target}").text

    assert 'class="card offer-detail rise delay-2 is-picked"' in page
    assert f'<a class="sheet-backdrop" href="{back}"' in page
    detail = detail_of(page)
    assert f'<a class="sheet-close" href="{back}" aria-label="Schließen"' in detail
    assert "Dortmund → Bremen" in detail
    (form,) = decision_forms(detail, target)
    assert form.fields["zurueck"] == "angebote"
    assert (form.fields["status"], form.fields["fahrzeug"]) == ("neu", vehicle)


async def test_a_decision_in_the_sheet_comes_back_to_the_sheet_with_the_next_question(
    web: Web,
) -> None:
    log_in(web)
    target = (await candidate_ids(web))["MOCK-0001"]
    vehicle = await plate_id(web, "XX-TS 001")
    page = web.client.get(f"/angebote?status=neu&fahrzeug={vehicle}&angebot={target}").text
    (form,) = decision_forms(detail_of(page), target)

    rejected = submit(web, form, entscheidung="ablehnen")

    location = rejected.headers["location"]
    assert parse_qs(urlsplit(location).query) == {
        "status": ["neu"],
        "fahrzeug": [vehicle],
        "angebot": [target],
        "art": ["abgelehnt"],
    }
    sheet = web.client.get(location).text
    assert 'offer-detail rise delay-2 is-picked"' in sheet
    assert 'class="toast" role="status"' in sheet
    (question,) = decision_forms(detail_of(sheet), target)
    assert question.labels == ["Nur diese Tour", "Alle Fahrzeuge", "Nein"]
    answered = submit(web, question, entscheidung="nur-tour")
    assert "angebot=" + target in answered.headers["location"]
    assert [(r.source, r.action, r.result) for r in await actions(web)] == [
        ("WEB", "ABLEHNEN", "APPLIED"),
        ("WEB", "AUSSCHLIESSEN_TOUR", "APPLIED"),
    ]


async def test_taking_over_in_the_sheet_acts_as_on_the_pc(web: Web) -> None:
    log_in(web)
    target = (await candidate_ids(web))["MOCK-0001"]
    page = web.client.get(f"/angebote?angebot={target}").text
    (form,) = decision_forms(detail_of(page), target)

    response = submit(web, form, entscheidung="uebernehmen")

    assert response.headers["location"] == f"/angebote?angebot={target}&art=uebernommen"
    assert await status_of(web, target) == "UEBERNOMMEN"
    sheet = detail_of(web.client.get(response.headers["location"]).text)
    assert [f.labels for f in decision_forms(sheet, target)] == [
        ["In Tour übernehmen"],
        ["Zurückziehen"],
    ]


async def test_an_offer_that_is_gone_says_so_in_the_sheet(web: Web) -> None:
    log_in(web)

    page = web.client.get(f"/angebote?angebot={UNKNOWN_ID}").text

    detail = detail_of(page)
    assert 'offer-detail rise delay-2 is-picked"' in page
    assert "Angebot nicht gefunden" in detail
    assert 'class="sheet-close" href="/angebote"' in detail


async def test_the_sheet_shows_offer_texts_as_text(web: Web) -> None:
    async with web.world.sessions() as session, session.begin():
        await session.execute(
            update(Offer)
            .where(Offer.public_id == "MOCK-0001")
            .values(
                free_text=EVIL,
                pickup_location={"country": "DE", "postal_code": "44135", "city": "<b>X</b>"},
            )
        )
    log_in(web)
    target = (await candidate_ids(web))["MOCK-0001"]

    detail = detail_of(web.client.get(f"/angebote?angebot={target}").text)

    assert EVIL not in detail and "<b>X</b>" not in detail
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in detail
    assert "&lt;b&gt;X&lt;/b&gt;" in detail


# --- every page of the phone ----------------------------------------------------------------


async def test_every_form_of_the_phone_pages_carries_the_csrf_token(web: Web) -> None:
    sign_in = web.client.get("/anmelden").text
    log_in(web)
    target = (await candidate_ids(web))["MOCK-0001"]
    pages = [sign_in] + [
        web.client.get(path).text for path in ("/", "/angebote", f"/angebote?angebot={target}")
    ]

    for page in pages:
        posting = [form for form in forms_of(page) if form.method == "post"]
        assert posting
        assert all(len(form.fields.get("csrf_token", "")) == 64 for form in posting)
        assert " style=" not in page  # the CSP allows no inline styles
        # Nothing is loaded or sent elsewhere; the deep link to the exchange is only a link.
        assert not re.search(r'(src|action)="(https?:)?//', page)
        assert not re.search(r'<link[^>]*href="(https?:)?//', page)
