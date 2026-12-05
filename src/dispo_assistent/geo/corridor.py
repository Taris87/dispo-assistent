"""PostGIS pre-filter of the corridor (ARCHITECTURE 8, stage 2): distance and direction.

The query measures, the matching rules decide: distances to the gap line in metres on the
spheroid (`geography`) and the position of each point along the line as a fraction from 0 (gap
start) to 1 (gap end). Straight-line distance serves only this pre-filter, never as kilometres
(RULES.md rule 4).
"""

from __future__ import annotations

from typing import Any

from geoalchemy2 import Geography
from sqlalchemy import cast, func
from sqlalchemy.sql.elements import Label


def corridor_columns(line: Any, pickup: Any, delivery: Any) -> tuple[Label[Any], ...]:
    """Four labelled columns for a SELECT: pickup/delivery distance (m) and fraction (0..1)."""
    line_geography = cast(line, Geography)
    return (
        func.ST_Distance(line_geography, cast(pickup, Geography)).label("pickup_distance_m"),
        func.ST_Distance(line_geography, cast(delivery, Geography)).label("delivery_distance_m"),
        func.ST_LineLocatePoint(line, pickup).label("pickup_fraction"),
        func.ST_LineLocatePoint(line, delivery).label("delivery_fraction"),
    )
