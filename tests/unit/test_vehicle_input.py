"""`VehicleInput` refuses what the form would never send (WP 2.2, OPEN_QUESTIONS I74, I75): a
second line of defence for every caller of the vehicle service besides the web form."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from dispo_assistent.vehicles.schemas import Equipment, VehicleClass, VehicleInput

VALID: dict[str, Any] = {
    "plate": "XX-TS 007",
    "vehicle_class": VehicleClass.VAN,
    "countries": ("DE",),
    "is_active": True,
}


def test_the_smallest_valid_input_leaves_everything_unknown() -> None:
    data = VehicleInput(**VALID)
    assert (data.payload_kg, data.has_tail_lift, data.working_days) == (None, None, None)


@pytest.mark.parametrize(
    "changes",
    [
        {"payload_kg": -1},
        {"tzgm_kg": 0},
        {"cargo_height_cm": 5001},
        {"pallet_capacity_euro": 101},
        {"loading_meters": Decimal("0")},
        {"loading_meters": Decimal("100")},
        {"loading_meters": Decimal("4.255")},
        {"equipment": (Equipment.TAIL_LIFT,)},
        {"equipment": (Equipment.STRAPS, Equipment.STRAPS)},
        {"has_tail_lift": False, "tail_lift_capacity_kg": 750},
        {"countries": ("DEU",)},
        {"countries": ("DE", "DE")},
        {"countries": ()},
        {"working_days": ()},
        {"working_days": (2, 1)},
        {"working_days": (1, 1)},
        {"working_days": (8,)},
        {"home_city": "Köln"},
        {"home_postal_code": "50667"},
        {"plate": "xx-ts 007"},
    ],
)
def test_inconsistent_input_is_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        VehicleInput(**{**VALID, **changes})
