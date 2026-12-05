"""Route cache in `route_cache` against PostgreSQL (ARCHITECTURE 13, DATA_MODEL 3.15)."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.core.clock import FixedClock
from dispo_assistent.core.schemas import GeoPoint
from dispo_assistent.routing.cache import CachedRoutingProvider, waypoints_hash
from dispo_assistent.routing.mock import MockRoutingProvider
from dispo_assistent.routing.models import RouteCache
from dispo_assistent.routing.schemas import (
    ProfileKind,
    Route,
    RouteUnavailable,
    RoutingProfile,
    UnavailableReason,
)

pytestmark = pytest.mark.integration

KOELN = GeoPoint(longitude=6.9542, latitude=50.9381)
DORTMUND = GeoPoint(longitude=7.4653, latitude=51.5136)
HAMBURG = GeoPoint(longitude=9.9931, latitude=53.5503)
VAN = RoutingProfile(kind=ProfileKind.VAN)
TRUCK = RoutingProfile(kind=ProfileKind.TRUCK, weight_kg=7490)
TTL = timedelta(hours=24)


def cached(
    session: AsyncSession, mock: MockRoutingProvider, clock: FixedClock
) -> CachedRoutingProvider:
    return CachedRoutingProvider(session, mock, clock=clock, ttl=TTL)


async def rows(session: AsyncSession) -> int:
    return int(await session.scalar(select(func.count()).select_from(RouteCache)) or 0)


async def test_a_route_is_asked_once_and_then_read_from_the_cache(session: AsyncSession) -> None:
    clock = FixedClock(datetime(2026, 12, 7, 9, tzinfo=UTC))
    mock = MockRoutingProvider(leg_distance_m=90_000, leg_duration_s=3_600)
    first = cached(session, mock, clock)
    route = await first.route([KOELN, DORTMUND, HAMBURG], VAN)
    assert isinstance(route, Route)
    assert (first.provider_calls, first.cache_hits) == (1, 0)

    again = cached(session, mock, clock)
    assert await again.route([KOELN, DORTMUND, HAMBURG], VAN) == route
    assert (again.provider_calls, again.cache_hits) == (0, 1)
    assert len(mock.calls) == 1
    entry = await session.scalar(select(RouteCache))
    assert entry is not None
    assert entry.waypoints == [[6.9542, 50.9381], [7.4653, 51.5136], [9.9931, 53.5503]]
    assert entry.legs == [
        {"distance_m": 90_000, "duration_s": 3_600},
        {"distance_m": 90_000, "duration_s": 3_600},
    ]
    assert entry.expires_at == clock.now() + TTL
    assert entry.profile_supported is True


async def test_the_key_ignores_differences_below_a_decimetre(session: AsyncSession) -> None:
    clock = FixedClock(datetime(2026, 12, 7, 9, tzinfo=UTC))
    mock = MockRoutingProvider()
    nearly = GeoPoint(longitude=6.95420004, latitude=50.93809996)
    assert waypoints_hash([KOELN, HAMBURG]) == waypoints_hash([nearly, HAMBURG])
    await cached(session, mock, clock).route([KOELN, HAMBURG], VAN)
    await cached(session, mock, clock).route([nearly, HAMBURG], VAN)
    assert len(mock.calls) == 1


async def test_profile_and_direction_are_part_of_the_key(session: AsyncSession) -> None:
    clock = FixedClock(datetime(2026, 12, 7, 9, tzinfo=UTC))
    mock = MockRoutingProvider()
    provider = cached(session, mock, clock)
    await provider.route([KOELN, HAMBURG], VAN)
    await provider.route([KOELN, HAMBURG], TRUCK)
    await provider.route([HAMBURG, KOELN], VAN)
    assert provider.provider_calls == 3
    assert await rows(session) == 3


async def test_no_route_is_cached_but_a_failure_is_not(session: AsyncSession) -> None:
    clock = FixedClock(datetime(2026, 12, 7, 9, tzinfo=UTC))
    no_route = RouteUnavailable(provider="mock", reason=UnavailableReason.NO_ROUTE)
    failure = RouteUnavailable(provider="mock", reason=UnavailableReason.PROVIDER_ERROR)
    mock = MockRoutingProvider(routes={(KOELN, HAMBURG): no_route, (HAMBURG, KOELN): failure})
    provider = cached(session, mock, clock)
    for _ in range(2):
        assert await provider.route([KOELN, HAMBURG], VAN) == no_route
        assert await provider.route([HAMBURG, KOELN], VAN) == failure
    assert provider.cache_hits == 1
    assert provider.provider_calls == 3
    entry = await session.scalar(select(RouteCache))
    assert entry is not None
    assert (entry.distance_m, entry.duration_s, entry.legs, entry.line) == (None, None, None, None)


async def test_an_expired_entry_is_asked_again_and_replaced(session: AsyncSession) -> None:
    clock = FixedClock(datetime(2026, 12, 7, 9, tzinfo=UTC))
    await cached(session, MockRoutingProvider(leg_distance_m=1_000), clock).route(
        [KOELN, HAMBURG], VAN
    )
    clock.advance(hours=24)
    later = MockRoutingProvider(leg_distance_m=2_000)
    route = await cached(session, later, clock).route([KOELN, HAMBURG], VAN)
    assert isinstance(route, Route) and route.distance_m == 2_000
    assert len(later.calls) == 1
    assert await rows(session) == 1
    entry = await session.scalar(select(RouteCache))
    assert entry is not None
    assert entry.distance_m == 2_000
    assert entry.expires_at == clock.now() + TTL


async def test_the_cache_wraps_the_provider_name(session: AsyncSession) -> None:
    clock = FixedClock(datetime(2026, 12, 7, 9, tzinfo=UTC))
    assert cached(session, MockRoutingProvider(), clock).name == "mock"
    with pytest.raises(ValueError, match="two waypoints"):
        await cached(session, MockRoutingProvider(), clock).route([KOELN], VAN)
