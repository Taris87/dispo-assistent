"""Routing port, profile choice by F.1, the test mock and the provider before ORS."""

import uuid
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest

from dispo_assistent.core.config import Settings
from dispo_assistent.core.schemas import GeoPoint
from dispo_assistent.routing.factory import build_routing_provider
from dispo_assistent.routing.mock import MockRoutingProvider, NoRoutingProvider
from dispo_assistent.routing.profiles import profile_for
from dispo_assistent.routing.protocols import RoutingProvider
from dispo_assistent.routing.schemas import (
    ProfileKind,
    Route,
    RouteLeg,
    RouteUnavailable,
    RoutingProfile,
    UnavailableReason,
)
from dispo_assistent.vehicles.schemas import VehicleProfile

KOELN = GeoPoint(longitude=6.9542, latitude=50.9381)
HAMBURG = GeoPoint(longitude=9.9931, latitude=53.5503)
BREMEN = GeoPoint(longitude=8.8072, latitude=53.0758)
VAN = RoutingProfile(kind=ProfileKind.VAN)
LEG = RouteLeg(distance_m=1, duration_s=1)


def vehicle(**changes: Any) -> VehicleProfile:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "plate": "XX-TS 001",
        "body_type": "BOX",
        "tzgm_kg": 3500,
        "payload_kg": 1100,
        "loading_meters": Decimal("4.20"),
        "countries": ("DE",),
        "home_location": None,
        "home_point": None,
    }
    values.update(changes)
    return VehicleProfile(**values)


@pytest.mark.parametrize(
    ("tzgm_kg", "expected"),
    [
        (None, None),
        (2800, RoutingProfile(kind=ProfileKind.VAN)),
        (3500, RoutingProfile(kind=ProfileKind.VAN)),
        (3501, RoutingProfile(kind=ProfileKind.TRUCK, weight_kg=3501)),
        (7490, RoutingProfile(kind=ProfileKind.TRUCK, weight_kg=7490)),
    ],
)
def test_profile_follows_the_permissible_total_mass(
    tzgm_kg: int | None, expected: RoutingProfile | None
) -> None:
    assert profile_for(vehicle(tzgm_kg=tzgm_kg)) == expected


async def test_mock_routes_straight_through_the_waypoints_with_fixed_legs() -> None:
    mock = MockRoutingProvider(leg_distance_m=1000, leg_duration_s=60)
    assert isinstance(mock, RoutingProvider)
    route = await mock.route([KOELN, BREMEN, HAMBURG], VAN)
    assert route == Route(
        provider="mock",
        distance_m=2000,
        duration_s=120,
        legs=(RouteLeg(distance_m=1000, duration_s=60), RouteLeg(distance_m=1000, duration_s=60)),
        line=(KOELN, BREMEN, HAMBURG),
    )
    assert mock.calls == [((KOELN, BREMEN, HAMBURG), VAN)]


async def test_mock_returns_configured_results() -> None:
    unavailable = RouteUnavailable(provider="mock", reason=UnavailableReason.NO_ROUTE)
    mock = MockRoutingProvider(routes={(KOELN, HAMBURG): unavailable})
    assert await mock.route([KOELN, HAMBURG], VAN) == unavailable
    assert isinstance(await mock.route([HAMBURG, KOELN], VAN), Route)


@pytest.mark.parametrize("provider", [MockRoutingProvider(), NoRoutingProvider()])
async def test_a_route_needs_two_waypoints(provider: RoutingProvider) -> None:
    with pytest.raises(ValueError, match="two waypoints"):
        await provider.route([KOELN], VAN)


async def test_without_a_configured_provider_no_route_is_available(
    settings_factory: Callable[..., Settings],
) -> None:
    provider = build_routing_provider(settings_factory())
    assert isinstance(provider, NoRoutingProvider)
    assert provider.name == "none"
    assert await provider.route([KOELN, HAMBURG], VAN) == RouteUnavailable(
        provider="none", reason=UnavailableReason.NOT_CONFIGURED
    )


def test_routes_need_a_line_of_two_points() -> None:
    with pytest.raises(ValueError, match="at least 2"):
        Route(provider="mock", distance_m=1, duration_s=1, legs=(LEG,), line=(KOELN,))


def test_routes_need_at_least_one_leg() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        Route(provider="mock", distance_m=1, duration_s=1, legs=(), line=(KOELN, HAMBURG))
