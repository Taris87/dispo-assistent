"""Vehicle enumerations, the seed schema and the input of the web form (DATA_MODEL 3.1, 4.3)."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from dispo_assistent.core.schemas import GeoPoint, Location


class VehicleClass(StrEnum):
    VAN = "VAN"
    TRUCK = "TRUCK"
    OTHER = "OTHER"


class BodyType(StrEnum):
    BOX = "BOX"
    CURTAIN = "CURTAIN"
    PANEL_VAN = "PANEL_VAN"
    FLATBED = "FLATBED"
    OTHER = "OTHER"


class Equipment(StrEnum):
    TAIL_LIFT = "TAIL_LIFT"
    LOADING_CRANE = "LOADING_CRANE"
    ADR = "ADR"
    STRAPS = "STRAPS"
    HAND_TRUCK = "HAND_TRUCK"
    RAMP = "RAMP"
    FIRE_EXTINGUISHER = "FIRE_EXTINGUISHER"
    PALLET_JACK = "PALLET_JACK"


# Items with their own three-valued column (DATA_MODEL 3.1). The column decides; the `equipment`
# list carries such an item exactly when its column is true (matching.rules.equipment_state).
EQUIPMENT_COLUMNS: dict[Equipment, str] = {
    Equipment.TAIL_LIFT: "has_tail_lift",
    Equipment.LOADING_CRANE: "has_loading_crane",
    Equipment.ADR: "adr_equipped",
}
LIST_EQUIPMENT = tuple(item for item in Equipment if item not in EQUIPMENT_COLUMNS)


@dataclass(frozen=True)
class Bounds[N: (int, Decimal)]:
    """Plausibility limits of an input value, both inclusive (validation, RULES.md rule 2)."""

    minimum: N
    maximum: N


# Validation of what a person types (OPEN_QUESTIONS I74): wide enough for every real vehicle,
# narrow enough to catch a slip of the finger and to fit the integer columns.
MAX_WEIGHT_KG = 100_000
INT_BOUNDS: dict[str, Bounds[int]] = {
    "tzgm_kg": Bounds(1, MAX_WEIGHT_KG),
    "zgg_kg": Bounds(1, MAX_WEIGHT_KG),
    "curb_weight_kg": Bounds(1, MAX_WEIGHT_KG),
    "payload_kg": Bounds(0, MAX_WEIGHT_KG),
    "cargo_length_cm": Bounds(1, 5_000),
    "cargo_width_cm": Bounds(1, 5_000),
    "cargo_height_cm": Bounds(1, 5_000),
    "pallet_capacity_euro": Bounds(0, 100),
    "tail_lift_capacity_kg": Bounds(1, MAX_WEIGHT_KG),
}
LOADING_METERS_BOUNDS: Bounds[Decimal] = Bounds(Decimal("0.01"), Decimal("99.99"))
LOADING_METERS_PLACES = 2
LABEL_MAX_LENGTH = 40
POSTAL_CODE_MAX_LENGTH = 16
# Letters (also umlauts), digits, spaces, hyphens and dots; 2 to 20 characters, upper case.
PLATE_PATTERN = r"^[A-ZÄÖÜ0-9](?:[A-ZÄÖÜ0-9 .\-]{0,18}[A-ZÄÖÜ0-9])$"
COUNTRY_PATTERN = r"^[A-Z]{2}$"


class VehicleInput(BaseModel):
    """One vehicle as a person enters it in the web app (WP 2.2). `None` means unknown
    (RULES.md rule 3): an empty field never becomes 0 or false. `equipment` holds only items
    without their own column; the home location is a postal code that must exist in
    `postal_codes` (checked by the service)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    plate: str = Field(pattern=PLATE_PATTERN)
    label: str | None = Field(default=None, min_length=1, max_length=LABEL_MAX_LENGTH)
    vehicle_class: VehicleClass
    body_type: BodyType | None = None
    tzgm_kg: int | None = None
    zgg_kg: int | None = None
    curb_weight_kg: int | None = None
    payload_kg: int | None = None
    cargo_length_cm: int | None = None
    cargo_width_cm: int | None = None
    cargo_height_cm: int | None = None
    loading_meters: Decimal | None = None
    pallet_capacity_euro: int | None = None
    has_tail_lift: bool | None = None
    tail_lift_capacity_kg: int | None = None
    side_loading: bool | None = None
    has_loading_crane: bool | None = None
    adr_equipped: bool | None = None
    equipment: tuple[Equipment, ...] = ()
    home_country: str | None = Field(default=None, pattern=COUNTRY_PATTERN)
    home_postal_code: str | None = Field(
        default=None, min_length=1, max_length=POSTAL_CODE_MAX_LENGTH
    )
    home_city: str | None = Field(default=None, min_length=1)
    countries: tuple[str, ...] = Field(min_length=1)
    working_days: tuple[int, ...] | None = None
    is_active: bool

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        for name, bounds in INT_BOUNDS.items():
            value = getattr(self, name)
            if value is not None and not bounds.minimum <= value <= bounds.maximum:
                raise ValueError(f"{name} out of bounds")
        meters = self.loading_meters
        if meters is not None and not (
            LOADING_METERS_BOUNDS.minimum <= meters <= LOADING_METERS_BOUNDS.maximum
            and -int(meters.as_tuple().exponent) <= LOADING_METERS_PLACES
        ):
            raise ValueError("loading_meters out of bounds")
        if any(item in EQUIPMENT_COLUMNS for item in self.equipment):
            raise ValueError("equipment with its own column belongs in that column")
        if len(set(self.equipment)) != len(self.equipment):
            raise ValueError("equipment twice")
        if self.has_tail_lift is False and self.tail_lift_capacity_kg is not None:
            raise ValueError("tail lift capacity without a tail lift")
        if any(not re.match(COUNTRY_PATTERN, code) for code in self.countries):
            raise ValueError("country code")
        if len(set(self.countries)) != len(self.countries):
            raise ValueError("country twice")
        if self.working_days is not None and (
            not self.working_days
            or list(self.working_days) != sorted(set(self.working_days))
            or not all(1 <= day <= 7 for day in self.working_days)
        ):
            raise ValueError("working days are ISO weekdays, ordered, each once")
        if self.home_postal_code is None and self.home_city is not None:
            raise ValueError("a city needs its postal code")
        if self.home_postal_code is not None and self.home_country is None:
            raise ValueError("a postal code needs its country")
        return self


