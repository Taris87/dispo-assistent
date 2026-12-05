"""Seed tours, stops, route lines and RUECKFAHRT gaps against PostGIS; the search run of a tour."""

import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.audit.models import AuditEvent
from dispo_assistent.bootstrap import bootstrap
from dispo_assistent.core.clock import FixedClock
from dispo_assistent.core.errors import ProviderUnavailable
from dispo_assistent.core.logging import get_logger
from dispo_assistent.core.schemas import Location
from dispo_assistent.exchange.mock import MockFreightSearch
from dispo_assistent.exchange.schemas import FreightOfferSearch, OfferPage, Provider, RawOffer
from dispo_assistent.geo.geonames import parse_geonames
from dispo_assistent.geo.repository import upsert_postal_codes
from dispo_assistent.offers.models import Offer
from dispo_assistent.persons.models import Person
from dispo_assistent.routing.mock import MockRoutingProvider, NoRoutingProvider
from dispo_assistent.routing.protocols import RoutingProvider
from dispo_assistent.search.models import SearchRun
from dispo_assistent.seed import SeedReport, seed, seed_tours
from dispo_assistent.settings.service import SettingsService
from dispo_assistent.tours.models import Gap, Tour, TourStop
from dispo_assistent.tours.schemas import StopSeed, StopType, TourSeed
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.worker.repository import claim_due_tour
from dispo_assistent.worker.search import search_tour
from dispo_assistent.worker.tours import refresh_gaps, seed_tour
from dispo_assistent.worker.vehicles import active_tour_counts

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "tests" / "fixtures" / "postal_codes" / "DE_sample.txt"
OFFERS = ROOT / "fixtures" / "exchange" / "freight-offers"
TOURS = ROOT / "fixtures" / "tours"
ADMIN_TELEGRAM_ID = 123456789
D0 = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)  # Monday 10:00 in Berlin, reference day of fixtures
LOG = get_logger("dispo_assistent.worker")


async def prepare(
    session: AsyncSession, clock: FixedClock, routing: RoutingProvider | None = None
) -> SeedReport:
    """Postal codes, settings, vehicles, admin and the two reference tours."""
    await upsert_postal_codes(
        session,
        parse_geonames(SAMPLE.read_text(encoding="utf-8").splitlines()),
        source="test",
        source_date=date(2026, 12, 1),
    )
    await bootstrap(session, clock=clock, defaults_path=ROOT / "config" / "defaults.yaml")
    return await seed(
        session,
        clock=clock,
        fixtures_dir=ROOT / "fixtures" / "vehicles",
        admin_telegram_id=ADMIN_TELEGRAM_ID,
        tours_dir=TOURS,
        routing=routing if routing is not None else MockRoutingProvider(),
    )


async def tour_by_label(session: AsyncSession, label: str) -> Tour:
    tour = await session.scalar(select(Tour).where(Tour.source_ref == f"SEED:{label}"))
    assert tour is not None
    return tour


async def gaps_of(session: AsyncSession, tour_id: uuid.UUID) -> Sequence[Gap]:
    return (
        await session.scalars(select(Gap).where(Gap.tour_id == tour_id).order_by(Gap.created_at))
    ).all()


async def events(session: AsyncSession, event_type: str) -> Sequence[AuditEvent]:
    return (
        await session.scalars(select(AuditEvent).where(AuditEvent.event_type == event_type))
    ).all()


# --- seed, stops, routes, gaps --------------------------------------------------------------


