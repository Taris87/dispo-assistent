"""Matching in the search run against PostGIS: candidates, audit, stage 0 and deferral.

The gap line comes from a mock route through the cities along the A1 (Köln -> Hamburg), so the
corridor is geographic while every other leg is a fixed mock distance. The outcomes per mock
offer against the real ORS geometry are in `test_matching_scenarios_db.py`.
"""

from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.audit.models import AuditEvent
from dispo_assistent.bootstrap import bootstrap
from dispo_assistent.core.clock import FixedClock
from dispo_assistent.core.logging import get_logger
from dispo_assistent.core.schemas import GeoPoint
from dispo_assistent.exchange.mock import MockFreightSearch
from dispo_assistent.geo.geonames import parse_geonames
from dispo_assistent.geo.repository import upsert_postal_codes
from dispo_assistent.matching.evaluate import ENGINE_VERSION
from dispo_assistent.matching.models import Candidate
from dispo_assistent.offers.models import Offer
from dispo_assistent.routing.mock import MockRoutingProvider, NoRoutingProvider
from dispo_assistent.routing.protocols import RoutingProvider
from dispo_assistent.routing.schemas import (
    Route,
    RouteLeg,
    RouteResult,
    RouteUnavailable,
    UnavailableReason,
)
from dispo_assistent.search.models import SearchRun
from dispo_assistent.seed import seed
from dispo_assistent.settings.schemas import SettingScope
from dispo_assistent.settings.service import SettingsService
from dispo_assistent.tours.models import Tour
from dispo_assistent.worker.search import TourSearchReport, search_tour

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "tests" / "fixtures" / "postal_codes" / "DE_sample.txt"
OFFERS = ROOT / "fixtures" / "exchange" / "freight-offers"
D0 = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
LOG = get_logger("dispo_assistent.worker")


def point(longitude: float, latitude: float) -> GeoPoint:
    return GeoPoint(longitude=longitude, latitude=latitude)


# Postal-code centres from the sample.
KOELN = point(6.9542, 50.9381)
WUPPERTAL = point(7.1508, 51.2562)
DORTMUND = point(7.4653, 51.5136)
MUENSTER = point(7.6256, 51.9625)
OSNABRUECK = point(8.0472, 52.2799)
BREMEN = point(8.8072, 53.0758)
HAMBURG = point(9.9931, 53.5503)

A1 = Route(
    provider="mock",
    distance_m=430_000,
    duration_s=16_000,
    legs=(RouteLeg(distance_m=430_000, duration_s=16_000),),
    line=(KOELN, WUPPERTAL, DORTMUND, MUENSTER, OSNABRUECK, BREMEN, HAMBURG),
)


def a1_routing(**extra: RouteResult) -> MockRoutingProvider:
    """Gap Köln -> Hamburg along the A1; every other route 100 km and 1 h per leg."""
    routes: dict[tuple[GeoPoint, ...], RouteResult] = {(KOELN, HAMBURG): A1}
    for key, result in extra.items():
        routes[VIA[key]] = result
    return MockRoutingProvider(routes=routes)


VIA = {"MOCK_0001": (KOELN, DORTMUND, BREMEN, HAMBURG)}


async def prepare(session: AsyncSession, clock: FixedClock, routing: RoutingProvider) -> Tour:
    await upsert_postal_codes(
        session,
        parse_geonames(SAMPLE.read_text(encoding="utf-8").splitlines()),
        source="test",
        source_date=date(2026, 12, 1),
    )
    await bootstrap(session, clock=clock, defaults_path=ROOT / "config" / "defaults.yaml")
    await seed(
        session,
        clock=clock,
        fixtures_dir=ROOT / "fixtures" / "vehicles",
        admin_telegram_id=123456789,
        tours_dir=ROOT / "fixtures" / "tours",
        routing=routing,
    )
    tour = await session.scalar(select(Tour).where(Tour.source_ref == "SEED:T-01"))
    assert tour is not None
    return tour


