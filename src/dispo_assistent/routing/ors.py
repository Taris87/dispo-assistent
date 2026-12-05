"""OpenRouteService client (ARCHITECTURE 13), read only.

Hosted ORS answers at api.heigit.org/openrouteservice; api.openrouteservice.org is gone
since 24.11.2026 (HTTP 410). Keys stay valid (OPEN_QUESTIONS I46).

Only postal-code centres go out: the request body holds coordinates and, for the truck profile,
the vehicle weight; no address, plate or name (SECURITY T17, OPEN_QUESTIONS E5). The API key
travels in the `Authorization` header and is never logged.

A missing route is a regular result. ORS saying "no route" (internal codes 2004, 2009, 2010,
2017) is `RouteUnavailable(NO_ROUTE)` and becomes the review case ROUTE_UNAVAILABLE. Failures,
timeouts and call limits are `RouteUnavailable(PROVIDER_ERROR)`: the offer is evaluated again at
the next Takt (ARCHITECTURE 16). Server errors and transport failures are retried a few times
with exponential backoff; a call limit (429) is not, to respect it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

import httpx2
from pydantic import SecretStr

from dispo_assistent.core.errors import InvalidResponse
from dispo_assistent.core.logging import get_logger
from dispo_assistent.core.schemas import GeoPoint
from dispo_assistent.routing.mock import check_waypoints
from dispo_assistent.routing.schemas import (
    ProfileKind,
    Route,
    RouteLeg,
    RouteResult,
    RouteUnavailable,
    RoutingProfile,
    UnavailableReason,
)

ORS_PROVIDER = "ors"
DEFAULT_BASE_URL = "https://api.heigit.org/openrouteservice"

# ARCHITECTURE 13 / OPEN_QUESTIONS I46: van (F.1 up to 3.5 t) routes like a car, above that the
# truck profile with the permissible total mass as weight restriction (ORS expects tonnes).
ORS_PROFILES: Mapping[ProfileKind, str] = {
    ProfileKind.VAN: "driving-car",
    ProfileKind.TRUCK: "driving-hgv",
}

# Internal ORS error codes that mean "these points cannot be routed" rather than a failure.
NO_ROUTE_CODES = frozenset({2004, 2009, 2010, 2017})

TIMEOUT = httpx2.Timeout(15.0, connect=5.0)
RETRIES = 2
BACKOFF_SECONDS = 0.5

Sleep = Callable[[float], Awaitable[None]]

_log = get_logger("dispo_assistent.routing.ors")


def request_path(profile: RoutingProfile) -> str:
    return f"/v2/directions/{ORS_PROFILES[profile.kind]}/geojson"


def request_body(waypoints: Sequence[GeoPoint], profile: RoutingProfile) -> dict[str, Any]:
    """The JSON body: coordinates as [longitude, latitude], nothing that names a place.

    ORS (10.1) returns the legs (`segments`) only together with turn instructions, so they are
    asked for when there is more than one leg; with two waypoints the route is its only leg.
    """
    body: dict[str, Any] = {
        "coordinates": [[point.longitude, point.latitude] for point in waypoints],
        "instructions": len(waypoints) > 2,
    }
    if profile.kind is ProfileKind.TRUCK:
        options: dict[str, Any] = {"vehicle_type": "hgv"}
        if profile.weight_kg is not None:
            options["profile_params"] = {"restrictions": {"weight": profile.weight_kg / 1000}}
        body["options"] = options
    return body


def _number(value: object, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise InvalidResponse(f"{what} is not a number")
    if value < 0:
        raise InvalidResponse(f"{what} is negative")
    return float(value)


def parse_route(data: object, *, waypoints: int) -> Route:
    """A Route from an ORS GeoJSON answer; raises InvalidResponse for any other structure.

    ORS leaves out zero distances and durations (e.g. two identical points), so they default
    to 0. Without instructions ORS sends no `segments`; for two waypoints the whole route is
    the one leg. Elevation values in the coordinates are dropped.
    """
    try:
        feature = data["features"][0]  # type: ignore[index]
        properties = feature["properties"]
        summary = properties.get("summary", {})
        segments = properties.get("segments")
        coordinates = feature["geometry"]["coordinates"]
    except (KeyError, IndexError, TypeError, AttributeError) as error:
        raise InvalidResponse("not an ORS GeoJSON route") from error
    if segments is None and waypoints == 2:  # two waypoints, one leg: the whole route
        segments = [summary]
    if not isinstance(segments, list) or len(segments) != waypoints - 1:
        raise InvalidResponse("ORS returned a different number of legs than requested")
    if not isinstance(coordinates, list) or not coordinates:
        raise InvalidResponse("ORS returned no geometry")
    try:
        legs = tuple(
            RouteLeg(
                distance_m=round(_number(segment.get("distance", 0), "leg distance")),
                duration_s=round(_number(segment.get("duration", 0), "leg duration")),
            )
            for segment in segments
        )
        line = tuple(
            GeoPoint(longitude=float(position[0]), latitude=float(position[1]))
            for position in coordinates
        )
    except (AttributeError, IndexError, TypeError, ValueError) as error:
        raise InvalidResponse("ORS legs or geometry unreadable") from error
    if len(line) == 1:
        line = (line[0], line[0])  # identical start and end: a degenerate line of two points
    return Route(
        provider=ORS_PROVIDER,
        distance_m=round(_number(summary.get("distance", 0), "distance")),
        duration_s=round(_number(summary.get("duration", 0), "duration")),
        legs=legs,
        line=line,
    )


def error_code(response: httpx2.Response) -> int | None:
    """The internal ORS error code of an error answer, if it has one."""
    try:
        data = response.json()
    except ValueError:
        return None
    error = data.get("error") if isinstance(data, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, int) and not isinstance(code, bool) else None


class OrsProvider:
    """Routes over the hosted ORS (or an own instance at another base URL)."""

    def __init__(
        self,
        *,
        client: httpx2.AsyncClient,
        api_key: SecretStr,
        retries: int = RETRIES,
        backoff_seconds: float = BACKOFF_SECONDS,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._client = client
        self._api_key = api_key
        self._retries = retries
        self._backoff_seconds = backoff_seconds
        self._sleep = sleep

    @classmethod
    def create(cls, *, base_url: str, api_key: SecretStr) -> OrsProvider:
        """A provider with its own HTTP client (TLS verified); close it with `aclose`."""
        return cls(client=httpx2.AsyncClient(base_url=base_url, timeout=TIMEOUT), api_key=api_key)

    @property
    def name(self) -> str:
        return ORS_PROVIDER

    async def aclose(self) -> None:
        await self._client.aclose()

    def _unavailable(self, reason: UnavailableReason) -> RouteUnavailable:
        return RouteUnavailable(provider=ORS_PROVIDER, reason=reason)

    async def route(self, waypoints: Sequence[GeoPoint], profile: RoutingProfile) -> RouteResult:
        points = check_waypoints(waypoints)
        path = request_path(profile)
        body = request_body(points, profile)
        headers = {"Authorization": self._api_key.get_secret_value()}
        attempt = 0
        while True:
            retry = False
            try:
                response = await self._client.post(path, json=body, headers=headers)
            except httpx2.TransportError as error:  # timeouts included
                _log.warning("ors unreachable", error=type(error).__name__, attempt=attempt)
                retry = True
            else:
                if response.status_code == httpx2.codes.OK:
                    try:
                        return parse_route(response.json(), waypoints=len(points))
                    except (InvalidResponse, ValueError) as error:
                        _log.warning("ors answer unreadable", error=str(error))
                        return self._unavailable(UnavailableReason.PROVIDER_ERROR)
                code = error_code(response)
                if code in NO_ROUTE_CODES:
                    _log.info("ors found no route", status=response.status_code, ors_code=code)
                    return self._unavailable(UnavailableReason.NO_ROUTE)
                retry = response.status_code >= httpx2.codes.INTERNAL_SERVER_ERROR
                _log.warning(
                    "ors request failed",
                    status=response.status_code,
                    ors_code=code,
                    attempt=attempt,
                )
            if not retry or attempt >= self._retries:
                return self._unavailable(UnavailableReason.PROVIDER_ERROR)
            await self._sleep(self._backoff_seconds * 2**attempt)
            attempt += 1
