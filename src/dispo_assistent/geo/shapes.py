"""PostGIS expressions for points and lines from `GeoPoint` values (SRID 4326)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import func

from dispo_assistent.core.schemas import GeoPoint
from dispo_assistent.db.base import SRID_WGS84


def point_expression(point: GeoPoint) -> Any:
    return func.ST_SetSRID(func.ST_MakePoint(point.longitude, point.latitude), SRID_WGS84)


def line_expression(points: Sequence[GeoPoint]) -> Any:
    if len(points) < 2:
        raise ValueError("a line needs at least two points")
    coordinates = ", ".join(f"{point.longitude!r} {point.latitude!r}" for point in points)
    return func.ST_GeomFromText(f"LINESTRING({coordinates})", SRID_WGS84)


def point_or_none(longitude: float | None, latitude: float | None) -> GeoPoint | None:
    """A point from ST_X / ST_Y results; None when the geometry is NULL."""
    if longitude is None or latitude is None:
        return None
    return GeoPoint(longitude=float(longitude), latitude=float(latitude))
