"""Invented seed vehicles from `fixtures/vehicles/*.yaml` (RULES.md rule 5)."""

from __future__ import annotations

from pathlib import Path

import yaml

from dispo_assistent.vehicles.schemas import VehicleSeed

DEFAULT_FIXTURES_DIR = Path("fixtures") / "vehicles"


def load_vehicle_fixtures(directory: Path = DEFAULT_FIXTURES_DIR) -> list[VehicleSeed]:
    """One vehicle per YAML file, in file-name order."""
    vehicles: list[VehicleSeed] = []
    for path in sorted(directory.glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        vehicles.append(VehicleSeed.model_validate(data))
    return vehicles
