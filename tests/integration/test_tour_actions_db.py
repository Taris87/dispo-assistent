"""Main tours from the web app against PostgreSQL (WP 2.3; ARCHITECTURE 5, 6, 10, 24.3;
DATA_MODEL 3.2 to 3.4, 3.12, 5.1, 5.3; RULES.md rules 3, 8).

Both ways to create a tour (offer number with the mock lookup, form as fallback), changing it
(new gaps, the old ones REPLACED), choosing its gaps, cancelling it (the search stops) and the
rights: every action is in `admin_actions` with source WEB and in the audit.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.audit.models import AuditEvent
from dispo_assistent.bootstrap import bootstrap
from dispo_assistent.core.clock import FixedClock
from dispo_assistent.core.ids import new_id
from dispo_assistent.core.logging import get_logger
from dispo_assistent.exchange.mock import MockFreightSearch
from dispo_assistent.geo.geonames import parse_geonames
from dispo_assistent.geo.repository import upsert_postal_codes
from dispo_assistent.persons.models import Person
from dispo_assistent.persons.permissions import seed_permissions
from dispo_assistent.persons.schemas import Role
from dispo_assistent.routing.mock import MockRoutingProvider
from dispo_assistent.search.models import SearchRun
from dispo_assistent.seed import seed
from dispo_assistent.telegram.models import AdminActionRecord
from dispo_assistent.tours.models import Gap, Tour, TourStop
from dispo_assistent.tours.schemas import GapType, PlaceInput, StopInput, TourInput, TourSource
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.worker import tour_actions
from dispo_assistent.worker.repository import claim_due_tour
from dispo_assistent.worker.search import search_tour
from dispo_assistent.worker.web_actions import Outcome

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "tests" / "fixtures" / "postal_codes" / "DE_sample.txt"
OFFERS = ROOT / "fixtures" / "exchange" / "freight-offers"
D0 = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)  # Monday 10:00 in Berlin, reference day of fixtures


async def prepare(session: AsyncSession, clock: FixedClock) -> dict[str, uuid.UUID]:
    """Postal codes, settings, permissions, the two fixture vehicles, an admin and a member."""
    await upsert_postal_codes(
        session,
        parse_geonames(SAMPLE.read_text(encoding="utf-8").splitlines()),
        source="test",
        source_date=date(2026, 12, 1),
    )
    await bootstrap(session, clock=clock, defaults_path=ROOT / "config" / "defaults.yaml")
    await seed_permissions(session, clock)
    await seed(
        session, clock=clock, fixtures_dir=ROOT / "fixtures" / "vehicles", admin_telegram_id=None
    )
    ids: dict[str, uuid.UUID] = {}
    for name, role in (("admin", Role.ADMIN), ("mitglied", Role.MITGLIED)):
        person = Person(
            id=new_id(),
            telegram_user_id=None,
            display_name=f"TEST {name}",
            role=role.value,
            is_active=True,
            created_at=clock.now(),
        )
        session.add(person)
        ids[name] = person.id
    await session.flush()
    for plate in ("XX-TS 001", "XX-TS 002"):
        vehicle = await session.scalar(select(Vehicle).where(Vehicle.plate == plate))
        assert vehicle is not None
        ids[plate] = vehicle.id
    return ids


def place(postal_code: str, city: str | None = None) -> PlaceInput:
    return PlaceInput(country="DE", postal_code=postal_code, city=city)


def tour_input(vehicle_id: uuid.UUID, **changes: Any) -> TourInput:
    values: dict[str, Any] = {
        "vehicle_id": vehicle_id,
        "source": TourSource.DIALOG,
        "source_ref": "A-4711",
        "pickup": StopInput(
            place=place("20095"),
            window_start=D0 + timedelta(hours=-3),
            window_end=D0 + timedelta(hours=-1),
        ),
        "delivery": StopInput(
            place=place("50667"),
            window_start=D0 + timedelta(hours=4),
            window_end=D0 + timedelta(hours=6),
        ),
        "weight_kg": 900,
        "loading_meters": Decimal("3.6"),
    }
    values.update(changes)
    return TourInput(**values)


async def events(session: AsyncSession, event_type: str) -> Sequence[AuditEvent]:
    return (
        await session.scalars(
            select(AuditEvent)
            .where(AuditEvent.event_type == event_type)
            .order_by(AuditEvent.occurred_at, AuditEvent.id)
        )
    ).all()


async def actions(session: AsyncSession) -> Sequence[AdminActionRecord]:
    return (
        await session.scalars(
            select(AdminActionRecord).order_by(AdminActionRecord.received_at, AdminActionRecord.id)
        )
    ).all()


async def gaps_of(session: AsyncSession, tour_id: uuid.UUID) -> Sequence[Gap]:
    return (
        await session.scalars(
            select(Gap).where(Gap.tour_id == tour_id).order_by(Gap.created_at, Gap.id)
        )
    ).all()


async def stops_of(session: AsyncSession, tour_id: uuid.UUID) -> Sequence[TourStop]:
    return (
        await session.scalars(
            select(TourStop).where(TourStop.tour_id == tour_id).order_by(TourStop.sequence)
        )
    ).all()


async def create(
    session: AsyncSession, clock: FixedClock, ids: dict[str, uuid.UUID], **changes: Any
) -> uuid.UUID:
    result = await tour_actions.create(
        session, clock, ids["admin"], tour_input(ids["XX-TS 001"], **changes), {}
    )
    assert result.outcome is Outcome.SAVED, result
    assert result.tour_id is not None
    return result.tour_id


# --- creating ----------------------------------------------------------------------------------


async def test_the_form_creates_an_active_tour_that_is_searched_right_away(
    session: AsyncSession,
) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)

    tour_id = await create(session, clock, ids)

    tour = await session.get(Tour, tour_id)
    assert tour is not None
    assert (tour.status, tour.source, tour.source_ref) == ("AKTIV", "DIALOG", "A-4711")
    assert tour.next_search_at == D0  # the search starts right after the confirmation
    assert tour.created_by == tour.confirmed_by == ids["admin"]
    assert tour.confirmed_at == D0
    assert tour.gap_types is None  # the standard from the settings
    pickup, delivery = await stops_of(session, tour_id)
    assert (pickup.stop_type, pickup.origin, pickup.load_change_kg) == ("PICKUP", "HAUPTTOUR", 900)
    assert pickup.location == {
        "country": "DE",
        "postal_code": "20095",
        "city": "Hamburg Altstadt",  # the place from the postal-code table
        "precision": "POSTAL_CODE",
    }
    assert pickup.point is not None
    assert (delivery.stop_type, delivery.load_change_kg) == ("DELIVERY", -900)
    assert delivery.load_change_ldm == Decimal("-3.60")
    (gap,) = await gaps_of(session, tour_id)
    assert (gap.gap_type, gap.status) == ("RUECKFAHRT", "OFFEN")
    assert gap.earliest_start == D0 + timedelta(hours=6, minutes=30)  # window end + start buffer
    assert await claim_due_tour(session, D0) is not None


async def test_creating_is_audited_with_source_web(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)

    tour_id = await create(session, clock, ids)

    (created,) = await events(session, "TOUR_CREATED")
    assert (created.actor_type, created.actor_id, created.tour_id) == ("WEB", ids["admin"], tour_id)
    assert created.status_after == "AKTIV"
    assert created.details["source"] == "DIALOG"
    assert len(await events(session, "GAPS_RECALCULATED")) == 1
    (action,) = await actions(session)
    assert (action.source, action.action, action.result) == ("WEB", "TOUR_ANLEGEN", "APPLIED")
    assert (action.person_id, action.tour_id, action.vehicle_id) == (
        ids["admin"],
        tour_id,
        ids["XX-TS 001"],
    )
    assert action.telegram_user_id is None


async def test_an_unknown_load_and_unknown_windows_stay_unknown(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)

    tour_id = await create(
        session,
        clock,
        ids,
        weight_kg=None,
        loading_meters=None,
        pickup=StopInput(place=place("20095")),
        delivery=StopInput(place=place("50667")),
    )

    for stop in await stops_of(session, tour_id):
        assert stop.load_change_kg is None
        assert stop.load_change_ldm is None
        assert stop.window_start is stop.window_end is None
    (gap,) = await gaps_of(session, tour_id)
    assert gap.earliest_start is None


async def test_a_city_picks_the_place_of_a_postal_code(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)

    tour_id = await create(
        session, clock, ids, delivery=StopInput(place=place("50667", city="köln"))
    )

    _, delivery = await stops_of(session, tour_id)
    assert delivery.location["city"] == "Köln"


@pytest.mark.parametrize(
    ("changes", "field", "message"),
    [
        ({"pickup": StopInput(place=place("99999"))}, "pickup_postal_code", "PLZ-Tabelle"),
        ({"delivery": StopInput(place=place("50667", "Bonn"))}, "delivery_city", "gehören nur"),
    ],
)
async def test_a_place_outside_the_postal_code_table_is_refused(
    session: AsyncSession, changes: dict[str, Any], field: str, message: str
) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)

    result = await tour_actions.create(
        session, clock, ids["admin"], tour_input(ids["XX-TS 001"], **changes), {}
    )

    assert result.outcome is Outcome.INVALID
    assert message in result.errors[field]
    assert (await session.scalars(select(Tour))).all() == []
    assert await actions(session) == []


async def test_the_seed_prefix_is_reserved_but_a_seed_tour_keeps_it(
    session: AsyncSession,
) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)

    refused = await tour_actions.create(
        session, clock, ids["admin"], tour_input(ids["XX-TS 001"], source_ref="seed:T-09"), {}
    )
    assert refused.outcome is Outcome.INVALID
    assert "SEED:" in refused.errors["source_ref"]

    tour_id = await create(session, clock, ids)
    tour = await session.get(Tour, tour_id)
    assert tour is not None
    tour.source_ref = "SEED:T-01"  # as if the seed had created it
    kept = await tour_actions.change(
        session,
        clock,
        ids["admin"],
        tour_id,
        tour_input(ids["XX-TS 001"], source_ref="SEED:T-01", weight_kg=800),
        {},
    )
    renamed = await tour_actions.change(
        session,
        clock,
        ids["admin"],
        tour_id,
        tour_input(ids["XX-TS 001"], source_ref="SEED:T-02"),
        {},
    )
    assert (kept.outcome, renamed.outcome) == (Outcome.SAVED, Outcome.INVALID)


async def test_an_unknown_or_inactive_vehicle_is_refused(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)
    vehicle = await session.get(Vehicle, ids["XX-TS 002"])
    assert vehicle is not None
    vehicle.is_active = False

    for vehicle_id in (uuid.UUID(int=1), ids["XX-TS 002"]):
        result = await tour_actions.create(session, clock, ids["admin"], tour_input(vehicle_id), {})
        assert result.outcome is Outcome.INVALID
        assert "vehicle_id" in result.errors
    assert (await session.scalars(select(Tour))).all() == []


async def test_form_errors_are_handed_back_without_writing(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)

    result = await tour_actions.create(
        session, clock, ids["admin"], None, {"pickup_postal_code": "PLZ fehlt."}
    )

    assert result.outcome is Outcome.INVALID
    assert result.errors == {"pickup_postal_code": "PLZ fehlt."}
    assert await actions(session) == []


async def test_the_mock_lookup_finds_an_offer_by_its_number(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)
    search = MockFreightSearch(clock, OFFERS)

    found = await tour_actions.lookup(session, clock, ids["admin"], search, "  MOCK-0001 ")
    missing = await tour_actions.lookup(session, clock, ids["admin"], search, "MOCK-9999")

    assert found.outcome is Outcome.SAVED
    assert found.offer is not None
    assert found.offer.public_id == "MOCK-0001"
    assert found.offer.pickup_location is not None
    assert missing.outcome is Outcome.NOT_FOUND
    assert missing.offer is None
    assert await actions(session) == []  # looking up changes nothing


async def test_a_looked_up_offer_becomes_a_tour_from_the_lookup(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)
    found = await tour_actions.lookup(
        session, clock, ids["admin"], MockFreightSearch(clock, OFFERS), "MOCK-0001"
    )
    offer = found.offer
    assert offer is not None and offer.pickup_location and offer.delivery_location

    tour_id = await create(
        session,
        clock,
        ids,
        source=TourSource.EXCHANGE_LOOKUP,
        source_ref=offer.public_id,
        pickup=StopInput(
            place=place(offer.pickup_location.postal_code),
            window_start=offer.pickup_window_start,
            window_end=offer.pickup_window_end,
        ),
        delivery=StopInput(
            place=place(offer.delivery_location.postal_code),
            window_start=offer.delivery_window_start,
            window_end=offer.delivery_window_end,
        ),
        weight_kg=offer.weight_kg,
        loading_meters=offer.loading_meters,
    )

    tour = await session.get(Tour, tour_id)
    assert tour is not None
    assert (tour.source, tour.source_ref) == ("EXCHANGE_LOOKUP", "MOCK-0001")
    (created,) = await events(session, "TOUR_CREATED")
    assert created.details["source"] == "EXCHANGE_LOOKUP"


async def test_a_failing_lookup_is_reported_not_raised(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)

    class Broken(MockFreightSearch):
        async def lookup_offer(self, public_id: str) -> None:
            from dispo_assistent.core.errors import ProviderUnavailable

            raise ProviderUnavailable("down")

    result = await tour_actions.lookup(
        session, clock, ids["admin"], Broken(clock, OFFERS), "MOCK-0001"
    )

    assert result.outcome is Outcome.UNAVAILABLE


async def test_an_offer_number_that_is_no_number_is_refused(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)

    for number in ("", "<script>", "x" * 65):
        result = await tour_actions.lookup(
            session, clock, ids["admin"], MockFreightSearch(clock, OFFERS), number
        )
        assert result.outcome is Outcome.INVALID
        assert "angebot" in result.errors


# --- the search after the confirmation ------------------------------------------------------------


async def test_the_worker_searches_the_new_tour_right_away(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)
    tour_id = await create(session, clock, ids)

    tour = await claim_due_tour(session, D0)

    assert tour is not None and tour.id == tour_id
    report = await search_tour(
        session,
        clock,
        tour,
        freight_search=MockFreightSearch(clock, OFFERS),
        routing=MockRoutingProvider(),
        max_pages=1,
        log=get_logger("dispo_assistent.worker"),
    )
    assert report.gaps_searched == 1
    assert (await session.scalars(select(SearchRun))).all() != []
    await session.refresh(tour)
    assert tour.route_line is not None


# --- changing ------------------------------------------------------------------------------------


async def test_changing_derives_new_gaps_and_replaces_the_old_ones(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)
    tour_id = await create(session, clock, ids)
    (old_gap,) = await gaps_of(session, tour_id)
    tour = await session.get(Tour, tour_id)
    assert tour is not None
    tour.next_search_at = D0 + timedelta(hours=1)  # as after a search run
    clock.advance(minutes=5)

    result = await tour_actions.change(
        session,
        clock,
        ids["admin"],
        tour_id,
        tour_input(
            ids["XX-TS 001"],
            delivery=StopInput(
                place=place("60311"),
                window_start=D0 + timedelta(hours=5),
                window_end=D0 + timedelta(hours=7),
            ),
        ),
        {},
    )

    assert result.outcome is Outcome.SAVED
    old, new = await gaps_of(session, tour_id)
    assert old.id == old_gap.id
    assert (old.status, new.status) == ("ERSETZT", "OFFEN")
    assert new.start_location["postal_code"] == "60311"
    assert new.earliest_start == D0 + timedelta(hours=7, minutes=30)
    _, delivery = await stops_of(session, tour_id)
    assert delivery.location["postal_code"] == "60311"
    await session.refresh(tour)
    assert tour.route_line is None  # the route is asked again for the new stops
    assert tour.next_search_at == clock.now()  # searched again right away
    (changed,) = await events(session, "TOUR_CHANGED")
    assert (changed.actor_type, changed.actor_id) == ("WEB", ids["admin"])
    assert set(changed.details["changes"]) == {"delivery_place", "delivery_window"}
    recalculated = (await events(session, "GAPS_RECALCULATED"))[-1]
    assert recalculated.details["replaced"] == 1
    applied = [a for a in await actions(session) if a.action == "TOUR_AENDERN"]
    assert [(a.source, a.result) for a in applied] == [("WEB", "APPLIED")]


async def test_saving_without_a_change_writes_nothing(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)
    tour_id = await create(session, clock, ids)
    before = len(await events(session, "GAPS_RECALCULATED"))

    result = await tour_actions.change(
        session, clock, ids["admin"], tour_id, tour_input(ids["XX-TS 001"]), {}
    )

    assert result.outcome is Outcome.UNCHANGED
    assert await events(session, "TOUR_CHANGED") == []
    assert len(await events(session, "GAPS_RECALCULATED")) == before
    assert [a.action for a in await actions(session)] == ["TOUR_ANLEGEN"]


async def test_moving_a_tour_to_another_vehicle_replaces_all_its_gaps(
    session: AsyncSession,
) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)
    tour_id = await create(session, clock, ids)

    result = await tour_actions.change(
        session, clock, ids["admin"], tour_id, tour_input(ids["XX-TS 002"]), {}
    )

    assert result.outcome is Outcome.SAVED
    gaps = await gaps_of(session, tour_id)
    assert [g.status for g in gaps if g.vehicle_id == ids["XX-TS 001"]] == ["ERSETZT"]
    assert all(g.vehicle_id == ids["XX-TS 002"] for g in gaps if g.status == "OFFEN")
    tour = await session.get(Tour, tour_id)
    assert tour is not None and tour.vehicle_id == ids["XX-TS 002"]


async def test_the_gap_choice_of_a_tour_recalculates_its_gaps(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)
    tour_id = await create(session, clock, ids)

    off = await tour_actions.choose_gaps(session, clock, ids["admin"], tour_id, (GapType.ZULADUNG,))
    assert off.outcome is Outcome.SAVED
    assert [g.status for g in await gaps_of(session, tour_id)] == ["ERSETZT"]

    back = await tour_actions.choose_gaps(session, clock, ids["admin"], tour_id, None)
    assert back.outcome is Outcome.SAVED
    assert [g.status for g in await gaps_of(session, tour_id)] == ["ERSETZT", "OFFEN"]
    tour = await session.get(Tour, tour_id)
    assert tour is not None and tour.gap_types is None
    first, second = await events(session, "TOUR_CHANGED")
    assert first.details["changes"]["gap_types"] == [None, ["ZULADUNG"]]
    assert second.details["changes"]["gap_types"] == [["ZULADUNG"], None]
    same = await tour_actions.choose_gaps(session, clock, ids["admin"], tour_id, None)
    assert same.outcome is Outcome.UNCHANGED


async def test_the_gap_choice_refuses_the_free_day(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)
    tour_id = await create(session, clock, ids)

    result = await tour_actions.choose_gaps(
        session, clock, ids["admin"], tour_id, (GapType.FREIER_TAG,)
    )

    assert result.outcome is Outcome.INVALID


# --- cancelling ----------------------------------------------------------------------------------


async def test_cancelling_stops_the_search(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)
    tour_id = await create(session, clock, ids)

    result = await tour_actions.cancel(session, clock, ids["admin"], tour_id)

    assert result.outcome is Outcome.SAVED
    tour = await session.get(Tour, tour_id)
    assert tour is not None
    assert (tour.status, tour.next_search_at) == ("STORNIERT", None)
    assert [g.status for g in await gaps_of(session, tour_id)] == ["ERSETZT"]
    assert await claim_due_tour(session, D0 + timedelta(days=1)) is None
    (status,) = await events(session, "TOUR_STATUS_CHANGED")
    assert (status.status_before, status.status_after) == ("AKTIV", "STORNIERT")
    assert (status.actor_type, status.actor_id) == ("WEB", ids["admin"])
    cancelled = [a for a in await actions(session) if a.action == "TOUR_STORNIEREN"]
    assert [(a.source, a.result, a.tour_id) for a in cancelled] == [("WEB", "APPLIED", tour_id)]


async def test_a_cancelled_tour_cannot_be_cancelled_or_changed_again(
    session: AsyncSession,
) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)
    tour_id = await create(session, clock, ids)
    await tour_actions.cancel(session, clock, ids["admin"], tour_id)

    again = await tour_actions.cancel(session, clock, ids["admin"], tour_id)
    changed = await tour_actions.change(
        session, clock, ids["admin"], tour_id, tour_input(ids["XX-TS 001"]), {}
    )
    gaps = await tour_actions.choose_gaps(session, clock, ids["admin"], tour_id, None)

    assert again.outcome is changed.outcome is gaps.outcome is Outcome.INVALID_STATE
    invalid = await events(session, "ACTION_INVALID_STATE")
    assert [e.details["action"] for e in invalid] == [
        "TOUR_STORNIEREN",
        "TOUR_AENDERN",
        "TOUR_AENDERN",
    ]
    assert all(e.actor_type == "WEB" and e.details["status"] == "STORNIERT" for e in invalid)
    results = [(a.action, a.result) for a in await actions(session)]
    assert results.count(("TOUR_STORNIEREN", "INVALID_STATE")) == 1
    assert results.count(("TOUR_AENDERN", "INVALID_STATE")) == 2


async def test_cancelling_the_next_tour_moves_the_return_of_the_previous_one_home(
    session: AsyncSession,
) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)
    first = await create(session, clock, ids)
    second = await create(
        session,
        clock,
        ids,
        pickup=StopInput(place=place("60311"), window_start=D0 + timedelta(days=1)),
        delivery=StopInput(place=place("80331"), window_end=D0 + timedelta(days=1, hours=6)),
    )
    (towards_second,) = [g for g in await gaps_of(session, first) if g.status == "OFFEN"]
    assert towards_second.end_location["postal_code"] == "60311"

    await tour_actions.cancel(session, clock, ids["admin"], second)

    (home,) = [g for g in await gaps_of(session, first) if g.status == "OFFEN"]
    assert home.end_location["postal_code"] == "20095"  # home of XX-TS 001


async def test_a_tour_whose_gaps_change_through_another_tour_is_searched_right_away(
    session: AsyncSession,
) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)
    first = await create(session, clock, ids)
    tour = await session.get(Tour, first)
    assert tour is not None
    later = D0 + timedelta(minutes=30)
    tour.next_search_at = later  # as after its first search run
    clock.advance(minutes=5)

    second = await create(
        session,
        clock,
        ids,
        pickup=StopInput(place=place("60311"), window_start=D0 + timedelta(days=1)),
        delivery=StopInput(place=place("80331"), window_end=D0 + timedelta(days=1, hours=6)),
    )
    assert tour.next_search_at == clock.now()  # its return now leads to the second tour

    tour.next_search_at = later
    clock.advance(minutes=5)
    await tour_actions.cancel(session, clock, ids["admin"], second)
    assert tour.next_search_at == clock.now()  # and home again

    tour.next_search_at = later
    await tour_actions.change(
        session, clock, ids["admin"], first, tour_input(ids["XX-TS 001"], weight_kg=500), {}
    )
    assert tour.next_search_at == clock.now()  # the tour itself after a change


async def test_a_full_tour_stays_without_search_when_its_gaps_change(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)
    first = await create(session, clock, ids)
    tour = await session.get(Tour, first)
    assert tour is not None
    tour.status, tour.next_search_at = "VOLL", None

    await create(
        session,
        clock,
        ids,
        pickup=StopInput(place=place("60311"), window_start=D0 + timedelta(days=1)),
        delivery=StopInput(place=place("80331")),
    )
    await tour_actions.choose_gaps(session, clock, ids["admin"], first, (GapType.RUECKFAHRT,))

    assert tour.next_search_at is None


async def test_unknown_tours_are_not_found(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)
    unknown = uuid.UUID(int=7)

    assert (await tour_actions.cancel(session, clock, ids["admin"], unknown)).outcome is (
        Outcome.NOT_FOUND
    )
    changed = await tour_actions.change(
        session, clock, ids["admin"], unknown, tour_input(ids["XX-TS 001"]), {}
    )
    assert changed.outcome is Outcome.NOT_FOUND


# --- rights --------------------------------------------------------------------------------------


async def test_a_person_without_the_right_is_refused_and_audited(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)
    tour_id = await create(session, clock, ids)
    member = ids["mitglied"]

    results: list[tour_actions.TourResult | tour_actions.LookupResult] = [
        await tour_actions.create(session, clock, member, tour_input(ids["XX-TS 001"]), {}),
        await tour_actions.change(
            session, clock, member, tour_id, tour_input(ids["XX-TS 002"]), {}
        ),
        await tour_actions.choose_gaps(session, clock, member, tour_id, None),
        await tour_actions.cancel(session, clock, member, tour_id),
        await tour_actions.lookup(
            session, clock, member, MockFreightSearch(clock, OFFERS), "MOCK-0001"
        ),
    ]

    assert [r.outcome for r in results] == [Outcome.DENIED] * 5
    denied = await events(session, "ACTION_DENIED")
    assert [e.details["action"] for e in denied] == [
        "TOUR_ANLEGEN",
        "TOUR_AENDERN",
        "TOUR_AENDERN",
        "TOUR_STORNIEREN",
        "TOUR_ANLEGEN",
    ]
    assert all(e.actor_type == "WEB" and e.actor_id == member for e in denied)
    refused = [a for a in await actions(session) if a.result == "DENIED"]
    assert len(refused) == 5
    assert all(a.source == "WEB" and a.person_id == member for a in refused)
    tour = await session.get(Tour, tour_id)
    assert tour is not None and (tour.status, tour.vehicle_id) == ("AKTIV", ids["XX-TS 001"])
    assert len((await session.scalars(select(Tour))).all()) == 1


async def test_the_page_needs_one_of_the_tour_rights(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    ids = await prepare(session, clock)

    assert await tour_actions.may_open_tours(session, clock, ids["admin"], page="/touren")
    assert not await tour_actions.may_open_tours(session, clock, ids["mitglied"], page="/touren")
    (denied,) = await events(session, "ACTION_DENIED")
    assert denied.details["page"] == "/touren"
