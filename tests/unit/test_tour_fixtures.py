"""Invented seed tours (fixtures/tours) and the PostGIS expression helpers they rely on."""

from datetime import datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from dispo_assistent.core.schemas import GeoPoint, Location
from dispo_assistent.geo.shapes import line_expression, point_or_none
from dispo_assistent.tours.schemas import StopSeed, StopType, TourSeed
from dispo_assistent.vehicles.fixtures import load_vehicle_fixtures
from dispo_assistent.worker.tours import load_tour_fixtures

ROOT = Path(__file__).resolve().parents[2]


def test_reference_tours_match_the_mock_readme_and_the_seed_vehicles() -> None:
    tours = load_tour_fixtures(ROOT / "fixtures" / "tours")
    plates = {vehicle.plate for vehicle in load_vehicle_fixtures(ROOT / "fixtures" / "vehicles")}
    assert [(t.label, t.vehicle_plate) for t in tours] == [
        ("T-01", "XX-TS 001"),
        ("T-02", "XX-TS 002"),
    ]
    assert {t.vehicle_plate for t in tours} <= plates
    routes = [(t.stops[0].location.city, t.stops[-1].location.city) for t in tours]
    assert routes == [("Hamburg", "Köln"), ("München", "Berlin")]
    for tour in tours:
        assert [s.stop_type for s in tour.stops] == [StopType.PICKUP, StopType.DELIVERY]
        for stop in tour.stops:
            assert stop.window_start is not None
            assert stop.window_start.tzinfo is None  # local time of the reference week
            assert stop.window_start.date().isoformat() == "2026-12-07"


def stop(sequence: int) -> StopSeed:
    return StopSeed(
        sequence=sequence,
        stop_type=StopType.PICKUP,
        location=Location(country="DE", postal_code="20095", city="Hamburg"),
        window_start=datetime(2026, 12, 7, 6, 0),  # noqa: DTZ001 - local reference-week time
    )


def test_seed_stops_are_ordered_and_unique() -> None:
    tour = TourSeed(label="T-09", vehicle_plate="XX-TS 001", stops=(stop(2), stop(1)))
    assert [s.sequence for s in tour.stops] == [1, 2]
    with pytest.raises(ValidationError, match="unique"):
        TourSeed(label="T-09", vehicle_plate="XX-TS 001", stops=(stop(1), stop(1)))


def test_line_needs_two_points_and_missing_coordinates_give_no_point() -> None:
    with pytest.raises(ValueError, match="two points"):
        line_expression([GeoPoint(longitude=10.0, latitude=53.5)])
    assert point_or_none(None, 53.5) is None
    assert point_or_none(10.0, 53.5) == GeoPoint(longitude=10.0, latitude=53.5)
