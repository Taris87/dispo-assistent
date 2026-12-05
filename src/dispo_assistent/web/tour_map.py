"""The map of a main tour without map tiles (E2, J68; SECURITY 4.12): an own SVG drawing.

Pure. Points are projected equirectangularly around the middle latitude (good enough for a
country) and fitted into a fixed frame, north up. Drawn are only lines and places the system
knows: the route line of the routing provider (RULES.md rule 4: no straight line instead of a
missing route), the gap lines with the corridor as a band of twice the corridor distance, the
stops, the hits at their loading places and a few large German cities for orientation. Nothing is
loaded from another source; the page draws it with SVG attributes only (no inline styles, CSP).

The first view fits the tour (at least 20 km around a single place) and names the places of the
tour; a scale bar with a round length goes with it. In the browser the map can be zoomed and moved
(app.js): markers carry their position so that they keep their size, and the reference cities
reach beyond the frame as far as one may zoom out (WP 2.8 follow-up, OPEN_QUESTIONS I121).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from dispo_assistent.core.schemas import GeoPoint

WIDTH = 640
HEIGHT = 420
PADDING = 44
LEGEND_SPACE = 44  # the legend lies over the lower edge of the map on wide screens
KM_PER_DEGREE = 111.32  # one degree of latitude
MIN_SPAN_KM = 20  # a single place is shown with this much around it
MAX_SCALE_PX = 120  # the scale bar is at most this long
# Round lengths of the scale bar in km, from 10 m to 1000 km.
SCALE_STEPS_KM = (0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000)
# Germany, when nothing is known yet: (west, south, east, north).
GERMANY = (5.9, 47.3, 15.0, 55.0)
# Large German cities as orientation, like the grey dots of the mockup. Public geography, no
# real places (RULES.md rule 5).
REFERENCE_CITIES: tuple[tuple[str, float, float], ...] = (
    ("Kiel", 10.13, 54.32),
    ("Hamburg", 9.99, 53.55),
    ("Rostock", 12.10, 54.09),
    ("Bremen", 8.80, 53.08),
    ("Hannover", 9.73, 52.37),
    ("Berlin", 13.40, 52.52),
    ("Magdeburg", 11.63, 52.13),
    ("Münster", 7.63, 51.96),
    ("Dortmund", 7.47, 51.51),
    ("Kassel", 9.48, 51.31),
    ("Leipzig", 12.37, 51.34),
    ("Dresden", 13.74, 51.05),
    ("Köln", 6.96, 50.94),
    ("Erfurt", 11.03, 50.98),
    ("Frankfurt", 8.68, 50.11),
    ("Mainz", 8.27, 50.00),
    ("Würzburg", 9.95, 49.79),
    ("Mannheim", 8.47, 49.49),
    ("Nürnberg", 11.08, 49.45),
    ("Saarbrücken", 7.00, 49.24),
    ("Regensburg", 12.10, 49.01),
    ("Stuttgart", 9.18, 48.78),
    ("Augsburg", 10.90, 48.37),
    ("München", 11.58, 48.14),
    ("Freiburg", 7.85, 47.99),
)


@dataclass(frozen=True)
class MapInput:
    route: Sequence[GeoPoint] | None
    stops: Sequence[GeoPoint | None]
    corridor_km: float
    gaps: Sequence[Sequence[GeoPoint]] = ()
    hits: Sequence[GeoPoint | None] = ()
    places: Sequence[tuple[str, GeoPoint | None]] = ()  # names of the tour's places


@dataclass(frozen=True)
class MapStop:
    x: float
    y: float
    kind: str  # start, end or via


@dataclass(frozen=True)
class MapPin:
    number: int
    x: float
    y: float


@dataclass(frozen=True)
class MapCity:
    name: str
    x: float
    y: float
    anchor: str = "start"  # "end": the name stands left of its marker (near the right edge)


RIGHT_NAMES = WIDTH * 0.75  # from here on a name stands left of its marker


def _city(name: str, x: float, y: float) -> MapCity:
    return MapCity(name=name, x=x, y=y, anchor="end" if x > RIGHT_NAMES else "start")


@dataclass(frozen=True)
class ScaleBar:
    km: float
    px: float
    text: str


@dataclass(frozen=True)
class TourMap:
    route: str | None
    corridors: tuple[str, ...]
    corridor_width: float
    px_per_km: float
    stops: tuple[MapStop, ...]
    pins: tuple[MapPin, ...]
    cities: tuple[MapCity, ...]
    label: str
    places: tuple[MapCity, ...] = ()
    scale: ScaleBar | None = None
    width: int = WIDTH
    height: int = HEIGHT

    @property
    def route_known(self) -> bool:
        return self.route is not None


class _Projection:
    """Longitude scaled by cos(middle latitude), latitude upside down, fitted into the frame."""

    def __init__(self, points: Sequence[GeoPoint]) -> None:
        if points:
            west = min(p.longitude for p in points)
            east = max(p.longitude for p in points)
            south = min(p.latitude for p in points)
            north = max(p.latitude for p in points)
        else:
            west, south, east, north = GERMANY
        self.cos = math.cos(math.radians((south + north) / 2))
        min_span = MIN_SPAN_KM / KM_PER_DEGREE
        width = (east - west) * self.cos
        height = north - south
        if max(width, height) < min_span:  # a single place or a very short tour
            width = height = min_span
        # A line straight east-west or north-south has no extent across it.
        width, height = max(width, min_span / 10), max(height, min_span / 10)
        usable_height = HEIGHT - 2 * PADDING - LEGEND_SPACE
        self.scale = min((WIDTH - 2 * PADDING) / width, usable_height / height)
        centre_x = (west + east) / 2 * self.cos
        centre_y = (south + north) / 2
        self.offset_x = WIDTH / 2 - centre_x * self.scale
        self.offset_y = (HEIGHT - LEGEND_SPACE) / 2 + centre_y * self.scale

    def xy(self, point: GeoPoint) -> tuple[float, float]:
        return (
            round(point.longitude * self.cos * self.scale + self.offset_x, 1),
            round(self.offset_y - point.latitude * self.scale, 1),
        )

    @property
    def px_per_km(self) -> float:
        return self.scale / KM_PER_DEGREE


def _path(projection: _Projection, line: Sequence[GeoPoint]) -> str:
    parts = []
    for index, point in enumerate(line):
        x, y = projection.xy(point)
        parts.append(f"{'M' if index == 0 else 'L'}{x:g} {y:g}")
    return " ".join(parts)


def _near(x: float, y: float) -> bool:
    """Inside the frame or as far around it as zooming out shows (a third of the scale)."""
    return -WIDTH <= x <= 2 * WIDTH and -HEIGHT <= y <= 2 * HEIGHT


def _length(km: float) -> str:
    if km < 1:
        return f"{round(km * 1000)} m"
    return f"{km:g} km"


def scale_bar(px_per_km: float) -> ScaleBar:
    """The longest round length that fits into MAX_SCALE_PX (the shortest step at most)."""
    fitting = [km for km in SCALE_STEPS_KM if km * px_per_km <= MAX_SCALE_PX]
    km = fitting[-1] if fitting else SCALE_STEPS_KM[0]
    return ScaleBar(km=km, px=round(km * px_per_km, 1), text=_length(km))


def build_map(data: MapInput) -> TourMap:
    """Everything the page needs to draw the map of one tour."""
    known_stops = [stop for stop in data.stops if stop is not None]
    known_hits = [hit for hit in data.hits if hit is not None]
    every = [*(data.route or ()), *known_stops, *(p for gap in data.gaps for p in gap), *known_hits]
    projection = _Projection(every)
    stops = []
    for index, stop in enumerate(known_stops):
        x, y = projection.xy(stop)
        last = len(known_stops) - 1
        kind = "start" if index == 0 else "end" if index == last else "via"
        stops.append(MapStop(x=x, y=y, kind=kind))
    pins = []
    for number, hit in enumerate(data.hits, start=1):
        if hit is not None:
            x, y = projection.xy(hit)
            pins.append(MapPin(number=number, x=x, y=y))
    cities = []
    for name, longitude, latitude in REFERENCE_CITIES:
        x, y = projection.xy(GeoPoint(longitude=longitude, latitude=latitude))
        if _near(x, y):
            cities.append(_city(name, x, y))
    places: dict[str, MapCity] = {}
    for name, point in data.places:
        if point is not None and name not in places:
            x, y = projection.xy(point)
            places[name] = _city(name, x, y)
    hits = len(data.hits)
    corridor = f"{data.corridor_km:g}"
    return TourMap(
        route=_path(projection, data.route) if data.route else None,
        corridors=tuple(_path(projection, gap) for gap in data.gaps if len(gap) > 1),
        corridor_width=round(2 * data.corridor_km * projection.px_per_km, 1),
        px_per_km=projection.px_per_km,
        stops=tuple(stops),
        pins=tuple(pins),
        cities=tuple(cities),
        label=(f"Karte der Haupttour mit Route, Suchkorridor {corridor} km und {hits} Treffer"),
        places=tuple(places.values()),
        scale=scale_bar(projection.px_per_km),
    )
