"""Planning after "Übernehme ich" against PostgreSQL (WP 2.5; J29, J43, J44, J58, J71 to J74;
DATA_MODEL 5.2, 5.3; criterion 12).

The world: seed with T-01 (XX-TS 001, Hamburg -> Köln on D0) searched with the mock, the
dashboard choice made (bot off), web accounts for the seed admin and a member. MOCK-0001 loads
in Dortmund on D1 08:00-12:00 and unloads in Bremen 14:00-18:00 (Berlin)."""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from dispo_assistent.audit.models import AuditEvent
from dispo_assistent.core.clock import FixedClock
from dispo_assistent.core.ids import new_id
from dispo_assistent.core.logging import get_logger
from dispo_assistent.exchange.mock import MockFreightSearch
from dispo_assistent.exchange.schemas import RawOffer
from dispo_assistent.matching.models import Candidate
from dispo_assistent.offers.models import Offer, OfferRawPayload
from dispo_assistent.offers.service import ingest_offer
from dispo_assistent.persons.models import Person
from dispo_assistent.persons.schemas import Role
from dispo_assistent.telegram.models import AdminActionRecord
from dispo_assistent.telegram.schemas import ActionResult
from dispo_assistent.tours.models import Gap, Tour, TourStop
from dispo_assistent.web.accounts import create_account
from dispo_assistent.web.app import create_web_app
from dispo_assistent.worker import offer_actions, repository
from dispo_assistent.worker.decisions import Decision
from dispo_assistent.worker.display import display_pending
from dispo_assistent.worker.retention import delete_expired
from dispo_assistent.worker.search import search_tour

from .conftest import ADMIN_TELEGRAM_ID, MEMBER_TELEGRAM_ID, ROOT, TelegramWorld

pytestmark = pytest.mark.integration

OFFERS = ROOT / "fixtures" / "exchange" / "freight-offers"
PASSWORD = "richtig-langes-Passwort-1"
CSRF = re.compile(r'name="csrf_token" value="([0-9a-f]{64})"')
FORM = re.compile(
    r'action="/angebote/([0-9a-f-]{36})/entscheidung">\s*'
    r'<input type="hidden" name="csrf_token" value="([0-9a-f]{64})">\s*'
    r'<input type="hidden" name="aktion_token" value="([0-9a-f.]+)">'
    r'(?:(?!</form>).)*?name="entscheidung" value="([a-z-]+)"',
    re.DOTALL,
)
LOG = get_logger("dispo_assistent.worker")
GAP_FIELDS = (
    "gap_type",
    "start_location",
    "end_location",
    "earliest_start",
    "latest_end",
    "free_kg",
    "free_ldm",
)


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


def forms(page: str) -> dict[tuple[str, str], tuple[str, str]]:
    """Decision forms of a page: (candidate id, decision) -> (csrf token, action token)."""
    found: dict[tuple[str, str], tuple[str, str]] = {}
    for match in FORM.finditer(page):
        found[(match[1], match[4])] = (match[2], match[3])
    return found


def post(web: Web, candidate: str, choice: str, form: tuple[str, str]) -> httpx2.Response:
    csrf, token = form
    return web.client.post(
        f"/angebote/{candidate}/entscheidung",
        data={
            "csrf_token": csrf,
            "aktion_token": token,
            "entscheidung": choice,
            "zurueck": "angebote",
        },
    )


def act(web: Web, candidate: str, choice: str) -> httpx2.Response:
    """Draw the offer's detail and send its form `choice`."""
    page = web.client.get(f"/angebote?angebot={candidate}").text
    form = forms(page).get((candidate, choice))
    assert form is not None, f"no form {choice} for {candidate}"
    return post(web, candidate, choice, form)


def toast(response: httpx2.Response) -> str:
    assert response.status_code == 303
    location = response.headers["location"]
    found = re.search(r"art=([a-z-]+)", location)
    assert found is not None, location
    return found[1]


async def candidate(web: Web, public_id: str) -> Candidate:
    async with web.world.sessions() as session:
        found = await session.scalar(
            select(Candidate)
            .join(Offer, Offer.id == Candidate.offer_id)
            .where(Offer.public_id == public_id)
            .order_by(Candidate.evaluated_at.desc(), Candidate.id)
        )
        assert found is not None
        return found


async def tour_t01(web: Web) -> Tour:
    async with web.world.sessions() as session:
        tour = await session.scalar(select(Tour).where(Tour.source_ref == "SEED:T-01"))
        assert tour is not None
        return tour