async def test_seed_creates_active_tours_with_stops_routes_and_return_gaps(
    session: AsyncSession,
) -> None:
    clock = FixedClock(D0)
    report = await prepare(session, clock)
    assert [(t.label, t.created) for t in report.tours] == [("T-01", True), ("T-02", True)]

    tour = await tour_by_label(session, "T-01")
    assert (tour.status, tour.source, tour.next_search_at) == ("AKTIV", "DIALOG", D0)
    assert tour.route_line is not None
    assert tour.route_provider == "mock"
    stops = (
        await session.scalars(
            select(TourStop).where(TourStop.tour_id == tour.id).order_by(TourStop.sequence)
        )
    ).all()
    assert [(s.stop_type, s.location["postal_code"]) for s in stops] == [
        ("PICKUP", "20095"),
        ("DELIVERY", "50667"),
    ]
    assert stops[1].window_end == datetime(2026, 12, 7, 14, 0, tzinfo=UTC)  # 15:00 in Berlin
    assert all(s.point is not None for s in stops)

    (gap,) = await gaps_of(session, tour.id)
    assert (gap.gap_type, gap.status) == ("RUECKFAHRT", "OFFEN")
    assert (gap.start_location["city"], gap.end_location["city"]) == ("Köln", "Hamburg")
    assert gap.earliest_start == datetime(2026, 12, 7, 14, 30, tzinfo=UTC)  # + 30 min (C1)
    assert gap.latest_end is None
    assert (gap.free_kg, gap.free_ldm) == (1100, Decimal("4.20"))
    assert gap.line is not None

    (gap_02,) = await gaps_of(session, (await tour_by_label(session, "T-02")).id)
    assert (gap_02.start_location["city"], gap_02.end_location["city"]) == ("Berlin", "München")
    assert gap_02.free_kg is None  # TEST-02: payload unknown

    assert len(await events(session, "TOUR_CREATED")) == 2
    assert len(await events(session, "GAPS_RECALCULATED")) == 2


