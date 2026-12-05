"""Corridor pre-filter against a real PostGIS (ARCHITECTURE 18, WP 1.6 "Fertig wenn"):
distance to the gap line, direction along it, and the edge cases, with fixed lines and points."""

import math
from collections.abc import Sequence
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.core.schemas import GeoPoint
from dispo_assistent.geo.corridor import corridor_columns
from dispo_assistent.geo.shapes import line_expression, point_expression

pytestmark = [pytest.mark.geo, pytest.mark.integration]

# WGS 84: length of one degree of longitude at a latitude (metres).
_A = 6_378_137.0
_E2 = 0.00669438


def east(point: GeoPoint, metres: float) -> GeoPoint:
    """A point `metres` east of `point` on the same latitude."""
    phi = math.radians(point.latitude)
    degree = math.radians(1) * _A * math.cos(phi) / math.sqrt(1 - _E2 * math.sin(phi) ** 2)
    return GeoPoint(longitude=point.longitude + metres / degree, latitude=point.latitude)


def at(longitude: float, latitude: float) -> GeoPoint:
    return GeoPoint(longitude=longitude, latitude=latitude)


# A gap line running north along the meridian 10° E from 50° to 51° N (about 111 km).
NORTH = (at(10.0, 50.0), at(10.0, 51.0))


async def measure(
    session: AsyncSession, line: Sequence[GeoPoint], pickup: GeoPoint, delivery: GeoPoint
) -> Any:
    statement = select(
        *corridor_columns(
            line_expression(line), point_expression(pickup), point_expression(delivery)
        )
    )
    return (await session.execute(statement)).one()


async def test_points_on_the_line_have_no_distance_and_keep_their_order(
    session: AsyncSession,
) -> None:
    row = await measure(session, NORTH, at(10.0, 50.2), at(10.0, 50.8))
    assert row.pickup_distance_m == pytest.approx(0, abs=0.01)
    assert row.delivery_distance_m == pytest.approx(0, abs=0.01)
    assert row.pickup_fraction == pytest.approx(0.2, abs=0.001)
    assert row.delivery_fraction == pytest.approx(0.8, abs=0.001)


@pytest.mark.parametrize("metres", [1_000, 10_000, 30_000, 45_000])
async def test_the_distance_is_measured_in_metres_on_the_spheroid(
    session: AsyncSession, metres: int
) -> None:
    pickup = east(at(10.0, 50.3), metres)
    row = await measure(session, NORTH, pickup, at(10.0, 50.9))
    assert row.pickup_distance_m == pytest.approx(metres, rel=0.005)
    assert row.pickup_fraction == pytest.approx(0.3, abs=0.001)


async def test_unloading_before_loading_shows_in_the_fractions(session: AsyncSession) -> None:
    row = await measure(session, NORTH, at(10.0, 50.8), at(10.0, 50.2))
    assert row.pickup_fraction > row.delivery_fraction


async def test_the_same_place_for_loading_and_unloading_has_equal_fractions(
    session: AsyncSession,
) -> None:
    place = east(at(10.0, 50.5), 5_000)
    row = await measure(session, NORTH, place, place)
    assert row.pickup_fraction == row.delivery_fraction


async def test_points_beyond_the_ends_are_measured_to_the_end_points(
    session: AsyncSession,
) -> None:
    row = await measure(session, NORTH, at(10.0, 49.9), at(10.0, 51.2))
    assert row.pickup_fraction == 0
    assert row.delivery_fraction == 1
    assert row.pickup_distance_m == pytest.approx(11_120, rel=0.01)  # 0.1° of latitude
    assert row.delivery_distance_m == pytest.approx(22_250, rel=0.01)


async def test_the_direction_follows_a_bent_line(session: AsyncSession) -> None:
    """Gap line north, then east: a point on the eastern leg lies later than one on the north."""
    bent = (at(10.0, 50.0), at(10.0, 51.0), at(11.0, 51.0))
    row = await measure(session, bent, east(at(10.0, 50.5), 2_000), at(10.6, 51.0))
    assert row.pickup_fraction < row.delivery_fraction
    assert row.pickup_distance_m == pytest.approx(2_000, rel=0.005)
    # On the spheroid the eastern leg is a geodesic: it bulges north of the parallel 51° N
    # (about 114 m at 10.6° E). The measure is geodesic, which is what the corridor needs.
    assert 100 < row.delivery_distance_m < 130


async def test_a_point_near_a_corner_is_measured_to_the_closer_leg(session: AsyncSession) -> None:
    bent = (at(10.0, 50.0), at(10.0, 51.0), at(11.0, 51.0))
    corner_inside = at(10.05, 50.98)  # inside the bend: closer to the eastern leg
    row = await measure(session, bent, at(10.0, 50.1), corner_inside)
    # 0.02° of latitude (2,224 m) plus the geodesic bulge of the eastern leg near its start
    assert row.delivery_distance_m == pytest.approx(2_247, abs=5)
    assert row.delivery_distance_m < 3_500  # the northern leg is 0.05° (about 3.5 km) away
