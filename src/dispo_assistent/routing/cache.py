"""Route cache in table `route_cache` (ARCHITECTURE 13, DATA_MODEL 3.15).

`CachedRoutingProvider` wraps a provider for one database session: a fresh entry answers without
a call; otherwise the provider is asked and a route or a "no route" answer is stored until
`expires_at` (`routing.cache_ttl_hours`). Failures (PROVIDER_ERROR, NOT_CONFIGURED) are never
stored, so the next Takt asks again. The key is the waypoint sequence (coordinates rounded to
six decimals, about 0.1 m), the profile and the provider.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.core.clock import Clock
from dispo_assistent.core.ids import new_id
from dispo_assistent.core.schemas import GeoPoint
from dispo_assistent.geo.shapes import line_expression
from dispo_assistent.routing.mock import check_waypoints
from dispo_assistent.routing.models import RouteCache
from dispo_assistent.routing.protocols import RoutingProvider
from dispo_assistent.routing.schemas import (
    Route,
    RouteLeg,
    RouteResult,
    RouteUnavailable,
    RoutingProfile,
    UnavailableReason,
)

COORDINATE_DECIMALS = 6


def _sha256(value: Any) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def waypoint_key(waypoints: Sequence[GeoPoint]) -> list[list[float]]:
    return [
        [round(point.longitude, COORDINATE_DECIMALS), round(point.latitude, COORDINATE_DECIMALS)]
        for point in waypoints
    ]


def waypoints_hash(waypoints: Sequence[GeoPoint]) -> str:
    return _sha256(waypoint_key(waypoints))


def profile_hash(profile: RoutingProfile) -> str:
    return _sha256(profile.model_dump(mode="json"))


def _cached_result(provider: str, row: Any) -> RouteResult:
    entry: RouteCache = row.RouteCache
    if entry.distance_m is None or entry.duration_s is None or entry.legs is None:
        return RouteUnavailable(provider=provider, reason=UnavailableReason.NO_ROUTE)
    coordinates = json.loads(row.geojson)["coordinates"]
    return Route(
        provider=provider,
        distance_m=entry.distance_m,
        duration_s=entry.duration_s,
        legs=tuple(RouteLeg.model_validate(leg) for leg in entry.legs),
        line=tuple(GeoPoint(longitude=x, latitude=y) for x, y, *_ in coordinates),
    )


class CachedRoutingProvider:
    """A `RoutingProvider` that looks into `route_cache` first; counts calls and cache hits."""

    def __init__(
        self, session: AsyncSession, provider: RoutingProvider, *, clock: Clock, ttl: timedelta
    ) -> None:
        self._session = session
        self._provider = provider
        self._clock = clock
        self._ttl = ttl
        self.provider_calls = 0
        self.cache_hits = 0

    @property
    def name(self) -> str:
        return self._provider.name

    async def route(self, waypoints: Sequence[GeoPoint], profile: RoutingProfile) -> RouteResult:
        points = check_waypoints(waypoints)
        key = (waypoints_hash(points), profile_hash(profile), self._provider.name)
        now = self._clock.now()
        row = (
            await self._session.execute(
                select(RouteCache, func.ST_AsGeoJSON(RouteCache.line).label("geojson")).where(
                    RouteCache.waypoints_hash == key[0],
                    RouteCache.profile_hash == key[1],
                    RouteCache.provider == key[2],
                    RouteCache.expires_at > now,
                )
            )
        ).one_or_none()
        if row is not None:
            self.cache_hits += 1
            return _cached_result(self._provider.name, row)

        self.provider_calls += 1
        result = await self._provider.route(points, profile)
        if isinstance(result, Route):
            await self._store(points, key, result, now=now)
        elif result.reason is UnavailableReason.NO_ROUTE:
            await self._store(points, key, None, now=now)
        return result

    async def _store(
        self,
        points: Sequence[GeoPoint],
        key: tuple[str, str, str],
        route: Route | None,
        *,
        now: datetime,
    ) -> None:
        values: dict[str, Any] = {
            "waypoints": waypoint_key(points),
            "distance_m": route.distance_m if route is not None else None,
            "duration_s": route.duration_s if route is not None else None,
            "legs": (
                [leg.model_dump(mode="json") for leg in route.legs] if route is not None else None
            ),
            "line": line_expression(route.line) if route is not None else None,
            "profile_supported": True,
            "computed_at": now,
            "expires_at": now + self._ttl,
        }
        statement = insert(RouteCache).values(
            id=new_id(), waypoints_hash=key[0], profile_hash=key[1], provider=key[2], **values
        )
        await self._session.execute(
            statement.on_conflict_do_update(
                index_elements=[
                    RouteCache.waypoints_hash,
                    RouteCache.profile_hash,
                    RouteCache.provider,
                ],
                set_={name: getattr(statement.excluded, name) for name in values},
            )
        )


async def cached_routes(
    session: AsyncSession,
    requests: Sequence[Sequence[GeoPoint]],
    profile: RoutingProfile,
    *,
    now: datetime,
) -> dict[tuple[GeoPoint, ...], RouteResult]:
    """Read only: the fresh cache entries for these waypoint sequences, of any provider (the
    newest per sequence). Asks no provider and stores nothing; the preview of the settings page
    uses it (WP 2.8, I114). A sequence without an entry is missing from the answer."""
    keys = {waypoints_hash(points): tuple(points) for points in requests}
    if not keys:
        return {}
    rows = (
        await session.execute(
            select(RouteCache, func.ST_AsGeoJSON(RouteCache.line).label("geojson"))
            .where(
                RouteCache.waypoints_hash.in_(list(keys)),
                RouteCache.profile_hash == profile_hash(profile),
                RouteCache.expires_at > now,
            )
            .order_by(RouteCache.computed_at, RouteCache.id)
        )
    ).all()
    found: dict[tuple[GeoPoint, ...], RouteResult] = {}
    for row in rows:  # oldest first: the newest entry of a sequence wins
        entry: RouteCache = row.RouteCache
        found[keys[entry.waypoints_hash]] = _cached_result(entry.provider, row)
    return found
