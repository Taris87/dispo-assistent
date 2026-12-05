"""The questions after "Ablehnen" in the web app (WP 2.6; J30, J75 to J78; ARCHITECTURE 11.2,
24.2): "Ausschließen?" and then the optional reason, in the detail of the offers page and on the
overview. Every new step: without a session to the sign-in, without the right refused with
audit, offer texts with HTML as text (rule for every new page)."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from dispo_assistent.audit.models import AuditEvent
from dispo_assistent.core.logging import get_logger
from dispo_assistent.exchange.mock import MockFreightSearch
from dispo_assistent.matching.models import Candidate, Exclusion, RejectionStat
from dispo_assistent.offers.models import Offer
from dispo_assistent.persons.models import Permission
from dispo_assistent.persons.schemas import Role
from dispo_assistent.telegram.models import AdminActionRecord
from dispo_assistent.web.accounts import create_account
from dispo_assistent.web.app import create_web_app
from dispo_assistent.worker.display import display_pending

from .conftest import ADMIN_TELEGRAM_ID, MEMBER_TELEGRAM_ID, ROOT, TelegramWorld

pytestmark = pytest.mark.integration

OFFERS = ROOT / "fixtures" / "exchange" / "freight-offers"
PASSWORD = "richtig-langes-Passwort-1"
CSRF = re.compile(r'name="csrf_token" value="([0-9a-f]{64})"')
FORM = re.compile(
    r'<form class="decision[^"]*" method="post" action="/angebote/([0-9a-f-]{36})/entscheidung">'
    r'\s*<input type="hidden" name="csrf_token" value="([0-9a-f]{64})">'
    r'\s*<input type="hidden" name="aktion_token" value="([0-9a-f.]+)">(.*?)</form>',
    re.DOTALL,
)
EVIL = "<script>alert(1)</script>"
LOG = get_logger("dispo_assistent.worker")


@dataclass
class Web:
    client: TestClient
    world: TelegramWorld


@dataclass(frozen=True)
class Form:
    candidate: str
    csrf: str
    token: str
    body: str

    @property
    def values(self) -> list[str]:
        """The answers its buttons send."""
        return re.findall(
            r'<button type="submit"[^>]* name="(?:entscheidung|grund)" value="([a-z-]+)"', self.body
        )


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


def forms(page: str) -> list[Form]:
    return [Form(m[1], m[2], m[3], m[4]) for m in FORM.finditer(page)]


def question_form(page: str, candidate: str, title: str) -> Form:
    found = [f for f in forms(page) if f.candidate == candidate and title in f.body]
    assert len(found) == 1, f"no single form {title!r} for {candidate}"
    return found[0]


def send(web: Web, form: Form, back: str, **fields: str) -> httpx2.Response:
    return web.client.post(
        f"/angebote/{form.candidate}/entscheidung",
        data={"csrf_token": form.csrf, "aktion_token": form.token, "zurueck": back, **fields},
    )


def query(response: httpx2.Response) -> dict[str, str]:
    assert response.status_code == 303, response.text
    location = urlsplit(response.headers["location"])
    return {key: values[0] for key, values in parse_qs(location.query).items()}


async def candidate_id(web: Web, public_id: str) -> str:
    async with web.world.sessions() as session:
        found = await session.scalar(
            select(Candidate.id)
            .join(Offer, Offer.id == Candidate.offer_id)
            .where(Offer.public_id == public_id)
        )
    assert found is not None
    return str(found)


async def status(web: Web, target: str) -> str:
    async with web.world.sessions() as session:
        found = await session.scalar(select(Candidate.status).where(Candidate.id == target))
    assert found is not None
    return found


async def rows[T](web: Web, model: type[T]) -> list[T]:
    async with web.world.sessions() as session:
        return list((await session.scalars(select(model))).all())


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


def reject_on_offers_page(web: Web, target: str) -> httpx2.Response:
    page = web.client.get(f"/angebote?angebot={target}").text
    decision = question_form(page, target, "Ablehnen")
    return send(web, decision, "angebote", entscheidung="ablehnen")


# --- on the offers page ---------------------------------------------------------------------------


async def test_the_questions_follow_ablehnen_in_the_detail(web: Web) -> None:
    log_in(web)
    target = await candidate_id(web, "MOCK-0003")

    rejected = reject_on_offers_page(web, target)

    assert query(rejected)["art"] == "abgelehnt"
    assert query(rejected)["angebot"] == target
    page = web.client.get(rejected.headers["location"]).text
    exclusion = question_form(page, target, "Ausschließen?")
    assert exclusion.values == ["nur-tour", "alle", "nein"]
    assert "Nur diese Tour" in exclusion.body and "Alle Fahrzeuge" in exclusion.body

    answered = send(web, exclusion, "angebote", entscheidung="nur-tour")

    assert query(answered)["art"] == "ausgeschlossen-tour"
    page = web.client.get(answered.headers["location"]).text
    assert "Für diese Haupttour ausgeschlossen" in page
    assert "Abgelehnt · Ausgeschlossen: nur diese Tour" in page
    reason = question_form(page, target, "Grund der Ablehnung")
    assert reason.values == ["preis", "zeit", "strecke", "anbieter", "sonstiges", "ohne"]
    assert "Überspringen" in reason.body

    done = send(web, reason, "angebote", entscheidung="grund", grund="preis")

    assert query(done)["art"] == "ablehnung-fertig"
    page = web.client.get(done.headers["location"]).text
    assert "Abgelehnt · Ausgeschlossen: nur diese Tour · Grund: Preis" in page
    assert [f for f in forms(page) if f.candidate == target] == []
    assert await status(web, target) == "ABGELEHNT"
    (exclusion_row,) = await rows(web, Exclusion)
    assert exclusion_row.scope == "TOUR"
    (stat,) = await rows(web, RejectionStat)
    assert (stat.reason, stat.scope) == ("PREIS", "TOUR")
    assert [(r.action, r.result, r.source) for r in await actions(web)] == [
        ("ABLEHNEN", "APPLIED", "WEB"),
        ("AUSSCHLIESSEN_TOUR", "APPLIED", "WEB"),
        ("GRUND", "APPLIED", "WEB"),
    ]


async def test_nein_and_skipping_the_reason(web: Web) -> None:
    log_in(web)
    target = await candidate_id(web, "MOCK-0004")
    page = web.client.get(reject_on_offers_page(web, target).headers["location"]).text

    answered = send(
        web, question_form(page, target, "Ausschließen?"), "angebote", entscheidung="nein"
    )
    page = web.client.get(answered.headers["location"]).text
    assert "Es erscheint hier wieder, wenn sich das Angebot ändert" in page
    record = (await actions(web))[-1]
    assert (record.action, record.result, record.source, str(record.candidate_id)) == (
        "NICHT_AUSSCHLIESSEN",
        "APPLIED",
        "WEB",
        target,
    )
    applied = (await events(web, "ACTION_APPLIED"))[-1]
    assert (applied.actor_type, str(applied.candidate_id)) == ("WEB", target)
    assert (applied.details["action"], applied.details["scope"]) == (
        "NICHT_AUSSCHLIESSEN",
        "KEIN_AUSSCHLUSS",
    )
    skipped = send(
        web,
        question_form(page, target, "Grund der Ablehnung"),
        "angebote",
        entscheidung="grund",
        grund="ohne",
    )

    assert query(skipped)["art"] == "ablehnung-fertig"
    page = web.client.get(skipped.headers["location"]).text
    assert "Ausgeschlossen: nein · Grund: keiner" in page
    assert await rows(web, Exclusion) == []
    (stat,) = await rows(web, RejectionStat)
    assert (stat.reason, stat.scope) == ("OHNE", "KEIN_AUSSCHLUSS")


async def test_an_answer_sent_twice_acts_once(web: Web) -> None:
    log_in(web)
    target = await candidate_id(web, "MOCK-0003")
    page = web.client.get(reject_on_offers_page(web, target).headers["location"]).text
    exclusion = question_form(page, target, "Ausschließen?")

    first = send(web, exclusion, "angebote", entscheidung="alle")
    second = send(web, exclusion, "angebote", entscheidung="nur-tour")

    assert [query(first)["art"], query(second)["art"]] == ["ausgeschlossen-alle", "doppelt"]
    (exclusion_row,) = await rows(web, Exclusion)
    assert exclusion_row.scope == "ALLE"


async def test_a_question_drawn_twice_is_answered_once(web: Web) -> None:
    log_in(web)
    target = await candidate_id(web, "MOCK-0003")
    location = reject_on_offers_page(web, target).headers["location"]
    first = question_form(web.client.get(location).text, target, "Ausschließen?")
    second = question_form(web.client.get(location).text, target, "Ausschließen?")

    send(web, first, "angebote", entscheidung="nein")
    late = send(web, second, "angebote", entscheidung="alle")

    assert query(late)["art"] == "schon-beantwortet"
    assert await rows(web, Exclusion) == []


@pytest.mark.parametrize(
    "fields",
    [
        {"entscheidung": "grund"},  # the reason is missing
        {"entscheidung": "grund", "grund": "laune"},  # a reason the page does not offer
        {"entscheidung": "fahrzeug"},
    ],
)
async def test_a_manipulated_answer_is_refused(web: Web, fields: dict[str, str]) -> None:
    log_in(web)
    target = await candidate_id(web, "MOCK-0003")
    page = web.client.get(reject_on_offers_page(web, target).headers["location"]).text
    exclusion = question_form(page, target, "Ausschließen?")

    response = send(web, exclusion, "angebote", **fields)

    assert response.status_code == 403  # a form the pages do not offer
    assert [r.action for r in await actions(web)] == ["ABLEHNEN"]


# --- on the overview ------------------------------------------------------------------------------


async def test_the_questions_follow_ablehnen_on_the_overview(web: Web) -> None:
    log_in(web)
    target = await candidate_id(web, "MOCK-0005")
    overview = web.client.get("/").text
    decision = question_form(overview, target, "Ablehnen")

    rejected = send(web, decision, "uebersicht", entscheidung="ablehnen")

    assert query(rejected) == {"art": "abgelehnt", "nachfrage": target}
    assert urlsplit(rejected.headers["location"]).path == "/"
    page = web.client.get(rejected.headers["location"]).text
    assert "Nachfrage zur Ablehnung" in page
    answered = send(
        web, question_form(page, target, "Ausschließen?"), "uebersicht", entscheidung="alle"
    )
    assert query(answered) == {"art": "ausgeschlossen-alle", "nachfrage": target}
    page = web.client.get(answered.headers["location"]).text
    done = send(
        web,
        question_form(page, target, "Grund der Ablehnung"),
        "uebersicht",
        entscheidung="grund",
        grund="anbieter",
    )

    assert query(done) == {"art": "ablehnung-fertig"}
    page = web.client.get(done.headers["location"]).text
    assert "Nachfrage zur Ablehnung" not in page
    assert "Ablehnung gespeichert" in page
    (stat,) = await rows(web, RejectionStat)
    assert (stat.reason, stat.scope) == ("ANBIETER", "ALLE")


async def test_the_overview_asks_only_while_a_question_waits(web: Web) -> None:
    log_in(web)
    open_one = await candidate_id(web, "MOCK-0001")

    for asked in (open_one, "kein-angebot", "01a23c14-0000-7000-8000-000000000000"):
        page = web.client.get(f"/?nachfrage={asked}")
        assert page.status_code == 200
        assert "Nachfrage zur Ablehnung" not in page.text


# --- without a session, without the right, offer texts as text ---------------------------------


@pytest.mark.parametrize("choice", ["nur-tour", "alle", "nein", "grund"])
async def test_an_answer_without_session_redirects_and_changes_nothing(
    web: Web, choice: str
) -> None:
    target = await candidate_id(web, "MOCK-0003")

    response = web.client.post(
        f"/angebote/{target}/entscheidung",
        data={
            "csrf_token": "0" * 64,
            "aktion_token": "x",
            "entscheidung": choice,
            "grund": "preis",
            "zurueck": "angebote",
        },
    )

    assert (response.status_code, response.headers["location"]) == (303, "/anmelden")
    assert await actions(web) == []


async def test_the_overview_with_a_question_needs_a_session(web: Web) -> None:
    target = await candidate_id(web, "MOCK-0003")

    response = web.client.get(f"/?nachfrage={target}")

    assert (response.status_code, response.headers["location"]) == (303, "/anmelden")


async def test_an_answer_without_its_right_is_refused_with_audit(web: Web) -> None:
    log_in(web)
    async with web.world.sessions() as session, session.begin():
        await session.execute(
            update(Permission)
            .where(Permission.role == "ADMIN", Permission.action == "AUSSCHLIESSEN_TOUR")
            .values(allowed=False)
        )
    target = await candidate_id(web, "MOCK-0003")
    page = web.client.get(reject_on_offers_page(web, target).headers["location"]).text
    exclusion = question_form(page, target, "Ausschließen?")
    assert exclusion.values == ["alle", "nein"]  # the page offers only what the right allows

    response = send(web, exclusion, "angebote", entscheidung="nur-tour")

    assert response.status_code == 403
    assert "Nicht berechtigt" in response.text
    assert await rows(web, Exclusion) == []
    record = (await actions(web))[-1]
    assert (record.action, record.result, record.source, record.payload) == (
        "AUSSCHLIESSEN_TOUR",
        "DENIED",
        "WEB",
        {"reason": "NOT_ALLOWED"},
    )
    denied = [e for e in await events(web, "ACTION_DENIED") if "page" not in e.details]
    assert [(e.actor_type, e.details["action"]) for e in denied] == [("WEB", "AUSSCHLIESSEN_TOUR")]


async def test_a_member_cannot_open_the_question(web: Web) -> None:
    log_in(web)
    target = await candidate_id(web, "MOCK-0003")
    reject_on_offers_page(web, target)
    web.client.cookies.clear()
    log_in(web, "mitglied")

    response = web.client.get(f"/?nachfrage={target}")

    assert response.status_code == 403
    assert "Ausschließen?" not in response.text
    (event,) = await events(web, "ACTION_DENIED")
    assert event.details["page"] == "/"


async def test_offer_texts_with_html_appear_as_text_with_the_questions(web: Web) -> None:
    async with web.world.sessions() as session, session.begin():
        await session.execute(
            update(Offer)
            .where(Offer.public_id == "MOCK-0003")
            .values(
                free_text=EVIL,
                pickup_location={"country": "DE", "postal_code": "48143", "city": "<b>Münster</b>"},
            )
        )
    log_in(web)
    target = await candidate_id(web, "MOCK-0003")
    reject_on_offers_page(web, target)

    pages = [web.client.get(f"/?nachfrage={target}"), web.client.get(f"/angebote?angebot={target}")]

    for page in pages:
        assert page.status_code == 200
        assert "Ausschließen?" in page.text
        assert "<b>Münster</b>" not in page.text
        assert "&lt;b&gt;Münster&lt;/b&gt;" in page.text
        assert EVIL not in page.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in pages[1].text


async def test_no_question_once_the_offer_content_is_deleted(web: Web) -> None:
    log_in(web)
    target = await candidate_id(web, "MOCK-0003")
    reject_on_offers_page(web, target)
    async with web.world.sessions() as session, session.begin():
        offer_id = await session.scalar(select(Candidate.offer_id).where(Candidate.id == target))
        await session.execute(
            update(Offer)
            .where(Offer.id == offer_id)
            .values(deleted_at=web.world.clock.now(), public_id=None)
        )

    page = web.client.get(f"/angebote?angebot={target}").text

    assert "Ausschließen?" not in page
