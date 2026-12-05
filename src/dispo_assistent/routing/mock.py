"""Routing stand-ins: a deterministic mock for tests and the provider used before ORS exists.

`MockRoutingProvider` is a test double. Its distances are fixed numbers per leg, not geography,
and the factory never hands it to the running application.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from dispo_assistent.core.schemas import GeoPoint
from dispo_assistent.routing.schemas import (
    Route,
    RouteLeg,
    RouteResult,
    RouteUnavailable,
    RoutingProfile,
    UnavailableReason,
)

MOCK_PROVIDER = "mock"
NO_PROVIDER = "none"


def check_waypoints(waypoints: Sequence[GeoPoint]) -> tuple[GeoPoint, ...]:
    """The waypoints as a tuple; a route needs at least two."""
    points = tuple(waypoints)
    if len(points) < 2:
        raise ValueError("a route needs at least two waypoints")
    return points


class MockRoutingProvider:
    """Straight line through the waypoints with fixed distance and duration per leg.

    `routes` overrides the result for exact waypoint sequences, e.g. a `RouteUnavailable`.
    Every call is recorded in `calls`.
    """

    def __init__(
        self,
        *,
        leg_distance_m: int = 100_000,
        leg_duration_s: int = 3_600,
        routes: Mapping[tuple[GeoPoint, ...], RouteResult] | None = None,
    ) -> None:
        self._leg_distance_m = leg_distance_m
        self._leg_duration_s = leg_duration_s
        self._routes = dict(routes or {})
        self.calls: list[tuple[tuple[GeoPoint, ...], RoutingProfile]] = []

    @property
    def name(self) -> str:
        return MOCK_PROVIDER

    async def route(self, waypoints: Sequence[GeoPoint], profile: RoutingProfile) -> RouteResult:
        points = check_waypoints(waypoints)
        self.calls.append((points, profile))
        if points in self._routes:
            return self._routes[points]
        legs = tuple(
            RouteLeg(distance_m=self._leg_distance_m, duration_s=self._leg_duration_s)
            for _ in points[1:]
        )
        return Route(
            provider=MOCK_PROVIDER,
            distance_m=len(legs) * self._leg_distance_m,
            duration_s=len(legs) * self._leg_duration_s,
            legs=legs,
            line=points,
        )


class NoRoutingProvider:
    """Used while no routing provider is configured: every route is unavailable."""

    @property
    def name(self) -> str:
        return NO_PROVIDER

    async def route(self, waypoints: Sequence[GeoPoint], profile: RoutingProfile) -> RouteResult:
        check_waypoints(waypoints)
        del profile  # the answer is the same for every profile
        return RouteUnavailable(provider=NO_PROVIDER, reason=UnavailableReason.NOT_CONFIGURED)