class VehicleProfile(BaseModel):
    """The vehicle as the domain core sees it. `None` means unknown (RULES.md rule 3)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: uuid.UUID
    plate: str
    body_type: BodyType | None
    tzgm_kg: int | None
    payload_kg: int | None
    loading_meters: Decimal | None
    curb_weight_kg: int | None = None  # empty weight; the weight light falls back to F.1 - payload
    cargo_length_cm: int | None = None
    cargo_width_cm: int | None = None
    cargo_height_cm: int | None = None
    equipment: tuple[Equipment, ...] = ()
    # Three-valued equipment from the vehicle's own columns; they win over the `equipment` list.
    has_tail_lift: bool | None = None
    has_loading_crane: bool | None = None
    adr_equipped: bool | None = None
    countries: tuple[str, ...]
    home_location: Location | None
    home_point: GeoPoint | None


class VehicleSeed(BaseModel):
    """An invented vehicle from `fixtures/vehicles/*.yaml`. `None` means unknown (rule 3)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    plate: str = Field(min_length=3)
    label: str = Field(min_length=1)
    vehicle_class: VehicleClass
    body_type: BodyType | None = None
    tzgm_kg: int | None = Field(default=None, gt=0)
    zgg_kg: int | None = Field(default=None, gt=0)
    curb_weight_kg: int | None = Field(default=None, gt=0)
    payload_kg: int | None = Field(default=None, ge=0)
    cargo_length_cm: int | None = Field(default=None, gt=0)
    cargo_width_cm: int | None = Field(default=None, gt=0)
    cargo_height_cm: int | None = Field(default=None, gt=0)
    loading_meters: Decimal | None = Field(default=None, gt=0, max_digits=5, decimal_places=2)
    pallet_capacity_euro: int | None = Field(default=None, ge=0)
    has_tail_lift: bool | None = None
    tail_lift_capacity_kg: int | None = Field(default=None, gt=0)
    side_loading: bool | None = None
    has_loading_crane: bool | None = None
    adr_equipped: bool | None = None
    equipment: list[Equipment] = Field(default_factory=list)
    home_location: Location | None = None
    countries: list[str] = Field(default_factory=lambda: ["DE"])
    working_days: list[int] | None = None
    is_active: bool = True