async def test_seeding_twice_changes_nothing(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    await prepare(session, clock)
    again = await seed(
        session,
        clock=clock,
        fixtures_dir=ROOT / "fixtures" / "vehicles",
        admin_telegram_id=ADMIN_TELEGRAM_ID,
        tours_dir=TOURS,
        routing=MockRoutingProvider(),
    )
    assert [t.created for t in again.tours] == [False, False]
    assert [(g.created, g.replaced, g.kept) for g in again.gaps] == [(0, 0, 1), (0, 0, 1)]
    assert len(await events(session, "TOUR_CREATED")) == 2
    assert len(await events(session, "GAPS_RECALCULATED")) == 2


async def test_without_routing_lines_stay_empty(session: AsyncSession) -> None:
    await prepare(session, FixedClock(D0), routing=NoRoutingProvider())
    tour = await tour_by_label(session, "T-01")
    assert tour.route_line is None
    assert tour.route_provider is None
    (gap,) = await gaps_of(session, tour.id)
    assert gap.line is None


async def test_seed_tours_need_the_admin(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    await bootstrap(session, clock=clock, defaults_path=ROOT / "config" / "defaults.yaml")
    without_admin = await seed(
        session,
        clock=clock,
        fixtures_dir=ROOT / "fixtures" / "vehicles",
        admin_telegram_id=None,
        tours_dir=TOURS,
    )
    assert without_admin.tours == []
    with pytest.raises(LookupError, match="admin"):
        await seed_tours(
            session,
            clock=clock,
            tours_dir=TOURS,
            admin_telegram_id=987654321,
            routing=NoRoutingProvider(),
        )
    assert await session.scalar(select(func.count()).select_from(Tour)) == 0


async def test_a_next_tour_replaces_the_return_gap(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    await prepare(session, clock)
    tour = await tour_by_label(session, "T-01")
    admin_id = await session.scalar(
        select(Person.id).where(Person.telegram_user_id == ADMIN_TELEGRAM_ID)
    )
    assert admin_id is not None
    frankfurt = Location(country="DE", postal_code="60311", city="Frankfurt am Main")
    await seed_tour(
        session,
        clock,
        TourSeed(
            label="T-03",
            vehicle_plate="XX-TS 001",
            stops=(
                StopSeed(
                    sequence=1,
                    stop_type=StopType.PICKUP,
                    location=frankfurt,
                    window_start=datetime(2026, 12, 9, 8, 0),  # noqa: DTZ001 - local reference-week time
                    window_end=datetime(2026, 12, 9, 10, 0),  # noqa: DTZ001 - local reference-week time
                ),
                StopSeed(
                    sequence=2,
                    stop_type=StopType.DELIVERY,
                    location=Location(country="DE", postal_code="70173", city="Stuttgart"),
                    window_start=datetime(2026, 12, 9, 14, 0),  # noqa: DTZ001 - local reference-week time
                ),
            ),
        ),
        created_by=admin_id,
        shift_days=0,
    )
    refreshes = await refresh_gaps(session, clock, tour.vehicle_id)
    assert sorted((r.created, r.replaced, r.kept) for r in refreshes) == [(1, 0, 0), (1, 1, 0)]

    old, new = await gaps_of(session, tour.id)
    assert (old.status, old.end_location["city"]) == ("ERSETZT", "Hamburg")
    assert (new.status, new.end_location["city"]) == ("OFFEN", "Frankfurt am Main")
    assert new.latest_end == datetime(2026, 12, 9, 6, 0, tzinfo=UTC)  # 08:00 Berlin - 60 min
    replaced = [
        e.details
        for e in await events(session, "GAPS_RECALCULATED")
        if e.tour_id == tour.id and e.details["replaced"] == 1
    ]
    assert len(replaced) == 1
    assert (replaced[0]["created"], replaced[0]["targets"]) == (1, ["NAECHSTE_TOUR"])


# --- search run -----------------------------------------------------------------------------


async def test_search_tour_stores_a_run_per_gap_and_the_offers(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    await prepare(session, clock)
    tour = await tour_by_label(session, "T-01")
    search = MockFreightSearch(clock, OFFERS)
    report = await search_tour(
        session,
        clock,
        tour,
        freight_search=search,
        routing=MockRoutingProvider(),
        max_pages=5,
        log=LOG,
    )
    assert (report.gaps_searched, report.pages, report.offers_found) == (1, 1, 14)
    assert report.offers_new == 14
    assert tour.next_search_at == D0 + timedelta(minutes=30)  # Takt C11

    (run,) = (await session.scalars(select(SearchRun))).all()
    assert (run.trigger, run.profile_type, run.provider) == ("TAKT", "UMKREIS_PAAR", "mock")
    assert run.settings_version == await SettingsService(session, clock).current_version()
    # Every offer is evaluated once (WP 1.6); notification follows in WP 1.7.
    assert (run.pages, run.offers_found, run.candidates_new, run.notified) == (1, 14, 14, 0)
    assert sum(run.counts_by_stage.values()) == 14
    assert run.counts_by_stage == report.counts_by_stage
    assert run.error is None
    assert run.finished_at == D0
    assert run.filter["startLocation"]["area"]["address"]["postalCode"] == "50667"
    assert run.filter["destinationLocation"]["area"]["size_km"] == 50
    assert run.filter["weightRange_t"] == {"inclusiveMaximum": 1.1}
    assert run.filter["vehicleProperties"] == {"body": ["BOX"], "type": ["VEHICLE_UP_TO_3_5_T"]}
    assert "firstResult" not in run.filter
    assert search.sent_requests[0]["firstResult"] == 0

    assert await session.scalar(select(func.count()).select_from(Offer)) == 14
    (event,) = await events(session, "SEARCH_RUN")
    assert event.details["offers_found"] == 14
    assert event.gap_id == run.gap_id


async def test_unknown_vehicle_values_leave_the_filter_open(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    await prepare(session, clock)
    tour = await tour_by_label(session, "T-02")  # TEST-02: payload unknown
    await search_tour(
        session,
        clock,
        tour,
        freight_search=MockFreightSearch(clock, OFFERS),
        routing=MockRoutingProvider(),
        max_pages=5,
        log=LOG,
    )
    (run,) = (await session.scalars(select(SearchRun))).all()
    assert "weightRange_t" not in run.filter
    assert run.filter["lengthRange_m"] == {"inclusiveMaximum": 4.0}
    assert run.filter["vehicleProperties"]["body"] == ["CURTAIN_SIDER", "TAUTLINER"]


class FailingSearch:
    """A provider that is down: every search raises ProviderUnavailable."""

    provider = Provider.MOCK
    deep_link_hosts = frozenset({"mock.exchange.test"})

    async def find_offers(self, profile: FreightOfferSearch, page: int) -> OfferPage:
        raise ProviderUnavailable("timeout")

    async def lookup_offer(self, public_id: str) -> RawOffer | None:
        raise ProviderUnavailable("timeout")


async def test_adapter_errors_end_the_run_with_an_error_and_wait_for_the_next_takt(
    session: AsyncSession,
) -> None:
    clock = FixedClock(D0)
    await prepare(session, clock)
    tour = await tour_by_label(session, "T-01")
    report = await search_tour(
        session,
        clock,
        tour,
        freight_search=FailingSearch(),
        routing=MockRoutingProvider(),
        max_pages=5,
        log=LOG,
    )
    assert report.errors == 1
    (run,) = (await session.scalars(select(SearchRun))).all()
    assert run.error == "ProviderUnavailable: timeout"
    assert (run.pages, run.offers_found) == (0, 0)
    assert len(await events(session, "SEARCH_FAILED")) == 1
    assert tour.next_search_at == D0 + timedelta(minutes=30)


async def test_page_limit_ends_a_long_search(session: AsyncSession, tmp_path: Path) -> None:
    clock = FixedClock(D0)
    await prepare(session, clock)
    template = (OFFERS / "MOCK-0001_vollstaendig.json").read_text(encoding="utf-8")
    for number in range(35):
        (tmp_path / f"MOCK-9{number:03d}.json").write_text(
            template.replace("MOCK-0001", f"MOCK-9{number:03d}"), encoding="utf-8"
        )
    tour = await tour_by_label(session, "T-01")
    report = await search_tour(
        session,
        clock,
        tour,
        freight_search=MockFreightSearch(clock, tmp_path),
        routing=MockRoutingProvider(),
        max_pages=1,
        log=LOG,
    )
    assert (report.pages, report.offers_found) == (1, 30)
    (event,) = await events(session, "SEARCH_RUN")
    assert event.details["truncated"] is True


async def test_gaps_outside_the_horizon_are_not_searched(session: AsyncSession) -> None:
    clock = FixedClock(D0 + timedelta(days=30))  # the seed tours lie in the past by then
    await prepare(session, FixedClock(D0))
    tour = await tour_by_label(session, "T-01")
    (gap,) = await gaps_of(session, tour.id)
    gap.latest_end = D0 + timedelta(days=1)
    await session.flush()
    report = await search_tour(
        session,
        clock,
        tour,
        freight_search=MockFreightSearch(clock, OFFERS),
        routing=MockRoutingProvider(),
        max_pages=5,
        log=LOG,
    )
    assert report.gaps_searched == 0
    assert dict(report.gaps_skipped) == {"OUTSIDE_HORIZON": 1}
    assert await session.scalar(select(func.count()).select_from(SearchRun)) == 0


async def test_only_active_due_tours_are_claimed(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    await prepare(session, clock)
    first = await tour_by_label(session, "T-01")
    second = await tour_by_label(session, "T-02")
    second.status = "VOLL"
    second.next_search_at = None
    await session.flush()
    assert await claim_due_tour(session, D0 - timedelta(seconds=1)) is None  # not due yet
    claimed = await claim_due_tour(session, D0)
    assert claimed is not None
    assert claimed.id == first.id
    assert await claim_due_tour(session, D0, exclude={first.id}) is None


async def test_tours_of_an_inactive_vehicle_are_not_claimed(session: AsyncSession) -> None:
    """„Inaktiv · keine Suche“ (mockup "Fahrzeuge"): the tour stays due and is
    searched again as soon as the vehicle is active again (OPEN_QUESTIONS I73)."""
    clock = FixedClock(D0)
    await prepare(session, clock)
    first = await tour_by_label(session, "T-01")
    vehicle = await session.get(Vehicle, first.vehicle_id)
    assert vehicle is not None
    vehicle.is_active = False
    await session.flush()

    claimed: set[uuid.UUID] = set()
    while (tour := await claim_due_tour(session, D0, exclude=claimed)) is not None:
        claimed.add(tour.id)
    assert first.id not in claimed

    vehicle.is_active = True
    await session.flush()
    again = await claim_due_tour(session, D0, exclude=claimed)
    assert again is not None
    assert again.id == first.id


async def test_active_tours_are_counted_per_vehicle(session: AsyncSession) -> None:
    """The vehicle cards show how many tours are searched (mockup "Fahrzeuge")."""
    await prepare(session, FixedClock(D0))
    first = await tour_by_label(session, "T-01")
    second = await tour_by_label(session, "T-02")
    second.status = "STORNIERT"
    await session.flush()

    assert await active_tour_counts(session) == {first.vehicle_id: 1}