async def run(
    session: AsyncSession, clock: FixedClock, tour: Tour, routing: RoutingProvider
) -> TourSearchReport:
    return await search_tour(
        session,
        clock,
        tour,
        freight_search=MockFreightSearch(clock, OFFERS),
        routing=routing,
        max_pages=5,
        log=LOG,
    )


async def candidates(session: AsyncSession) -> dict[str, Candidate]:
    rows = await session.execute(
        select(Offer.public_id, Candidate).join(Offer, Offer.id == Candidate.offer_id)
    )
    return {str(public_id): candidate for public_id, candidate in rows.all()}


async def status_events(session: AsyncSession) -> Sequence[AuditEvent]:
    return (
        await session.scalars(
            select(AuditEvent)
            .where(AuditEvent.event_type == "CANDIDATE_STATUS_CHANGED")
            .order_by(AuditEvent.occurred_at, AuditEvent.id)
        )
    ).all()


async def test_every_offer_becomes_a_candidate_with_figures_version_and_audit(
    session: AsyncSession,
) -> None:
    clock = FixedClock(D0)
    routing = a1_routing()
    tour = await prepare(session, clock, routing)
    report = await run(session, clock, tour, routing)
    assert report.candidates_new == 14
    assert report.routing_cache_hits >= 1  # the gap route from the seed answers the detour base

    found = await candidates(session)
    assert len(found) == 14
    version = await SettingsService(session, clock).current_version()
    for public_id, candidate in found.items():
        offer = await session.get(Offer, candidate.offer_id)
        assert offer is not None
        assert candidate.offer_content_hash == offer.content_hash, public_id
        assert candidate.settings_version == version
        assert candidate.engine_version == ENGINE_VERSION
        assert candidate.evaluated_at == D0
        assert candidate.vehicle_id == tour.vehicle_id
        expected = "VERWORFEN" if candidate.outcome == "VERWORFEN" else "BEREIT"
        assert candidate.status == expected, public_id

    hit = found["MOCK-0001"]
    assert (hit.outcome, hit.reason_codes) == ("TREFFER", [])
    assert hit.loaded_m == 100_000 and hit.detour_m == 300_000 - 430_000
    assert hit.revenue_per_km_eur is not None and hit.rank_score is not None
    assert hit.corridor_distance_m is not None and hit.corridor_distance_m < 1_000
    assert found["MOCK-0011"].reason_codes[0]["code"] == "CORRIDOR_DISTANCE_EXCEEDED"
    assert [r["code"] for r in found["MOCK-0012"].reason_codes] == ["CORRIDOR_WRONG_DIRECTION"]
    assert found["MOCK-0011"].detour_m is None  # never routed

    events = await status_events(session)
    assert len(events) == 14
    assert {event.status_before for event in events} == {None}
    assert {event.candidate_id for event in events} == {c.id for c in found.values()}
    (run_row,) = (await session.scalars(select(SearchRun))).all()
    assert run_row.candidates_new == 14
    assert sum(run_row.counts_by_stage.values()) == 14


async def test_a_repeated_run_with_unchanged_offers_creates_nothing(
    session: AsyncSession,
) -> None:
    clock = FixedClock(D0)
    routing = a1_routing()
    tour = await prepare(session, clock, routing)
    await run(session, clock, tour, routing)
    calls = len(routing.calls)
    clock.advance(minutes=30)
    again = await run(session, clock, tour, routing)
    assert again.candidates_new == 0
    assert dict(again.counts_by_stage) == {"exclusion": 14}
    assert len(routing.calls) == calls  # no routing at all
    assert len(await status_events(session)) == 14
    assert all(c.evaluated_at == D0 for c in (await candidates(session)).values())


