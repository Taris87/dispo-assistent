"""Database access for vehicles: seeding from fixtures (dialogs follow in stage 2)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.audit import service as audit
from dispo_assistent.audit.schemas import ActorType, AuditEventType
from dispo_assistent.core.clock import Clock
from dispo_assistent.core.ids import new_id
from dispo_assistent.core.schemas import Location
from dispo_assistent.db.base import SRID_WGS84
from dispo_assistent.geo.repository import resolve_postal_code
from dispo_assistent.geo.shapes import point_or_none
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.vehicles.schemas import BodyType, Equipment, VehicleProfile, VehicleSeed

SEED_SOURCE = "seed"


@dataclass(frozen=True)
class SeedResult:
    plate: str
    created: bool
    home_point_resolved: bool


def _column_values(seed: VehicleSeed) -> dict[str, Any]:
    """Plain column values from the seed; enums become their text, unknown stays None."""
    return {
        "label": seed.label,
        "vehicle_class": seed.vehicle_class.value,
        "body_type": seed.body_type.value if seed.body_type is not None else None,
        "tzgm_kg": seed.tzgm_kg,
        "zgg_kg": seed.zgg_kg,
        "curb_weight_kg": seed.curb_weight_kg,
        "payload_kg": seed.payload_kg,
        "cargo_length_cm": seed.cargo_length_cm,
        "cargo_width_cm": seed.cargo_width_cm,
        "cargo_height_cm": seed.cargo_height_cm,
        "loading_meters": seed.loading_meters,
        "pallet_capacity_euro": seed.pallet_capacity_euro,
        "has_tail_lift": seed.has_tail_lift,
        "tail_lift_capacity_kg": seed.tail_lift_capacity_kg,
        "side_loading": seed.side_loading,
        "has_loading_crane": seed.has_loading_crane,
        "adr_equipped": seed.adr_equipped,
        "equipment": [item.value for item in seed.equipment],
        "home_location": (
            seed.home_location.model_dump(mode="json") if seed.home_location is not None else None
        ),
        "countries": list(seed.countries),
        "working_days": list(seed.working_days) if seed.working_days is not None else None,
        "is_active": seed.is_active,
    }


def _data_sources(columns: dict[str, Any], now_iso: str) -> dict[str, Any]:
    """Provenance per field (DATA_MODEL 1): every seeded field comes from the fixture."""
    return {
        name: {"source": SEED_SOURCE, "updated_at": now_iso, "updated_by": None} for name in columns
    }


async def upsert_seed_vehicle(session: AsyncSession, seed: VehicleSeed, clock: Clock) -> SeedResult:
    """Create the vehicle by plate or update its seeded fields; home point from `postal_codes`."""
    now = clock.now()
    home_point = None
    resolved = False
    if seed.home_location is not None:
        location = seed.home_location
        hit = await resolve_postal_code(
            session, location.country, location.postal_code, city=location.city
        )
        if hit is not None:
            home_point = func.ST_SetSRID(func.ST_MakePoint(hit.longitude, hit.latitude), SRID_WGS84)
            resolved = True

    values = _column_values(seed)
    values["home_point"] = home_point
    values["data_sources"] = _data_sources(values, now.isoformat())
    values["updated_at"] = now

    existing = await session.scalar(select(Vehicle).where(Vehicle.plate == seed.plate))
    if existing is None:
        vehicle = Vehicle(id=new_id(), plate=seed.plate, created_at=now, **values)
        session.add(vehicle)
        created = True
    else:
        vehicle = existing
        for name, value in values.items():
            setattr(vehicle, name, value)
        created = False
    await session.flush()
    await audit.record(
        session,
        clock,
        event_type=AuditEventType.VEHICLE_CHANGED,
        actor_type=ActorType.SYSTEM,
        vehicle_id=vehicle.id,
        details={"plate": seed.plate, "source": SEED_SOURCE, "created": created},
    )
    return SeedResult(plate=seed.plate, created=created, home_point_resolved=resolved)


async def vehicle_id_by_plate(session: AsyncSession, plate: str) -> uuid.UUID | None:
    return await session.scalar(select(Vehicle.id).where(Vehicle.plate == plate))


async def load_vehicle_profile(session: AsyncSession, vehicle_id: uuid.UUID) -> VehicleProfile:
    """The vehicle as the domain core sees it; raises LookupError for an unknown id."""
    row = (
        await session.execute(
            select(
                Vehicle,
                func.ST_X(Vehicle.home_point).label("home_x"),
                func.ST_Y(Vehicle.home_point).label("home_y"),
            ).where(Vehicle.id == vehicle_id)
        )
    ).one_or_none()
    if row is None:
        raise LookupError(f"vehicle {vehicle_id} not found")
    vehicle: Vehicle = row.Vehicle
    return VehicleProfile(
        id=vehicle.id,
        plate=vehicle.plate,
        body_type=BodyType(vehicle.body_type) if vehicle.body_type is not None else None,
        tzgm_kg=vehicle.tzgm_kg,
        payload_kg=vehicle.payload_kg,
        curb_weight_kg=vehicle.curb_weight_kg,
        loading_meters=vehicle.loading_meters,
        cargo_length_cm=vehicle.cargo_length_cm,
        cargo_width_cm=vehicle.cargo_width_cm,
        cargo_height_cm=vehicle.cargo_height_cm,
        equipment=tuple(Equipment(item) for item in vehicle.equipment),
        has_tail_lift=vehicle.has_tail_lift,
        has_loading_crane=vehicle.has_loading_crane,
        adr_equipped=vehicle.adr_equipped,
        countries=tuple(vehicle.countries),
        home_location=(
            Location.model_validate(vehicle.home_location)
            if vehicle.home_location is not None
            else None
        ),
        home_point=point_or_none(row.home_x, row.home_y),
    )
