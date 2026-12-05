"""The routing port (ARCHITECTURE 13). Only postal-code centres go to a provider, no addresses."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from dispo_assistent.core.schemas import GeoPoint
from dispo_assistent.routing.schemas import RouteResult, RoutingProfile


@runtime_checkable
class RoutingProvider(Protocol):
    """Routes between at least two waypoints for a vehicle profile.

    Implementations: `MockRoutingProvider` (tests only), `NoRoutingProvider` (until the ORS client
    of WP 1.6). A missing result is `RouteUnavailable`, never an exception and never an estimate.
    """

    @property
    def name(self) -> str:
        """Provider name stored with every route (`route_provider`, `routing_provider`)."""
        ...

    async def route(self, waypoints: Sequence[GeoPoint], profile: RoutingProfile) -> RouteResult:
        """The route through `waypoints` in order, or `RouteUnavailable`."""
        ...
