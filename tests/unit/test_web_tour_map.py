"""The tour map without tiles (E2): own drawing of route, corridor and hits (WP 2.3)."""

from __future__ import annotations

import re

import pytest

from dispo_assistent.core.schemas import GeoPoint
from dispo_assistent.web.tour_map import (
    HEIGHT,
    KM_PER_DEGREE,
    LEGEND_SPACE,
    MAX_SCALE_PX,
    PADDING,
    WIDTH,
    MapInput,
    build_map,
    scale_bar,
)

HAMBURG = GeoPoint(longitude=9.99, latitude=53.55)
KOELN = GeoPoint(longitude=6.96, latitude=50.94)
KASSEL = GeoPoint(longitude=9.48, latitude=51.31)
MUENCHEN = GeoPoint(longitude=11.58, latitude=48.14)


def numbers(path: str) -> list[float]:
    return [float(value) for value in re.findall(r"-?\d+(?:\.\d+)?", path)]


def test_the_drawing_fits_into_the_frame_with_north_up() -> None:
    drawing = build_map(
        MapInput(route=(HAMBURG, KASSEL, KOELN), stops=(HAMBURG, KOELN), corridor_km=30)
    )

    assert drawing.route is not None
    xs, ys = numbers(drawing.route)[0::2], numbers(drawing.route)[1::2]
    assert all(PADDING - 0.1 <= x <= WIDTH - PADDING + 0.1 for x in xs)
    assert all(PADDING - 0.1 <= y <= HEIGHT - PADDING - LEGEND_SPACE + 0.1 for y in ys)
    start, end = drawing.stops
    assert start.y < end.y  # Hamburg lies north of Köln
    assert start.x > end.x  # and east of it
    assert (start.kind, end.kind) == ("start", "end")


def test_the_route_is_a_path_through_its_points() -> None:
    drawing = build_map(MapInput(route=(HAMBURG, KASSEL, KOELN), stops=(), corridor_km=30))

    assert drawing.route is not None
    assert drawing.route.startswith("M")
    assert drawing.route.count("L") == 2


def test_without_a_route_nothing_is_drawn_in_its_place() -> None:
    drawing = build_map(MapInput(route=None, stops=(HAMBURG, KOELN), corridor_km=30))

    assert drawing.route is None
    assert not drawing.route_known
    assert len(drawing.stops) == 2


def test_the_corridor_is_as_wide_as_twice_the_distance_in_km() -> None:
    drawing = build_map(
        MapInput(route=(HAMBURG, KOELN), stops=(), gaps=((KOELN, HAMBURG),), corridor_km=30)
    )

    (corridor,) = drawing.corridors
    assert corridor.startswith("M")
    assert drawing.corridor_width == pytest.approx(2 * 30 * drawing.px_per_km, abs=0.05)
    assert drawing.px_per_km > 0


def test_pins_carry_the_number_of_their_hit() -> None:
    drawing = build_map(
        MapInput(route=(HAMBURG, KOELN), stops=(), hits=(KASSEL, None, KOELN), corridor_km=30)
    )

    assert [pin.number for pin in drawing.pins] == [1, 3]  # the hit without a place has no pin


def test_only_the_reference_cities_near_the_frame_are_drawn() -> None:
    north = build_map(MapInput(route=(HAMBURG, KASSEL), stops=(), corridor_km=30))
    names = {city.name for city in north.cities}

    assert "Hannover" in names
    assert all(-WIDTH <= city.x <= 2 * WIDTH for city in north.cities)


def test_an_empty_map_shows_germany() -> None:
    drawing = build_map(MapInput(route=None, stops=(None,), corridor_km=30))

    assert drawing.stops == ()
    assert {"Hamburg", "München"} <= {city.name for city in drawing.cities}


def test_a_single_place_is_not_zoomed_in_endlessly() -> None:
    drawing = build_map(MapInput(route=None, stops=(KOELN,), corridor_km=30))

    shown_km = (WIDTH - 2 * PADDING) / drawing.px_per_km
    assert 20 <= shown_km <= 40


def test_kilometres_per_degree_of_latitude() -> None:
    assert pytest.approx(111.32) == KM_PER_DEGREE


def test_the_label_names_the_parts() -> None:
    drawing = build_map(
        MapInput(route=(HAMBURG, MUENCHEN), stops=(), hits=(KASSEL,), corridor_km=25)
    )
    assert drawing.label == "Karte der Haupttour mit Route, Suchkorridor 25 km und 1 Treffer"


