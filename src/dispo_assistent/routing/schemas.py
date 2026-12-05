"""Routing value objects (ARCHITECTURE 13). Kilometres and driving times exist only as `Route`
from a `RoutingProvider`; without a result there is `RouteUnavailable`, never an estimate
(RULES.md rule 4)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from dispo_assistent.core.schemas import GeoPoint


class ProfileKind(StrEnum):
    VAN = "VAN"  # technically permissible total mass (F.1) up to 3.5 t
    TRUCK = "TRUCK"  # above 3.5 t, with weight (and later dimensions)


class RoutingProfile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: ProfileKind
    weight_kg: int | None = Field(default=None, gt=0)


class RouteLeg(BaseModel):
    """The part of a route between two consecutive waypoints."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    distance_m: int = Field(ge=0)
    duration_s: int = Field(ge=0)


class Route(BaseModel):
    """A routed path through the waypoints: distance, duration, one leg per pair of consecutive
    waypoints (for detour and time windows from a single call) and the line (WGS 84)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: str = Field(min_length=1)
    distance_m: int = Field(ge=0)
    duration_s: int = Field(ge=0)
    legs: tuple[RouteLeg, ...] = Field(min_length=1)
    line: tuple[GeoPoint, ...] = Field(min_length=2)


class UnavailableReason(StrEnum):
    NOT_CONFIGURED = "NOT_CONFIGURED"  # no routing provider set up (no ORS_API_KEY)
    NO_ROUTE = "NO_ROUTE"  # the provider says there is no route: review case ROUTE_UNAVAILABLE
    PROVIDER_ERROR = "PROVIDER_ERROR"  # failure, timeout or call limit: retried at the next Takt


class RouteUnavailable(BaseModel):
    """A regular result, not an error: the caller turns it into ROUTE_UNAVAILABLE."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: str = Field(min_length=1)
    reason: UnavailableReason


RouteResult = Route | RouteUnavailable