async def test_a_changed_offer_is_evaluated_again_while_the_candidate_is_the_systems(
    session: AsyncSession,
) -> None:
    clock = FixedClock(D0)
    routing = a1_routing()
    tour = await prepare(session, clock, routing)
    await run(session, clock, tour, routing)
    found = await candidates(session)
    stale = "f" * 64
    # The offer changed since the evaluation: once for a discarded candidate (system), once for
    # one the notification has already reported (GEMELDET, left to WP 1.7).
    await session.execute(
        update(Candidate)
        .where(Candidate.id == found["MOCK-0013"].id)
        .values(offer_content_hash=stale)
    )
    await session.execute(
        update(Candidate)
        .where(Candidate.id == found["MOCK-0001"].id)
        .values(offer_content_hash=stale, status="GEMELDET")
    )
    clock.advance(minutes=30)
    again = await run(session, clock, tour, routing)
    assert again.candidates_new == 0
    assert dict(again.counts_by_stage) == {"exclusion": 12, "hard_rules": 1, "kept": 1}

    after = await candidates(session)
    assert after["MOCK-0013"].offer_content_hash != stale
    assert after["MOCK-0013"].evaluated_at == clock.now()
    assert after["MOCK-0001"].offer_content_hash == stale
    assert after["MOCK-0001"].status == "GEMELDET"
    last = (await status_events(session))[-1]
    assert last.candidate_id == after["MOCK-0013"].id
    assert (last.status_before, last.status_after) == ("VERWORFEN", "VERWORFEN")
    assert last.details["reevaluated"] is True
    assert last.reason_codes == ["VEH_PAYLOAD_EXCEEDED"]


async def test_without_a_gap_line_every_offer_waits_for_the_next_takt(
    session: AsyncSession,
) -> None:
    clock = FixedClock(D0)
    tour = await prepare(session, clock, NoRoutingProvider())
    report = await run(session, clock, tour, NoRoutingProvider())
    assert report.candidates_new == 0
    assert dict(report.counts_by_stage) == {"deferred": 14}
    assert await session.scalar(select(func.count()).select_from(Candidate)) == 0


