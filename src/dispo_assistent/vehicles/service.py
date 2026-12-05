"""The service that changes vehicles from the web app (WP 2.2; DATA_MODEL 3.1; RULES.md rule 8).

Every change goes through here and writes exactly one audit event `VEHICLE_CHANGED` in the
caller's transaction, with the changed fields before and after. A field that the person left
empty is stored as NULL (unknown, rule 3). Each changed field gets its provenance in
`data_sources` (source WEB, time, person). The home location is a postal code from
`postal_codes`; its point comes from there, never from a typed coordinate. Saving without a
change writes nothing.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.audit import service as audit
from dispo_assistent.audit.schemas import ActorType, AuditEventType
from dispo_assistent.core.clock import Clock
from dispo_assistent.core.ids import new_id
from dispo_assistent.core.schemas import Location, LocationPrecision
from dispo_assistent.db.base import SRID_WGS84
from dispo_assistent.geo.repository import find_postal_code
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.vehicles.schemas import EQUIPMENT_COLUMNS, Equipment, VehicleInput

WEB_SOURCE = "WEB"
# Columns the form sets; `home_point` follows `home_location`.
FORM_COLUMNS = (
    "plate",
    "label",
    "vehicle_class",
    "body_type",
    "tzgm_kg",
    "zgg_kg",
    "curb_weight_kg",
    "payload_kg",
    "cargo_length_cm",
    "cargo_width_cm",
    "cargo_height_cm",
    "loading_meters",
    "pallet_capacity_euro",
    "has_tail_lift",
    "tail_lift_capacity_kg",
    "side_loading",
    "has_loading_crane",
    "adr_equipped",
    "equipment",
    "home_location",
    "countries",
    "working_days",
    "is_active",
)


class VehicleInputError(ValueError):
    """The input cannot be stored; one German message per field."""

    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__("vehicle input refused")
        self.errors = errors


@dataclass(frozen=True)
class VehicleChange:
    vehicle_id: uuid.UUID
    plate: str
    created: bool
    changes: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def changed(self) -> bool:
        return bool(self.changes)


@dataclass(frozen=True)
class _Home:
    location: dict[str, Any] | None
    longitude: float | None = None
    latitude: float | None = None


def stored_equipment(data: VehicleInput) -> list[str]:
    """The `equipment` list: the chosen items plus every item whose own column is true."""
    chosen = set(data.equipment)
    chosen.update(item for item, column in EQUIPMENT_COLUMNS.items() if getattr(data, column))
    return [item.value for item in Equipment if item in chosen]


async def _home(session: AsyncSession, data: VehicleInput) -> _Home:
    if data.home_postal_code is None or data.home_country is None:
        return _Home(location=None)
    hits = await find_postal_code(session, data.home_country, data.home_postal_code)
    if not hits:
        raise VehicleInputError(
            {
                "home_postal_code": (
                    f"Die PLZ {data.home_postal_code} ({data.home_country}) steht nicht in der "
                    "PLZ-Tabelle."
                )
            }
        )
    hit = hits[0]  # without a named place: the first by name, like the seed
    if data.home_city is not None:
        named = [h for h in hits if h.city.casefold() == data.home_city.casefold()]
        if not named:
            places = ", ".join(h.city for h in hits)
            raise VehicleInputError(
                {"home_city": f"Zur PLZ {data.home_postal_code} gehören nur: {places}."}
            )
        hit = named[0]
    location = Location(
        country=hit.country,
        postal_code=hit.postal_code,
        city=hit.city,
        precision=LocationPrecision.POSTAL_CODE,
    )
    return _Home(
        location=location.model_dump(mode="json"),
        longitude=hit.longitude,
        latitude=hit.latitude,
    )


def _columns(data: VehicleInput, home: _Home) -> dict[str, Any]:
    return {
        "plate": data.plate,
        "label": data.label,
        "vehicle_class": data.vehicle_class.value,
        "body_type": data.body_type.value if data.body_type is not None else None,
        "tzgm_kg": data.tzgm_kg,
        "zgg_kg": data.zgg_kg,
        "curb_weight_kg": data.curb_weight_kg,
        "payload_kg": data.payload_kg,
        "cargo_length_cm": data.cargo_length_cm,
        "cargo_width_cm": data.cargo_width_cm,
        "cargo_height_cm": data.cargo_height_cm,
        "loading_meters": data.loading_meters,
        "pallet_capacity_euro": data.pallet_capacity_euro,
        "has_tail_lift": data.has_tail_lift,
        "tail_lift_capacity_kg": data.tail_lift_capacity_kg,
        "side_loading": data.side_loading,
        "has_loading_crane": data.has_loading_crane,
        "adr_equipped": data.adr_equipped,
        "equipment": stored_equipment(data),
        "home_location": home.location,
        "countries": list(data.countries),
        "working_days": list(data.working_days) if data.working_days is not None else None,
        "is_active": data.is_active,
    }


def _same(name: str, before: Any, after: Any) -> bool:
    if name == "equipment":
        return sorted(before or []) == sorted(after or [])
    return bool(before == after)


def _json(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    return value


def _changes(before: dict[str, Any], after: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        name: {"before": _json(before[name]), "after": _json(after[name])}
        for name in FORM_COLUMNS
        if not _same(name, before[name], after[name])
    }


def _point(home: _Home) -> Any:
    if home.location is None:
        return None
    return func.ST_SetSRID(func.ST_MakePoint(home.longitude, home.latitude), SRID_WGS84)


async def _plate_taken(session: AsyncSession, plate: str, own_id: uuid.UUID | None) -> None:
    """Checked before writing; two people saving the same new plate in the same moment hit the
    unique constraint instead, and the page offers a reload (J70)."""
    statement = select(Vehicle.id).where(Vehicle.plate == plate)
    if own_id is not None:
        statement = statement.where(Vehicle.id != own_id)
    if await session.scalar(statement) is not None:
        raise VehicleInputError({"plate": f"Das Kennzeichen {plate} gibt es schon."})


async def _record(
    session: AsyncSession,
    clock: Clock,
    vehicle: Vehicle,
    person_id: uuid.UUID,
    *,
    created: bool,
    changes: dict[str, dict[str, Any]],
) -> VehicleChange:
    await audit.record(
        session,
        clock,
        event_type=AuditEventType.VEHICLE_CHANGED,
        actor_type=ActorType.WEB,
        actor_id=person_id,
        vehicle_id=vehicle.id,
        details={
            "source": WEB_SOURCE,
            "plate": vehicle.plate,
            "created": created,
            "changes": changes,
        },
    )
    return VehicleChange(
        vehicle_id=vehicle.id, plate=vehicle.plate, created=created, changes=changes
    )


def _provenance(
    sources: dict[str, Any], names: list[str], clock: Clock, person_id: uuid.UUID
) -> dict[str, Any]:
    """A new dict (JSONB changes only count on assignment) with these fields from the web."""
    entry = {
        "source": WEB_SOURCE,
        "updated_at": clock.now().isoformat(),
        "updated_by": str(person_id),
    }
    updated = dict(sources)
    for name in names:
        updated[name] = dict(entry)
        if name == "home_location":
            updated["home_point"] = dict(entry)
    return updated


async def create_vehicle(
    session: AsyncSession, clock: Clock, data: VehicleInput, *, person_id: uuid.UUID
) -> VehicleChange:
    """Store a new vehicle; raises VehicleInputError with German messages per field."""
    await _plate_taken(session, data.plate, None)
    home = await _home(session, data)
    columns = _columns(data, home)
    now = clock.now()
    vehicle = Vehicle(
        id=new_id(),
        home_point=_point(home),
        telegram_topic_id=None,
        data_sources=_provenance({}, list(FORM_COLUMNS), clock, person_id),
        created_at=now,
        updated_at=now,
        **columns,
    )
    session.add(vehicle)
    await session.flush()
    changes = _changes(dict.fromkeys(FORM_COLUMNS), columns)
    return await _record(session, clock, vehicle, person_id, created=True, changes=changes)


async def _locked(session: AsyncSession, vehicle_id: uuid.UUID) -> Vehicle:
    vehicle = await session.scalar(
        select(Vehicle)
        .where(Vehicle.id == vehicle_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if vehicle is None:
        raise LookupError(f"vehicle {vehicle_id} not found")
    return vehicle


async def _apply(
    session: AsyncSession,
    clock: Clock,
    vehicle: Vehicle,
    after: dict[str, Any],
    *,
    person_id: uuid.UUID,
    home: _Home | None,
) -> VehicleChange:
    before = {name: getattr(vehicle, name) for name in FORM_COLUMNS}
    changes = _changes(before, {**before, **after})
    if not changes:
        return VehicleChange(vehicle_id=vehicle.id, plate=vehicle.plate, created=False)
    for name in changes:
        setattr(vehicle, name, after[name])
    if "home_location" in changes and home is not None:
        vehicle.home_point = _point(home)
    vehicle.data_sources = _provenance(vehicle.data_sources, list(changes), clock, person_id)
    vehicle.updated_at = clock.now()
    await session.flush()
    return await _record(session, clock, vehicle, person_id, created=False, changes=changes)


async def update_vehicle(
    session: AsyncSession,
    clock: Clock,
    vehicle_id: uuid.UUID,
    data: VehicleInput,
    *,
    person_id: uuid.UUID,
) -> VehicleChange:
    """Change a vehicle under a row lock; raises LookupError or VehicleInputError."""
    vehicle = await _locked(session, vehicle_id)
    await _plate_taken(session, data.plate, vehicle_id)
    home = await _home(session, data)
    return await _apply(
        session, clock, vehicle, _columns(data, home), person_id=person_id, home=home
    )


async def set_vehicle_active(
    session: AsyncSession,
    clock: Clock,
    vehicle_id: uuid.UUID,
    active: bool,
    *,
    person_id: uuid.UUID,
) -> VehicleChange:
    """Switch a vehicle on or off; raises LookupError for an unknown id."""
    vehicle = await _locked(session, vehicle_id)
    return await _apply(
        session, clock, vehicle, {"is_active": active}, person_id=person_id, home=None
    )
