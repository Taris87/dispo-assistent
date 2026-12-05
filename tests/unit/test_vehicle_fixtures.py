"""Seed vehicles are invented (RULES.md rule 5) and complete enough for the tracer bullet."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from dispo_assistent.vehicles.fixtures import load_vehicle_fixtures
from dispo_assistent.vehicles.schemas import BodyType, VehicleClass, VehicleSeed

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "fixtures" / "vehicles"
SAMPLE_POSTAL_CODES = {"20095", "20457", "80331", "10115", "50667", "60311", "70173", "40213"}


def test_two_invented_vehicles_are_defined() -> None:
    vehicles = load_vehicle_fixtures(FIXTURES)
    assert len(vehicles) == 2
    assert [v.label for v in vehicles] == ["TEST-01", "TEST-02"]
    for vehicle in vehicles:
        assert vehicle.plate.startswith("XX-TS ")
        assert vehicle.countries == ["DE"]
        assert vehicle.home_location is not None
        assert vehicle.home_location.country == "DE"
        assert vehicle.home_location.postal_code in SAMPLE_POSTAL_CODES


def test_fixtures_leave_unconfirmed_values_unknown() -> None:
    vehicles = {v.label: v for v in load_vehicle_fixtures(FIXTURES)}
    assert vehicles["TEST-01"].vehicle_class is VehicleClass.VAN
    assert vehicles["TEST-01"].body_type is BodyType.BOX
    assert vehicles["TEST-01"].tzgm_kg == 3500
    assert vehicles["TEST-01"].payload_kg is not None
    assert vehicles["TEST-02"].payload_kg is None, "unknown stays unknown"
    assert vehicles["TEST-02"].has_tail_lift is None


def test_seed_schema_rejects_unknown_enum_values_and_extra_fields() -> None:
    with pytest.raises(ValidationError):
        VehicleSeed.model_validate(
            {"plate": "XX-TS 009", "label": "TEST-09", "vehicle_class": "BUS"}
        )
    with pytest.raises(ValidationError):
        VehicleSeed.model_validate(
            {"plate": "XX-TS 009", "label": "TEST-09", "vehicle_class": "VAN", "driver": "x"}
        )