async def gaps(web: Web, status: str | None = None) -> list[Gap]:
    tour = await tour_t01(web)
    async with web.world.sessions() as session:
        statement = select(Gap).where(Gap.tour_id == tour.id)
        if status is not None:
            statement = statement.where(Gap.status == status)
        return list((await session.scalars(statement.order_by(Gap.created_at, Gap.id))).all())


def content(gap: Gap) -> tuple[Any, ...]:
    return tuple(getattr(gap, name) for name in GAP_FIELDS)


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


async def take(web: Web, public_id: str) -> str:
    target = str((await candidate(web, public_id)).id)
    assert toast(act(web, target, "uebernehmen")) == "uebernommen"
    return target


async def show_on(web: Web, gap: Gap, public_id: str) -> str:
    """The offer found again in `gap` and shown, as a search run would leave it."""
    source = await candidate(web, public_id)
    async with web.world.sessions() as session, session.begin():
        shown = Candidate(
            id=new_id(),
            offer_id=source.offer_id,
            gap_id=gap.id,
            vehicle_id=gap.vehicle_id,
            status="GEMELDET",
            outcome="TREFFER",
            reason_codes=[],
            settings_version=source.settings_version,
            offer_content_hash=source.offer_content_hash,
            evaluated_at=web.world.clock.now(),
            engine_version=source.engine_version,
        )
        session.add(shown)
    return str(shown.id)


# --- J44: "Übernehme ich" plans the order provisionally ------------------------------------------


async def test_taking_over_plans_the_order_provisionally(web: Web) -> None:
    log_in(web)
    (before,) = await gaps(web, "OFFEN")

    target = await take(web, "MOCK-0001")

    taken = await candidate(web, "MOCK-0001")
    assert taken.status == "UEBERNOMMEN"
    async with web.world.sessions() as session:
        old = await session.get(Gap, before.id)
        assert old is not None and old.status == "BELEGT"
    (after,) = await gaps(web, "OFFEN")
    # The further search starts at the order's unloading place (Bremen, D1 18:00 + 30 min).
    assert after.start_location["city"] == "Bremen"
    assert after.end_location["city"] == "Hamburg"
    assert after.earliest_start == datetime(2026, 12, 8, 17, 30, tzinfo=UTC)
    assert (after.free_kg, after.free_ldm) == (before.free_kg, before.free_ldm)
    assert (await tour_t01(web)).next_search_at == web.world.clock.now()
    reasons = [e.details.get("reason") for e in await events(web, "GAPS_RECALCULATED")]
    assert "ORDER_TAKEN" in reasons
    record = (await actions(web))[-1]
    assert (record.action, record.result, record.source) == ("UEBERNEHMEN", "APPLIED", "WEB")
    assert str(record.candidate_id) == target


async def test_other_offers_of_the_occupied_gap_can_no_longer_be_decided(web: Web) -> None:
    log_in(web)
    other = str((await candidate(web, "MOCK-0004")).id)
    stale = forms(web.client.get(f"/angebote?angebot={other}").text)[(other, "uebernehmen")]

    await take(web, "MOCK-0001")

    assert toast(post(web, other, "uebernehmen", stale)) == "nicht-moeglich"
    assert (await candidate(web, "MOCK-0004")).status == "GEMELDET"
    assert other not in web.client.get("/").text  # no longer waiting for a decision
    assert other not in web.client.get("/angebote").text
    refused = (await actions(web))[-1]
    assert refused.result == "INVALID_STATE"
    assert refused.payload["gap_status"] == "BELEGT"


# --- J44, J71: withdrawing the last order ---------------------------------------------------


async def test_withdrawing_restores_the_previous_planning_state(web: Web) -> None:
    log_in(web)
    (before,) = await gaps(web, "OFFEN")
    target = await take(web, "MOCK-0001")

    assert toast(act(web, target, "zurueckziehen")) == "zurueckgezogen"

    assert (await candidate(web, "MOCK-0001")).status == "ZURUECKGEZOGEN"
    (restored,) = await gaps(web, "OFFEN")
    assert restored.id != before.id
    assert content(restored) == content(before)
    statuses = {gap.id: gap.status for gap in await gaps(web)}
    assert statuses[before.id] == "ERSETZT"
    assert sorted(statuses.values()) == ["ERSETZT", "ERSETZT", "OFFEN"]
    changed = await events(web, "CANDIDATE_STATUS_CHANGED")
    assert (changed[-1].status_before, changed[-1].status_after, changed[-1].actor_type) == (
        "UEBERNOMMEN",
        "ZURUECKGEZOGEN",
        "WEB",
    )
    record = (await actions(web))[-1]
    assert (record.action, record.result, record.source) == ("ZURUECKZIEHEN", "APPLIED", "WEB")
    page = web.client.get(f"/angebote?angebot={target}").text
    assert "Zurückgezogen" in page
    assert forms(page) == {}