async def test_a_routing_failure_defers_only_the_offer_concerned(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    failure = RouteUnavailable(provider="mock", reason=UnavailableReason.PROVIDER_ERROR)
    routing = a1_routing(MOCK_0001=failure)
    tour = await prepare(session, clock, routing)
    report = await run(session, clock, tour, routing)
    # MOCK-0010 has the same places as MOCK-0001 and reaches routing too.
    assert report.counts_by_stage["deferred"] == 2
    assert report.candidates_new == 12
    assert {"MOCK-0001", "MOCK-0010"}.isdisjoint(await candidates(session))

    clock.advance(minutes=30)
    healthy = a1_routing()
    later = await run(session, clock, tour, healthy)
    assert later.candidates_new == 2
    assert (await candidates(session))["MOCK-0001"].outcome == "TREFFER"


async def test_no_route_makes_a_review_case(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    no_route = RouteUnavailable(provider="mock", reason=UnavailableReason.NO_ROUTE)
    routing = a1_routing(MOCK_0001=no_route)
    tour = await prepare(session, clock, routing)
    await run(session, clock, tour, routing)
    hit = (await candidates(session))["MOCK-0001"]
    assert (hit.outcome, hit.status) == ("PRUEFFALL", "BEREIT")
    assert [r["code"] for r in hit.reason_codes] == ["ROUTE_UNAVAILABLE"]
    assert hit.reason_codes[0]["message_de"] == "Kein Routing-Ergebnis"
    assert hit.routing_provider == "mock"


# --- J86 (WP 2.8): after a rule changed, the next run evaluates the open candidates again ------

# MOCK-0001 with 80 km detour (via 510 km instead of 430 km): a hit under the start values
# (100 km, 25 %), discarded under 50 km.
DETOUR_80 = Route(
    provider="mock",
    distance_m=510_000,
    duration_s=19_000,
    legs=(
        RouteLeg(distance_m=150_000, duration_s=5_600),
        RouteLeg(distance_m=230_000, duration_s=8_600),
        RouteLeg(distance_m=130_000, duration_s=4_800),
    ),
    line=(KOELN, DORTMUND, BREMEN, HAMBURG),
)


async def _set_status(session: AsyncSession, candidate: Candidate, status: str) -> None:
    await session.execute(
        update(Candidate).where(Candidate.id == candidate.id).values(status=status)
    )


async def test_a_changed_rule_evaluates_shown_and_discarded_offers_again(
    session: AsyncSession,
) -> None:
    clock = FixedClock(D0)
    routing = a1_routing(MOCK_0001=DETOUR_80)
    tour = await prepare(session, clock, routing)
    await run(session, clock, tour, routing)
    found = await candidates(session)
    assert (found["MOCK-0001"].outcome, found["MOCK-0001"].detour_m) == ("TREFFER", 80_000)
    await _set_status(session, found["MOCK-0001"], "GEMELDET")  # shown in the dashboard
    await _set_status(session, found["MOCK-0003"], "ABGELEHNT")  # decided by the admin
    rejected_at = found["MOCK-0003"].evaluated_at

    settings = SettingsService(session, clock)
    tighter = await settings.set("detour.max_km", 50, changed_by=None, comment="test")
    clock.advance(minutes=30)
    again = await run(session, clock, tour, routing)

    after = await candidates(session)
    assert after["MOCK-0001"].status == "VERWORFEN", "a shown offer that breaks the rule leaves"
    assert "DETOUR_EXCEEDED" in {found["code"] for found in after["MOCK-0001"].reason_codes}
    assert after["MOCK-0001"].settings_version >= tighter.version
    assert after["MOCK-0003"].status == "ABGELEHNT", "a decision stays"
    assert after["MOCK-0003"].evaluated_at == rejected_at
    assert again.candidates_new == 0
    last = [e for e in await status_events(session) if e.candidate_id == after["MOCK-0001"].id][-1]
    assert (last.status_before, last.status_after) == ("GEMELDET", "VERWORFEN")
    assert last.details["reevaluated"] is True

    # Loosened again: the discarded offer is a hit once more and waits for the dashboard.
    await settings.set("detour.max_km", 100, changed_by=None, comment="test")
    clock.advance(minutes=30)
    await run(session, clock, tour, routing)
    assert (await candidates(session))["MOCK-0001"].status == "BEREIT"


async def test_a_held_back_hit_that_still_fits_keeps_its_place(session: AsyncSession) -> None:
    clock = FixedClock(D0)
    routing = a1_routing(MOCK_0001=DETOUR_80)
    tour = await prepare(session, clock, routing)
    await run(session, clock, tour, routing)
    await _set_status(session, (await candidates(session))["MOCK-0001"], "ZURUECKGESTELLT")

    await SettingsService(session, clock).set("rules.height_check_cm", 250, changed_by=None)
    clock.advance(minutes=30)
    await run(session, clock, tour, routing)

    after = (await candidates(session))["MOCK-0001"]
    assert after.status == "ZURUECKGESTELLT"
    assert after.evaluated_at == clock.now(), "evaluated again with the new settings"


async def test_a_change_for_another_vehicle_evaluates_nothing_again(
    session: AsyncSession,
) -> None:
    clock = FixedClock(D0)
    routing = a1_routing()
    tour = await prepare(session, clock, routing)
    await run(session, clock, tour, routing)
    other = await session.scalar(select(Tour).where(Tour.source_ref == "SEED:T-02"))
    assert other is not None and other.vehicle_id != tour.vehicle_id

    await SettingsService(session, clock).set(
        "detour.max_km",
        10,
        scope=SettingScope.VEHICLE,
        scope_id=other.vehicle_id,
        changed_by=None,
    )
    clock.advance(minutes=30)
    again = await run(session, clock, tour, routing)
    assert dict(again.counts_by_stage) == {"exclusion": 14}, "nothing evaluated again"
