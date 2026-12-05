"""Use cases behind the vehicle pages of the web app (WP 2.2; ARCHITECTURE 24.2, 24.3).

Order for every action, like the Telegram buttons (worker.actions):

1. The right of the person, server side from `permissions` (SECURITY T3). Without it: an
   `admin_actions` row with result DENIED and the audit event ACTION_DENIED; the input is not
   even looked at.
2. The input: errors of the form or of the service (postal code, plate) go back to the page;
   nothing is written.
3. The change through the vehicle service with its one audit event VEHICLE_CHANGED, and an
   `admin_actions` row with source WEB and result APPLIED, in one transaction (rule 8).

Saving without a change writes nothing. Rights, refusals and the `admin_actions` row are the
same for every page and live in `worker.web_actions`.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.core.clock import Clock
from dispo_assistent.persons.schemas import AdminAction
from dispo_assistent.telegram.schemas import ActionResult
from dispo_assistent.tours.models import Tour
from dispo_assistent.tours.schemas import TourStatus
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.vehicles.schemas import VehicleInput
from dispo_assistent.vehicles.service import (
    VehicleChange,
    VehicleInputError,
    create_vehicle,
    set_vehicle_active,
    update_vehicle,
)
from dispo_assistent.worker.web_actions import Outcome as Outcome  # the vehicle pages use both
from dispo_assistent.worker.web_actions import allowed, record_action
from dispo_assistent.worker.web_actions import may_open as may_open


@dataclass(frozen=True)
class VehicleResult:
    outcome: Outcome
    vehicle_id: uuid.UUID | None = None
    plate: str | None = None
    errors: dict[str, str] = field(default_factory=dict)


async def _applied(
    session: AsyncSession,
    clock: Clock,
    person_id: uuid.UUID,
    action: AdminAction,
    change: VehicleChange,
) -> VehicleResult:
    if not change.changed:
        return VehicleResult(Outcome.UNCHANGED, vehicle_id=change.vehicle_id, plate=change.plate)
    await record_action(
        session,
        clock,
        person_id,
        action,
        ActionResult.APPLIED,
        vehicle_id=change.vehicle_id,
        payload={"fields": sorted(change.changes)},
    )
    return VehicleResult(Outcome.SAVED, vehicle_id=change.vehicle_id, plate=change.plate)


async def create(
    session: AsyncSession,
    clock: Clock,
    person_id: uuid.UUID,
    data: VehicleInput | None,
    errors: dict[str, str],
) -> VehicleResult:
    """Create a vehicle from the parsed form (`data` None: `errors` holds why)."""
    action = AdminAction.FAHRZEUG_ANLEGEN
    if not await allowed(session, clock, person_id, action):
        return VehicleResult(Outcome.DENIED)
    if data is None:
        return VehicleResult(Outcome.INVALID, errors=errors)
    try:
        change = await create_vehicle(session, clock, data, person_id=person_id)
    except VehicleInputError as error:
        return VehicleResult(Outcome.INVALID, errors=error.errors)
    return await _applied(session, clock, person_id, action, change)


async def update(
    session: AsyncSession,
    clock: Clock,
    person_id: uuid.UUID,
    vehicle_id: uuid.UUID,
    data: VehicleInput | None,
    errors: dict[str, str],
) -> VehicleResult:
    """Change a vehicle from the parsed form."""
    action = AdminAction.FAHRZEUG_AENDERN
    if not await allowed(session, clock, person_id, action, vehicle_id=vehicle_id):
        return VehicleResult(Outcome.DENIED)
    if data is None:
        return VehicleResult(Outcome.INVALID, vehicle_id=vehicle_id, errors=errors)
    try:
        change = await update_vehicle(session, clock, vehicle_id, data, person_id=person_id)
    except LookupError:
        return VehicleResult(Outcome.NOT_FOUND)
    except VehicleInputError as error:
        return VehicleResult(Outcome.INVALID, vehicle_id=vehicle_id, errors=error.errors)
    return await _applied(session, clock, person_id, action, change)


async def set_active(
    session: AsyncSession,
    clock: Clock,
    person_id: uuid.UUID,
    vehicle_id: uuid.UUID,
    *,
    active: bool,
) -> VehicleResult:
    """Switch a vehicle on or off (right FAHRZEUG_AENDERN)."""
    action = AdminAction.FAHRZEUG_AENDERN
    if not await allowed(session, clock, person_id, action, vehicle_id=vehicle_id):
        return VehicleResult(Outcome.DENIED)
    try:
        change = await set_vehicle_active(session, clock, vehicle_id, active, person_id=person_id)
    except LookupError:
        return VehicleResult(Outcome.NOT_FOUND)
    return await _applied(session, clock, person_id, action, change)


# --- reading for the pages ----------------------------------------------------------------------


async def list_vehicles(session: AsyncSession) -> list[Vehicle]:
    """Every vehicle, active or not, by plate."""
    return list((await session.scalars(select(Vehicle).order_by(Vehicle.plate))).all())


async def get_vehicle(session: AsyncSession, vehicle_id: uuid.UUID) -> Vehicle | None:
    return await session.get(Vehicle, vehicle_id)


async def active_tour_counts(session: AsyncSession) -> dict[uuid.UUID, int]:
    """Tours that are searched (status AKTIV) per vehicle; vehicles without one are missing."""
    rows = await session.execute(
        select(Tour.vehicle_id, func.count())
        .where(Tour.status == TourStatus.AKTIV.value)
        .group_by(Tour.vehicle_id)
    )
    return {vehicle_id: int(count) for vehicle_id, count in rows.all()}