async def test_a_withdrawn_offer_is_deleted_on_its_loading_day_again(web: Web) -> None:
    log_in(web)
    target = await take(web, "MOCK-0001")
    offer_id = (await candidate(web, "MOCK-0001")).offer_id
    async with web.world.sessions() as session:
        assert await repository.is_order(session, offer_id)
    act(web, target, "zurueckziehen")

    after_loading_day = FixedClock(datetime(2026, 12, 9, 0, 0, tzinfo=UTC))
    async with web.world.sessions() as session, session.begin():
        assert not await repository.is_order(session, offer_id)
        await delete_expired(session, after_loading_day, log=LOG)
    async with web.world.sessions() as session:
        offer = await session.get(Offer, offer_id)
        assert offer is not None and offer.deleted_at is not None


async def test_sending_the_same_withdrawal_twice_acts_once(web: Web) -> None:
    log_in(web)
    target = await take(web, "MOCK-0001")
    page = web.client.get(f"/angebote?angebot={target}").text
    form = forms(page)[(target, "zurueckziehen")]

    assert toast(post(web, target, "zurueckziehen", form)) == "zurueckgezogen"
    assert toast(post(web, target, "zurueckziehen", form)) == "doppelt"
    assert len(await gaps(web, "OFFEN")) == 1
    assert [a.result for a in await actions(web) if a.action == "ZURUECKZIEHEN"] == ["APPLIED"]


async def test_only_the_last_order_is_withdrawn_and_only_the_first_confirmed(web: Web) -> None:
    log_in(web)
    first = await take(web, "MOCK-0001")
    (from_bremen,) = await gaps(web, "OFFEN")
    second = await show_on(web, from_bremen, "MOCK-0004")
    assert toast(act(web, second, "uebernehmen")) == "uebernommen"

    first_page = web.client.get(f"/angebote?angebot={first}").text
    second_page = web.client.get(f"/angebote?angebot={second}").text
    assert set(forms(first_page)) == {(first, "in-tour")}
    assert set(forms(second_page)) == {(second, "zurueckziehen")}

    # A form drawn before the second order would ask for the wrong end of the chain.
    admin = await _admin(web)
    early = await offer_actions.decide(
        web.world.sessions,
        web.world.clock,
        admin,
        uuid.UUID(first),
        Decision.ZURUECKZIEHEN,
        "test:early-withdrawal",
    )
    late = await offer_actions.decide(
        web.world.sessions,
        web.world.clock,
        admin,
        uuid.UUID(second),
        Decision.IN_TOUR_UEBERNEHMEN,
        "test:late-confirmation",
    )
    assert (early.result, early.reason) == (ActionResult.INVALID_STATE, "NOT_LAST")
    assert (late.result, late.reason) == (ActionResult.INVALID_STATE, "NOT_FIRST")
    assert toast(act(web, second, "zurueckziehen")) == "zurueckgezogen"
    assert set(forms(web.client.get(f"/angebote?angebot={first}").text)) == {
        (first, "in-tour"),
        (first, "zurueckziehen"),
    }


async def _admin(web: Web) -> uuid.UUID:
    async with web.world.sessions() as session:
        person = await session.scalar(
            select(Person.id).where(Person.telegram_user_id == ADMIN_TELEGRAM_ID)
        )
        assert person is not None
        return person


async def _member(web: Web) -> uuid.UUID:
    async with web.world.sessions() as session:
        person = await session.scalar(
            select(Person.id).where(Person.telegram_user_id == MEMBER_TELEGRAM_ID)
        )
        assert person is not None
        return person


async def test_a_person_without_the_right_cannot_withdraw_or_confirm(web: Web) -> None:
    log_in(web)
    target = await take(web, "MOCK-0001")
    member = await _member(web)

    for decision in (Decision.ZURUECKZIEHEN, Decision.IN_TOUR_UEBERNEHMEN):
        result = await offer_actions.decide(
            web.world.sessions,
            web.world.clock,
            member,
            uuid.UUID(target),
            decision,
            f"test:{decision.value}",
        )
        assert result.result is ActionResult.DENIED

    assert (await candidate(web, "MOCK-0001")).status == "UEBERNOMMEN"
    denied = [a for a in await actions(web) if a.result == "DENIED"]
    assert [a.action for a in denied] == ["ZURUECKZIEHEN", "IN_TOUR_UEBERNEHMEN"]
    assert {str(e.actor_id) for e in await events(web, "ACTION_DENIED")} >= {str(member)}