# --- WP 2.8 follow-up: the view fits the tour, names its places, has a scale and can zoom -------

BOCHUM = GeoPoint(longitude=7.2162, latitude=51.4818)
DUISBURG = GeoPoint(longitude=6.7623, latitude=51.4344)
ESSEN = GeoPoint(longitude=7.0116, latitude=51.4556)


def test_a_short_tour_fills_the_frame() -> None:
    drawing = build_map(
        MapInput(route=(BOCHUM, DUISBURG), stops=(BOCHUM, DUISBURG), corridor_km=30)
    )

    shown_km = (WIDTH - 2 * PADDING) / drawing.px_per_km
    assert shown_km < 40  # about 32 km between Bochum and Duisburg
    start, end = drawing.stops
    assert start.x - end.x >= 0.9 * (WIDTH - 2 * PADDING)


def test_the_places_of_the_tour_are_named_once_at_their_marker() -> None:
    drawing = build_map(
        MapInput(
            route=(BOCHUM, DUISBURG),
            stops=(BOCHUM, DUISBURG),
            corridor_km=30,
            gaps=((DUISBURG, ESSEN),),
            places=(
                ("Bochum", BOCHUM),
                ("Duisburg", DUISBURG),
                ("Duisburg", DUISBURG),
                ("Essen", ESSEN),
                ("unbekannt", None),
            ),
        )
    )

    assert [place.name for place in drawing.places] == ["Bochum", "Duisburg", "Essen"]
    start, end = drawing.stops
    assert (drawing.places[0].x, drawing.places[0].y) == (start.x, start.y)
    assert (drawing.places[1].x, drawing.places[1].y) == (end.x, end.y)


def test_reference_cities_reach_beyond_the_frame_for_zooming_out() -> None:
    drawing = build_map(MapInput(route=(BOCHUM, DUISBURG), stops=(), corridor_km=30))
    names = {city.name for city in drawing.cities}

    assert "Dortmund" in names  # outside the first view, inside when zoomed out
    assert "Hamburg" not in names
    assert all(
        -WIDTH <= city.x <= 2 * WIDTH and -HEIGHT <= city.y <= 2 * HEIGHT for city in drawing.cities
    )


@pytest.mark.parametrize(
    ("px_per_km", "km", "text"),
    [
        (1.0, 100, "100 km"),
        (0.5, 200, "200 km"),
        (14.0, 5, "5 km"),
        (60.0, 2, "2 km"),
        (300.0, 0.2, "200 m"),
        (2000.0, 0.05, "50 m"),
    ],
)
def test_the_scale_bar_has_a_round_length(px_per_km: float, km: float, text: str) -> None:
    bar = scale_bar(px_per_km)

    assert bar.km == pytest.approx(km)
    assert bar.text == text
    assert bar.px == pytest.approx(km * px_per_km)
    assert bar.px <= MAX_SCALE_PX


def test_the_map_carries_its_scale_bar() -> None:
    drawing = build_map(MapInput(route=(BOCHUM, DUISBURG), stops=(), corridor_km=30))

    assert drawing.scale == scale_bar(drawing.px_per_km)
    assert drawing.scale.text == "5 km"


def test_a_tour_straight_east_west_still_has_a_height() -> None:
    west, east = GeoPoint(longitude=7.0, latitude=50.0), GeoPoint(longitude=8.0, latitude=50.0)
    drawing = build_map(MapInput(route=(west, east), stops=(west, east), corridor_km=30))

    start, end = drawing.stops
    assert start.y == end.y
    assert end.x - start.x == pytest.approx(WIDTH - 2 * PADDING, abs=0.2)


def test_names_near_the_right_edge_stand_left_of_their_marker() -> None:
    drawing = build_map(
        MapInput(
            route=(BOCHUM, DUISBURG),
            stops=(BOCHUM, DUISBURG),
            corridor_km=30,
            places=(("Bochum", BOCHUM), ("Duisburg", DUISBURG)),
        )
    )

    east, west = drawing.places
    assert (east.name, east.anchor) == ("Bochum", "end")  # at the right edge
    assert (west.name, west.anchor) == ("Duisburg", "start")
    assert all(city.anchor in ("start", "end") for city in drawing.cities)