# --- J29, criterion 12: "In Tour übernehmen" ----------------------------------------------------


async def test_taking_into_the_tour_adds_the_stops_and_derives_the_gaps(web: Web) -> None:
    log_in(web)
    target = await take(web, "MOCK-0001")
    (provisional,) = await gaps(web, "OFFEN")

    assert toast(act(web, target, "in-tour")) == "in-tour"

    assert (await candidate(web, "MOCK-0001")).status == "IN_TOUR"
    tour = await tour_t01(web)
    async with web.world.sessions() as session:
        stops = list(
            (
                await session.scalars(
                    select(TourStop).where(TourStop.tour_id == tour.id).order_by(TourStop.sequence)
                )
            ).all()
        )
    assert [(s.sequence, s.stop_type, s.origin) for s in stops] == [
        (1, "PICKUP", "HAUPTTOUR"),
        (2, "DELIVERY", "HAUPTTOUR"),
        (3, "PICKUP", "ZWISCHENTOUR"),
        (4, "DELIVERY", "ZWISCHENTOUR"),
    ]
    pickup, delivery = stops[2], stops[3]
    assert (str(pickup.candidate_id), str(delivery.candidate_id)) == (target, target)
    assert (pickup.location["city"], delivery.location["city"]) == ("Dortmund", "Bremen")
    assert pickup.point is not None and delivery.point is not None
    assert pickup.window_start == datetime(2026, 12, 8, 7, 0, tzinfo=UTC)
    assert delivery.window_end == datetime(2026, 12, 8, 17, 0, tzinfo=UTC)
    assert pickup.load_change_kg is not None and pickup.load_change_kg > 0
    assert delivery.load_change_kg == -pickup.load_change_kg
    assert tour.route_line is None  # asked again with the new stops at the next search
    # The gaps follow from the new stops: the way back from Bremen, as planned before.
    (after,) = await gaps(web, "OFFEN")
    assert content(after) == content(provisional)
    changed = (await events(web, "TOUR_CHANGED"))[-1]
    assert changed.details == {"stops_added": [3, 4], "origin": "ZWISCHENTOUR"}
    assert str(changed.candidate_id) == target
    record = (await actions(web))[-1]
    assert (record.action, record.result) == ("IN_TOUR_UEBERNEHMEN", "APPLIED")
    page = web.client.get(f"/angebote?angebot={target}").text
    assert "In die Tour übernommen" in page
    assert forms(page) == {}  # an order in the tour is confirmed and cannot be withdrawn
    tour_page = web.client.get(f"/touren?tour={tour.id}").text
    assert "Entladung Bremen · Auftrag" in tour_page


async def test_the_tour_page_shows_a_provisional_order(web: Web) -> None:
    log_in(web)
    await take(web, "MOCK-0001")
    tour = await tour_t01(web)

    page = web.client.get(f"/touren?tour={tour.id}").text

    assert "Beladung Dortmund · Auftrag, vorläufig" in page
    assert "Entladung Bremen · Auftrag, vorläufig" in page
    assert "Standort Bremen · Rückladung gesucht" in page


# --- J58, J72: the order's offer is frozen -------------------------------------------------------


async def _sighting(web: Web, price: float) -> None:
    clock = FixedClock(web.world.clock.now() + timedelta(minutes=30))
    raw = await MockFreightSearch(clock, OFFERS).lookup_offer("MOCK-0001")
    assert raw is not None
    payload = json.loads(json.dumps(raw.payload))
    payload["price"]["amount"] = price
    async with web.world.sessions() as session, session.begin():
        await ingest_offer(
            session,
            clock,
            RawOffer(public_id=raw.public_id, payload=payload, fetched_at=clock.now()),
            source=MockFreightSearch(clock, OFFERS).provider,
            deep_link_hosts=frozenset({"mock.exchange.test"}),
            frozen=repository.is_order,
        )


async def _offer(web: Web) -> tuple[Offer, int]:
    async with web.world.sessions() as session:
        offer = await session.scalar(select(Offer).where(Offer.public_id == "MOCK-0001"))
        assert offer is not None
        raw = len(
            (
                await session.scalars(
                    select(OfferRawPayload.id).where(OfferRawPayload.offer_id == offer.id)
                )
            ).all()
        )
        return offer, raw


async def test_a_later_sighting_does_not_overwrite_the_order(web: Web) -> None:
    log_in(web)
    target = await take(web, "MOCK-0001")
    taken, raw_before = await _offer(web)

    await _sighting(web, 999.0)

    frozen, raw_after = await _offer(web)
    assert (frozen.price_amount, frozen.content_hash) == (taken.price_amount, taken.content_hash)
    assert raw_after == raw_before
    assert frozen.last_seen_at > taken.last_seen_at

    act(web, target, "zurueckziehen")
    await _sighting(web, 999.0)
    thawed, raw_thawed = await _offer(web)
    assert thawed.price_amount == Decimal("999.00")
    assert raw_thawed == raw_before + 1


async def test_a_search_after_the_order_does_not_find_it_again(web: Web) -> None:
    log_in(web)
    await take(web, "MOCK-0001")
    tour = await tour_t01(web)
    async with web.world.sessions() as session, session.begin():
        locked = await session.get(Tour, tour.id, with_for_update=True)
        assert locked is not None
        report = await search_tour(
            session,
            web.world.clock,
            locked,
            freight_search=MockFreightSearch(web.world.clock, OFFERS),
            routing=web.world.routing,
            max_pages=5,
            log=LOG,
        )
    assert report.counts_by_stage["order"] == 1
    offer_id = (await candidate(web, "MOCK-0001")).offer_id
    async with web.world.sessions() as session:
        rows = (
            await session.scalars(select(Candidate).where(Candidate.offer_id == offer_id))
        ).all()
    assert [c.status for c in rows] == ["UEBERNOMMEN"]


# --- J43: return choice -----------------------------------------------------------------------


def choose_return(web: Web, tour: Tour, value: str) -> httpx2.Response:
    page = web.client.get(f"/touren?tour={tour.id}").text
    token = CSRF.search(page)
    assert token is not None
    return web.client.post(
        f"/touren/{tour.id}/rueckfahrt", data={"csrf_token": token[1], "rueckfahrt": value}
    )


async def test_no_order_on_the_way_back_stops_its_search(web: Web) -> None:
    log_in(web)
    tour = await tour_t01(web)
    (before,) = await gaps(web, "OFFEN")

    assert toast(choose_return(web, tour, "kein-auftrag")) == "rueckfahrt"

    assert (await tour_t01(web)).return_choice == "KEIN_AUFTRAG"
    assert await gaps(web, "OFFEN") == []
    record = (await actions(web))[-1]
    assert (record.action, record.result, record.source) == ("RUECKFAHRT_WAEHLEN", "APPLIED", "WEB")
    changed = (await events(web, "TOUR_CHANGED"))[-1]
    assert changed.details == {"changes": {"return_choice": [None, "KEIN_AUFTRAG"]}}

    assert toast(choose_return(web, tour, "offen")) == "rueckfahrt"
    (again,) = await gaps(web, "OFFEN")
    assert content(again) == content(before)
    assert toast(choose_return(web, tour, "offen")) == "unveraendert"


async def test_one_order_on_the_way_back_ends_the_search_after_it(web: Web) -> None:
    log_in(web)
    tour = await tour_t01(web)
    choose_return(web, tour, "ein-auftrag")
    (before,) = await gaps(web, "OFFEN")

    target = await take(web, "MOCK-0001")

    assert await gaps(web, "OFFEN") == []
    act(web, target, "zurueckziehen")
    (again,) = await gaps(web, "OFFEN")
    assert content(again) == content(before)


async def test_the_return_choice_needs_its_right_and_an_offered_value(web: Web) -> None:
    log_in(web)
    tour = await tour_t01(web)
    token = CSRF.search(web.client.get(f"/touren?tour={tour.id}").text)
    assert token is not None

    manipulated = web.client.post(
        f"/touren/{tour.id}/rueckfahrt", data={"csrf_token": token[1], "rueckfahrt": "egal"}
    )
    assert manipulated.status_code == 403
    assert (await tour_t01(web)).return_choice is None

    web.client.cookies.clear()
    log_in(web, "mitglied")
    member_token = CSRF.search(web.client.get("/touren").text)  # the 403 page has the layout
    assert member_token is not None
    denied = web.client.post(
        f"/touren/{tour.id}/rueckfahrt",
        data={"csrf_token": member_token[1], "rueckfahrt": "kein-auftrag"},
    )
    assert denied.status_code == 403
    assert (await tour_t01(web)).return_choice is None
    record = (await actions(web))[-1]
    assert (record.action, record.result) == ("RUECKFAHRT_WAEHLEN", "DENIED")
