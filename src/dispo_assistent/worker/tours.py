"""Tour service: store a main tour with its stops, its route line and its gaps (ARCHITECTURE 5, 6).

Status changes and gap replacements write their audit event in the same transaction
(RULES.md rule 8). Routes come only from the routing provider; without a result the line stays
empty and is tried again at the next search (RULES.md rule 4).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.audit import service as audit
from dispo_assistent.audit.schemas import ActorType, AuditEventType
from dispo_assistent.core.clock import Clock
from dispo_assistent.core.ids import new_id
from dispo_assistent.core.localtime import LOCAL_TIMEZONE
from dispo_assistent.core.schemas import GeoPoint, Location, LocationPrecision
from dispo_assistent.geo.repository import find_postal_code, resolve_postal_code
from dispo_assistent.geo.shapes import line_expression, point_expression
from dispo_assistent.routing.cache import CachedRoutingProvider
from dispo_assistent.routing.profiles import profile_for
from dispo_assistent.routing.protocols import RoutingProvider
from dispo_assistent.routing.schemas import Route
from dispo_assistent.settings.service import SettingsService
from dispo_assistent.tours.gaps import derive_gaps
from dispo_assistent.tours.models import Gap, Tour, TourStop
from dispo_assistent.tours.planning import order_stops
from dispo_assistent.tours.schemas import (
    RESERVED_SOURCE_REF_PREFIX,
    TOUR_GAP_TYPES,
    GapDraft,
    GapPlan,
    GapStatus,
    GapType,
    OrderPlan,
    PlaceInput,
    ReturnChoice,
    StopDraft,
    StopOrigin,
    StopType,
    TourInput,
    TourSeed,
    TourSource,
    TourStatus,
    stop_drafts,
)
from dispo_assistent.tours.status import InvalidTourTransition, check_tour_transition, is_planned
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.vehicles.repository import load_vehicle_profile, vehicle_id_by_plate
from dispo_assistent.worker import repository

DEFAULT_TOUR_FIXTURES_DIR = Path("fixtures") / "tours"
SEED_SOURCE_PREFIX = "SEED:"


def load_tour_fixtures(directory: Path = DEFAULT_TOUR_FIXTURES_DIR) -> list[TourSeed]:
    """One invented tour per YAML file, in file-name order."""
    return [
        TourSeed.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        for path in sorted(directory.glob("*.yaml"))
    ]


def _local(value: datetime | None, shift_days: int) -> datetime | None:
    """Local reference-week time -> UTC, moved by whole days (wall clock kept across DST)."""
    if value is None:
        return None
    return (value.replace(tzinfo=LOCAL_TIMEZONE) + timedelta(days=shift_days)).astimezone(UTC)


# --- seed tours -----------------------------------------------------------------------------


@dataclass(frozen=True)
class TourSeedResult:
    label: str
    tour_id: uuid.UUID
    vehicle_id: uuid.UUID
    created: bool


async def seed_tour(
    session: AsyncSession,
    clock: Clock,
    seed: TourSeed,
    *,
    created_by: uuid.UUID,
    shift_days: int,
) -> TourSeedResult:
    """Create the invented tour once (by `source_ref`), active and due for search right away."""
    source_ref = f"{SEED_SOURCE_PREFIX}{seed.label}"
    existing = await repository.find_tour_by_source_ref(session, source_ref)
    if existing is not None:
        return TourSeedResult(
            label=seed.label, tour_id=existing.id, vehicle_id=existing.vehicle_id, created=False
        )
    vehicle_id = await vehicle_id_by_plate(session, seed.vehicle_plate)
    if vehicle_id is None:
        raise LookupError(f"seed tour {seed.label}: vehicle {seed.vehicle_plate} not found")

    now = clock.now()
    tour = Tour(
        id=new_id(),
        vehicle_id=vehicle_id,
        status=TourStatus.AKTIV.value,
        source=TourSource.DIALOG.value,
        source_ref=source_ref,
        gap_types=[t.value for t in seed.gap_types] if seed.gap_types is not None else None,
        next_search_at=now,  # J22: search right away, then every Takt
        created_by=created_by,
        confirmed_by=created_by,
        created_at=now,
        confirmed_at=now,
        updated_at=now,
    )
    session.add(tour)
    await session.flush()
    for stop in seed.stops:
        location = stop.location
        hit = await resolve_postal_code(
            session, location.country, location.postal_code, city=location.city
        )
        point = (
            point_expression(GeoPoint(longitude=hit.longitude, latitude=hit.latitude))
            if hit is not None
            else None
        )
        session.add(
            TourStop(
                id=new_id(),
                tour_id=tour.id,
                sequence=stop.sequence,
                stop_type=stop.stop_type.value,
                origin=StopOrigin.HAUPTTOUR.value,
                location=location.model_dump(mode="json"),
                point=point,
                window_start=_local(stop.window_start, shift_days),
                window_end=_local(stop.window_end, shift_days),
                load_change_kg=stop.load_change_kg,
                load_change_ldm=stop.load_change_ldm,
            )
        )
    await session.flush()
    await audit.record(
        session,
        clock,
        event_type=AuditEventType.TOUR_CREATED,
        actor_type=ActorType.SYSTEM,
        vehicle_id=vehicle_id,
        tour_id=tour.id,
        status_after=TourStatus.AKTIV.value,
        details={"source": "seed", "label": seed.label, "stops": len(seed.stops)},
    )
    return TourSeedResult(label=seed.label, tour_id=tour.id, vehicle_id=vehicle_id, created=True)


# --- gaps -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class GapRefresh:
    tour_id: uuid.UUID
    created: int
    replaced: int
    kept: int
    skipped: tuple[tuple[str, str], ...]


def _same(draft: GapDraft, plan: GapPlan) -> bool:
    return (
        draft.gap_type,
        draft.start_location,
        draft.end_location,
        draft.start_point,
        draft.end_point,
        draft.earliest_start,
        draft.latest_end,
        draft.free_kg,
        draft.free_ldm,
    ) == (
        plan.gap_type,
        plan.start_location,
        plan.end_location,
        plan.start_point,
        plan.end_point,
        plan.earliest_start,
        plan.latest_end,
        plan.free_kg,
        plan.free_ldm,
    )


def _minutes(value: object) -> timedelta:
    if not isinstance(value, int):  # pragma: no cover - guaranteed by the setting definitions
        raise TypeError("minutes must be an integer")
    return timedelta(minutes=value)


async def refresh_gaps(
    session: AsyncSession, clock: Clock, vehicle_id: uuid.UUID
) -> list[GapRefresh]:
    """Derive the gaps of every planned tour of the vehicle again; changed gaps become ERSETZT.

    A tour's RUECKFAHRT depends on the vehicle's next tour, so the whole vehicle is refreshed.
    """
    settings = SettingsService(session, clock)
    vehicle = await load_vehicle_profile(session, vehicle_id)
    tours = await repository.planned_tours(session, vehicle_id)
    refreshes: list[GapRefresh] = []
    for tour in tours:
        scope = {"vehicle_id": vehicle_id, "tour_id": tour.id}
        default_types = (await settings.require("gaps.default_types", **scope)).value
        start_buffer = (await settings.require("gaps.start_buffer_min", **scope)).value
        pickup_buffer = (await settings.require("time.pickup_buffer_min", **scope)).value
        derivation = derive_gaps(
            tour,
            vehicle=vehicle,
            vehicle_tours=tours,
            default_types=[GapType(value) for value in default_types],
            start_buffer=_minutes(start_buffer),
            pickup_buffer=_minutes(pickup_buffer),
        )
        existing = await repository.open_gaps(session, tour.id)
        wanted = list(derivation.gaps)
        kept = 0
        replaced = 0
        for row, plan in existing:
            match = next((draft for draft in wanted if _same(draft, plan)), None)
            if match is not None:
                wanted.remove(match)
                kept += 1
            else:
                row.status = GapStatus.ERSETZT.value
                replaced += 1
        now = clock.now()
        for draft in wanted:
            session.add(
                Gap(
                    id=new_id(),
                    tour_id=tour.id,
                    vehicle_id=vehicle_id,
                    gap_type=draft.gap_type.value,
                    status=GapStatus.OFFEN.value,
                    start_location=draft.start_location.model_dump(mode="json"),
                    end_location=draft.end_location.model_dump(mode="json"),
                    start_point=point_expression(draft.start_point),
                    end_point=point_expression(draft.end_point),
                    earliest_start=draft.earliest_start,
                    latest_end=draft.latest_end,
                    free_kg=draft.free_kg,
                    free_ldm=draft.free_ldm,
                    created_at=now,
                )
            )
        await session.flush()
        skipped = tuple((s.gap_type.value, s.reason.value) for s in derivation.skipped)
        if wanted or replaced:
            await audit.record(
                session,
                clock,
                event_type=AuditEventType.GAPS_RECALCULATED,
                actor_type=ActorType.SYSTEM,
                vehicle_id=vehicle_id,
                tour_id=tour.id,
                details={
                    "created": len(wanted),
                    "replaced": replaced,
                    "kept": kept,
                    "targets": [draft.target.value for draft in wanted],
                    "skipped": [{"gap_type": g, "reason": r} for g, r in skipped],
                },
            )
        refreshes.append(
            GapRefresh(
                tour_id=tour.id,
                created=len(wanted),
                replaced=replaced,
                kept=kept,
                skipped=skipped,
            )
        )
    return refreshes


# --- routes ---------------------------------------------------------------------------------


async def cached_routing(
    session: AsyncSession,
    clock: Clock,
    routing: RoutingProvider,
    *,
    vehicle_id: uuid.UUID | None = None,
    tour_id: uuid.UUID | None = None,
) -> CachedRoutingProvider:
    """The provider behind the route cache, with the TTL from `routing.cache_ttl_hours`."""
    if isinstance(routing, CachedRoutingProvider):
        return routing
    hours = (
        await SettingsService(session, clock).require(
            "routing.cache_ttl_hours", vehicle_id=vehicle_id, tour_id=tour_id
        )
    ).value
    return CachedRoutingProvider(session, routing, clock=clock, ttl=timedelta(hours=hours))


@dataclass(frozen=True)
class RouteUpdate:
    tour_line: bool
    gap_lines: int
    unavailable: int


async def ensure_routes(
    session: AsyncSession, clock: Clock, tour: Tour, *, routing: RoutingProvider
) -> RouteUpdate:
    """Fill missing route lines of the tour and of its open gaps from the routing provider.

    Without the vehicle's F.1 there is no profile and nothing is routed (review case later).
    """
    vehicle = await load_vehicle_profile(session, tour.vehicle_id)
    profile = profile_for(vehicle)
    if profile is None:
        return RouteUpdate(tour_line=False, gap_lines=0, unavailable=0)
    unavailable = 0
    tour_line = False
    if tour.route_line is None:
        points = await repository.tour_stop_points(session, tour.id)
        known = [point for point in points if point is not None]
        if len(known) == len(points) and len(known) >= 2:
            route = await routing.route(known, profile)
            if isinstance(route, Route):
                tour.route_line = line_expression(route.line)
                tour.route_provider = route.provider
                tour.route_computed_at = clock.now()
                tour_line = True
            else:
                unavailable += 1
    gap_lines = 0
    for row, plan in await repository.open_gaps(session, tour.id):
        if row.line is not None:
            continue
        route = await routing.route([plan.start_point, plan.end_point], profile)
        if isinstance(route, Route):
            row.line = line_expression(route.line)
            gap_lines += 1
        else:
            unavailable += 1
    await session.flush()
    return RouteUpdate(tour_line=tour_line, gap_lines=gap_lines, unavailable=unavailable)


# --- tours from the web app (WP 2.3) ------------------------------------------------------------


class TourInputError(ValueError):
    """The input cannot be stored as it is; one German message per form field."""

    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__(", ".join(sorted(errors)))
        self.errors = errors


class TourStateError(Exception):
    """The tour's status forbids the change (only AKTIV and VOLL can be changed, DATA_MODEL 5.1)."""

    def __init__(self, status: str) -> None:
        super().__init__(status)
        self.status = status


@dataclass(frozen=True)
class TourChange:
    tour_id: uuid.UUID
    vehicle_id: uuid.UUID
    changes: dict[str, Any]

    @property
    def changed(self) -> bool:
        return bool(self.changes)


@dataclass(frozen=True)
class _ResolvedStop:
    draft: StopDraft
    location: dict[str, Any]
    point: GeoPoint


async def _resolve_place(
    session: AsyncSession, place: PlaceInput, prefix: str, errors: dict[str, str]
) -> tuple[dict[str, Any], GeoPoint] | None:
    """The stop's place from `postal_codes` (country, postal code, city of the table)."""
    hits = await find_postal_code(session, place.country, place.postal_code)
    if not hits:
        errors[f"{prefix}_postal_code"] = (
            f"Die PLZ {place.postal_code} ({place.country}) steht nicht in der PLZ-Tabelle."
        )
        return None
    hit = hits[0]  # without a named place: the first by name, like the seed
    if place.city is not None:
        named = [h for h in hits if h.city.casefold() == place.city.casefold()]
        if not named:
            places = ", ".join(h.city for h in hits)
            errors[f"{prefix}_city"] = f"Zur PLZ {place.postal_code} gehören nur: {places}."
            return None
        hit = named[0]
    location = Location(
        country=hit.country,
        postal_code=hit.postal_code,
        city=hit.city,
        precision=LocationPrecision.POSTAL_CODE,
    )
    return location.model_dump(mode="json"), GeoPoint(
        longitude=hit.longitude, latitude=hit.latitude
    )


async def _resolve_stops(session: AsyncSession, data: TourInput) -> list[_ResolvedStop]:
    errors: dict[str, str] = {}
    resolved: list[_ResolvedStop] = []
    for draft, prefix in zip(stop_drafts(data), ("pickup", "delivery"), strict=True):
        found = await _resolve_place(session, draft.place, prefix, errors)
        if found is not None:
            resolved.append(_ResolvedStop(draft=draft, location=found[0], point=found[1]))
    if errors:
        raise TourInputError(errors)
    return resolved


def _check_reference(source_ref: str | None, current: str | None = None) -> None:
    """The prefix SEED: belongs to the seed tours (it finds them by it); a seed tour keeps it."""
    if (
        source_ref is not None
        and source_ref != current
        and source_ref.upper().startswith(RESERVED_SOURCE_REF_PREFIX)
    ):
        raise TourInputError(
            {"source_ref": f"Das Präfix {RESERVED_SOURCE_REF_PREFIX} ist dem Seed vorbehalten."}
        )


async def _usable_vehicle(
    session: AsyncSession, vehicle_id: uuid.UUID, *, current: uuid.UUID | None = None
) -> None:
    """A new tour (or a tour moved to another vehicle) needs an existing, active vehicle."""
    if vehicle_id == current:
        return
    vehicle = await session.get(Vehicle, vehicle_id)
    if vehicle is None:
        raise TourInputError({"vehicle_id": "Dieses Fahrzeug gibt es nicht."})
    if not vehicle.is_active:
        raise TourInputError(
            {"vehicle_id": "Dieses Fahrzeug ist inaktiv. Bitte erst unter Fahrzeuge aktivieren."}
        )


def _place_text(location: dict[str, Any]) -> str:
    city = location.get("city")
    text = f"{location['country']} {location['postal_code']}"
    return f"{text} {city}" if city else text


def _window_value(start: datetime | None, end: datetime | None) -> list[str | None]:
    """The window in UTC, so the same moment typed in Berlin time compares equal."""
    return [
        value.astimezone(UTC).isoformat() if value is not None else None for value in (start, end)
    ]


def _load_value(kg: int | None, ldm: Decimal | None) -> dict[str, Any]:
    """Load as audited; loading metres with two places like the column (3.6 == 3.60)."""
    return {"kg": kg, "ldm": str(ldm.quantize(Decimal("0.01"))) if ldm is not None else None}


def _stop_values(prefix: str, stop: TourStop | _ResolvedStop) -> dict[str, Any]:
    if isinstance(stop, TourStop):
        location, start, end = stop.location, stop.window_start, stop.window_end
    else:
        location, start, end = stop.location, stop.draft.window_start, stop.draft.window_end
    return {
        f"{prefix}_place": _place_text(location),
        f"{prefix}_window": _window_value(start, end),
    }


def _tour_values(
    vehicle_id: uuid.UUID,
    source_ref: str | None,
    pickup: TourStop | _ResolvedStop,
    delivery: TourStop | _ResolvedStop,
) -> dict[str, Any]:
    if isinstance(pickup, TourStop):
        load = _load_value(pickup.load_change_kg, pickup.load_change_ldm)
    else:
        load = _load_value(pickup.draft.load_change_kg, pickup.draft.load_change_ldm)
    return {
        "vehicle": str(vehicle_id),
        "source_ref": source_ref,
        **_stop_values("pickup", pickup),
        **_stop_values("delivery", delivery),
        "load": load,
    }


async def _lock_tour(session: AsyncSession, tour_id: uuid.UUID) -> Tour:
    tour = await session.scalar(select(Tour).where(Tour.id == tour_id).with_for_update())
    if tour is None:
        raise LookupError(f"tour {tour_id} not found")
    return tour


async def _main_stops(session: AsyncSession, tour_id: uuid.UUID) -> tuple[TourStop, TourStop]:
    stops = (
        await session.scalars(
            select(TourStop).where(TourStop.tour_id == tour_id).order_by(TourStop.sequence)
        )
    ).all()
    # A main tour of the web app has one loading and one unloading stop (I77).
    if [s.stop_type for s in stops] != [StopType.PICKUP.value, StopType.DELIVERY.value] or any(
        s.origin != StopOrigin.HAUPTTOUR.value for s in stops
    ):
        raise TourInputError(
            {
                "stops": "Diese Tour hat mehr als einen Lade- und Entladestopp; das Formular "
                "ändert nur Touren mit genau zwei Stopps."
            }
        )
    return stops[0], stops[1]


async def replace_open_gaps(session: AsyncSession, clock: Clock, tour: Tour, *, reason: str) -> int:
    """Every open gap of the tour becomes ERSETZT (DATA_MODEL 5.3), audited once."""
    replaced = 0
    for row, _plan in await repository.open_gaps(session, tour.id):
        row.status = GapStatus.ERSETZT.value
        replaced += 1
    await session.flush()
    if replaced:
        await audit.record(
            session,
            clock,
            event_type=AuditEventType.GAPS_RECALCULATED,
            actor_type=ActorType.SYSTEM,
            vehicle_id=tour.vehicle_id,
            tour_id=tour.id,
            details={"created": 0, "replaced": replaced, "kept": 0, "reason": reason},
        )
    return replaced


async def _refresh_and_search(
    session: AsyncSession, clock: Clock, vehicle_id: uuid.UUID
) -> list[GapRefresh]:
    """Derive the vehicle's gaps again; every active tour with a new gap is searched right away
    (WP 2.3: after a confirmation the search starts at once, not only at the next Takt)."""
    refreshes = await refresh_gaps(session, clock, vehicle_id)
    now = clock.now()
    for refresh in refreshes:
        if not refresh.created:
            continue
        tour = await session.get(Tour, refresh.tour_id)
        if tour is not None and tour.status == TourStatus.AKTIV.value:
            tour.next_search_at = now
    await session.flush()
    return refreshes


async def create_tour(
    session: AsyncSession, clock: Clock, data: TourInput, *, person_id: uuid.UUID
) -> TourChange:
    """Store a confirmed main tour: AKTIV, searched right away, gaps derived (ARCHITECTURE 5)."""
    _check_reference(data.source_ref)
    await _usable_vehicle(session, data.vehicle_id)
    stops = await _resolve_stops(session, data)
    check_tour_transition(None, TourStatus.AKTIV, ActorType.WEB)
    now = clock.now()
    tour = Tour(
        id=new_id(),
        vehicle_id=data.vehicle_id,
        status=TourStatus.AKTIV.value,
        source=data.source.value,
        source_ref=data.source_ref,
        gap_types=None,  # the standard from the settings until the admin chooses
        next_search_at=now,  # the search starts right after the confirmation (WP 2.3)
        created_by=person_id,
        confirmed_by=person_id,
        created_at=now,
        confirmed_at=now,
        updated_at=now,
    )
    session.add(tour)
    await session.flush()
    for stop in stops:
        session.add(
            TourStop(
                id=new_id(),
                tour_id=tour.id,
                sequence=stop.draft.sequence,
                stop_type=stop.draft.stop_type.value,
                origin=StopOrigin.HAUPTTOUR.value,
                location=stop.location,
                point=point_expression(stop.point),
                window_start=stop.draft.window_start,
                window_end=stop.draft.window_end,
                load_change_kg=stop.draft.load_change_kg,
                load_change_ldm=stop.draft.load_change_ldm,
            )
        )
    await session.flush()
    values = _tour_values(data.vehicle_id, data.source_ref, stops[0], stops[1])
    await audit.record(
        session,
        clock,
        event_type=AuditEventType.TOUR_CREATED,
        actor_type=ActorType.WEB,
        actor_id=person_id,
        vehicle_id=data.vehicle_id,
        tour_id=tour.id,
        status_after=TourStatus.AKTIV.value,
        details={"source": data.source.value, "stops": len(stops), **values},
    )
    await _refresh_and_search(session, clock, data.vehicle_id)
    return TourChange(tour_id=tour.id, vehicle_id=data.vehicle_id, changes=values)


async def change_tour(
    session: AsyncSession,
    clock: Clock,
    tour_id: uuid.UUID,
    data: TourInput,
    *,
    person_id: uuid.UUID,
) -> TourChange:
    """Change vehicle, reference, stops or load of a planned tour; its gaps are derived again
    and the changed ones become ERSETZT (DATA_MODEL 3.4). Without a change nothing is written.

    The source of a tour stays as it was created; raises LookupError, TourStateError and
    TourInputError.
    """
    tour = await _lock_tour(session, tour_id)
    if not is_planned(TourStatus(tour.status)):
        raise TourStateError(tour.status)
    pickup, delivery = await _main_stops(session, tour.id)
    _check_reference(data.source_ref, tour.source_ref)
    await _usable_vehicle(session, data.vehicle_id, current=tour.vehicle_id)
    new_pickup, new_delivery = await _resolve_stops(session, data)
    before = _tour_values(tour.vehicle_id, tour.source_ref, pickup, delivery)
    after = _tour_values(data.vehicle_id, data.source_ref, new_pickup, new_delivery)
    changes = {key: [before[key], after[key]] for key in before if before[key] != after[key]}
    if not changes:
        return TourChange(tour_id=tour.id, vehicle_id=tour.vehicle_id, changes={})
    old_vehicle = tour.vehicle_id
    if data.vehicle_id != old_vehicle:
        await replace_open_gaps(session, clock, tour, reason="VEHICLE_CHANGED")
    places_changed = any(key.endswith("_place") for key in changes)
    for row, new in ((pickup, new_pickup), (delivery, new_delivery)):
        row.location = new.location
        row.point = point_expression(new.point)
        row.window_start = new.draft.window_start
        row.window_end = new.draft.window_end
        row.load_change_kg = new.draft.load_change_kg
        row.load_change_ldm = new.draft.load_change_ldm
    now = clock.now()
    tour.vehicle_id = data.vehicle_id
    tour.source_ref = data.source_ref
    if places_changed or data.vehicle_id != old_vehicle:
        tour.route_line = None  # asked again from the routing provider at the next search
        tour.route_provider = None
        tour.route_computed_at = None
    if tour.status == TourStatus.AKTIV.value:
        tour.next_search_at = now  # search the new gaps right away
    tour.updated_at = now
    await session.flush()
    await audit.record(
        session,
        clock,
        event_type=AuditEventType.TOUR_CHANGED,
        actor_type=ActorType.WEB,
        actor_id=person_id,
        vehicle_id=tour.vehicle_id,
        tour_id=tour.id,
        details={"changes": changes},
    )
    await _refresh_and_search(session, clock, tour.vehicle_id)
    if old_vehicle != tour.vehicle_id:
        await _refresh_and_search(session, clock, old_vehicle)
    return TourChange(tour_id=tour.id, vehicle_id=tour.vehicle_id, changes=changes)


async def set_gap_types(
    session: AsyncSession,
    clock: Clock,
    tour_id: uuid.UUID,
    gap_types: tuple[GapType, ...] | None,
    *,
    person_id: uuid.UUID,
) -> TourChange:
    """The gap types searched for this tour; None is the standard from the settings."""
    if gap_types is not None and (
        not gap_types or any(gap_type not in TOUR_GAP_TYPES for gap_type in gap_types)
    ):
        raise TourInputError(
            {"gap_types": "Bitte mindestens einen Lückentyp der Tour wählen oder den Standard."}
        )
    tour = await _lock_tour(session, tour_id)
    if not is_planned(TourStatus(tour.status)):
        raise TourStateError(tour.status)
    wanted = (
        [member.value for member in GapType if member in gap_types]
        if gap_types is not None
        else None
    )
    if wanted == tour.gap_types:
        return TourChange(tour_id=tour.id, vehicle_id=tour.vehicle_id, changes={})
    changes = {"gap_types": [tour.gap_types, wanted]}
    now = clock.now()
    tour.gap_types = wanted
    if tour.status == TourStatus.AKTIV.value:
        tour.next_search_at = now
    tour.updated_at = now
    await session.flush()
    await audit.record(
        session,
        clock,
        event_type=AuditEventType.TOUR_CHANGED,
        actor_type=ActorType.WEB,
        actor_id=person_id,
        vehicle_id=tour.vehicle_id,
        tour_id=tour.id,
        details={"changes": changes},
    )
    await _refresh_and_search(session, clock, tour.vehicle_id)
    return TourChange(tour_id=tour.id, vehicle_id=tour.vehicle_id, changes=changes)


async def cancel_tour(
    session: AsyncSession, clock: Clock, tour_id: uuid.UUID, *, person_id: uuid.UUID
) -> TourChange:
    """STORNIERT: no further search, the open gaps become ERSETZT, and the vehicle's other
    tours get their gaps again (the return of the previous tour may now go home)."""
    tour = await _lock_tour(session, tour_id)
    before = TourStatus(tour.status)
    try:
        check_tour_transition(before, TourStatus.STORNIERT, ActorType.WEB)
    except InvalidTourTransition as error:
        raise TourStateError(tour.status) from error
    now = clock.now()
    tour.status = TourStatus.STORNIERT.value
    tour.next_search_at = None
    tour.updated_at = now
    await session.flush()
    await audit.record(
        session,
        clock,
        event_type=AuditEventType.TOUR_STATUS_CHANGED,
        actor_type=ActorType.WEB,
        actor_id=person_id,
        vehicle_id=tour.vehicle_id,
        tour_id=tour.id,
        status_before=before.value,
        status_after=TourStatus.STORNIERT.value,
    )
    await replace_open_gaps(session, clock, tour, reason="TOUR_STORNIERT")
    await _refresh_and_search(session, clock, tour.vehicle_id)
    return TourChange(
        tour_id=tour.id,
        vehicle_id=tour.vehicle_id,
        changes={"status": [before.value, TourStatus.STORNIERT.value]},
    )


# --- planning after "Übernehme ich" (WP 2.5; J29, J43, J44) ------------------------------------


async def refresh_and_search(
    session: AsyncSession, clock: Clock, vehicle_id: uuid.UUID
) -> list[GapRefresh]:
    """The vehicle's gaps from its planning state again; new gaps are searched right away."""
    return await _refresh_and_search(session, clock, vehicle_id)


async def _gap_status(
    session: AsyncSession,
    clock: Clock,
    gap: Gap,
    after: GapStatus,
    *,
    reason: str,
    candidate_id: uuid.UUID,
) -> None:
    """One status change of a gap (DATA_MODEL 5.3) with its audit event."""
    before = gap.status
    gap.status = after.value
    await session.flush()
    await audit.record(
        session,
        clock,
        event_type=AuditEventType.GAPS_RECALCULATED,
        actor_type=ActorType.SYSTEM,
        vehicle_id=gap.vehicle_id,
        tour_id=gap.tour_id,
        gap_id=gap.id,
        candidate_id=candidate_id,
        status_before=before,
        status_after=after.value,
        details={"reason": reason},
    )


async def order_taken(
    session: AsyncSession, clock: Clock, gap: Gap, *, candidate_id: uuid.UUID
) -> list[GapRefresh]:
    """ "Übernehme ich" plans the order provisionally (J44): its gap is BELEGT and the vehicle's
    gaps follow from the planning state with the order, so the search goes on from its
    unloading place. Other offers of the gap can no longer be decided (it is not open)."""
    await _gap_status(
        session, clock, gap, GapStatus.BELEGT, reason="ORDER_TAKEN", candidate_id=candidate_id
    )
    return await _refresh_and_search(session, clock, gap.vehicle_id)


async def order_withdrawn(
    session: AsyncSession, clock: Clock, gap: Gap, *, candidate_id: uuid.UUID
) -> list[GapRefresh]:
    """Withdrawing the last order (J44): its gap is replaced, the gap that started at the order
    as well, and the planning starts again from the point before: a new open gap like the one
    the order was taken in (DATA_MODEL 5.3: BELEGT -> ERSETZT)."""
    if gap.status == GapStatus.BELEGT.value:
        await _gap_status(
            session,
            clock,
            gap,
            GapStatus.ERSETZT,
            reason="ORDER_WITHDRAWN",
            candidate_id=candidate_id,
        )
    return await _refresh_and_search(session, clock, gap.vehicle_id)


class OrderPlaceUnknownError(Exception):
    """The loading or unloading place of the order is unknown; it cannot become a stop."""


async def add_order_stops(
    session: AsyncSession,
    clock: Clock,
    tour: Tour,
    order: OrderPlan,
    *,
    actor_type: ActorType,
    actor_id: uuid.UUID | None,
) -> list[GapRefresh]:
    """ "In Tour übernehmen" (J29, criterion 12): the order's loading and unloading stop follow
    the tour's stops (origin ZWISCHENTOUR), the route is asked again and the gaps are derived
    again from the new stops. Raises OrderPlaceUnknownError without both places."""
    if order.pickup.location is None or order.delivery.location is None:
        raise OrderPlaceUnknownError
    last = await session.scalar(
        select(TourStop.sequence)
        .where(TourStop.tour_id == tour.id)
        .order_by(TourStop.sequence.desc())
        .limit(1)
    )
    stops = order_stops(order, first_sequence=(last or 0) + 1)
    for stop in stops:
        if stop.location is None:  # pragma: no cover - checked above
            raise OrderPlaceUnknownError
        session.add(
            TourStop(
                id=new_id(),
                tour_id=tour.id,
                sequence=stop.sequence,
                stop_type=stop.stop_type.value,
                origin=StopOrigin.ZWISCHENTOUR.value,
                candidate_id=order.candidate_id,
                location=stop.location.model_dump(mode="json"),
                point=point_expression(stop.point) if stop.point is not None else None,
                window_start=stop.window_start,
                window_end=stop.window_end,
                load_change_kg=stop.load_change_kg,
                load_change_ldm=stop.load_change_ldm,
            )
        )
    now = clock.now()
    tour.route_line = None  # the route through the new stops comes at the next search
    tour.route_provider = None
    tour.route_computed_at = None
    tour.updated_at = now
    await session.flush()
    await audit.record(
        session,
        clock,
        event_type=AuditEventType.TOUR_CHANGED,
        actor_type=actor_type,
        actor_id=actor_id,
        vehicle_id=tour.vehicle_id,
        tour_id=tour.id,
        candidate_id=order.candidate_id,
        # Sequences only: the audit names an offer by its id, never by its content (3.18).
        details={
            "stops_added": [stop.sequence for stop in stops],
            "origin": StopOrigin.ZWISCHENTOUR.value,
        },
    )
    return await _refresh_and_search(session, clock, tour.vehicle_id)


async def set_return_choice(
    session: AsyncSession,
    clock: Clock,
    tour_id: uuid.UUID,
    choice: ReturnChoice | None,
    *,
    person_id: uuid.UUID,
) -> TourChange:
    """How the way back is planned (J43); None is "not chosen" (searched like KOMPLETT). The
    gaps follow at once: "kein Auftrag" replaces the open way back, "nur ein Auftrag" does so
    once an order is taken."""
    tour = await _lock_tour(session, tour_id)
    if not is_planned(TourStatus(tour.status)):
        raise TourStateError(tour.status)
    wanted = choice.value if choice is not None else None
    if wanted == tour.return_choice:
        return TourChange(tour_id=tour.id, vehicle_id=tour.vehicle_id, changes={})
    changes = {"return_choice": [tour.return_choice, wanted]}
    now = clock.now()
    tour.return_choice = wanted
    tour.updated_at = now
    await session.flush()
    await audit.record(
        session,
        clock,
        event_type=AuditEventType.TOUR_CHANGED,
        actor_type=ActorType.WEB,
        actor_id=person_id,
        vehicle_id=tour.vehicle_id,
        tour_id=tour.id,
        details={"changes": changes},
    )
    await _refresh_and_search(session, clock, tour.vehicle_id)
    return TourChange(tour_id=tour.id, vehicle_id=tour.vehicle_id, changes=changes)


# --- control of the tour (WP 2.7; J22, J43, J45, J81; DATA_MODEL 5.1) -----------------------------


async def change_tour_status(
    session: AsyncSession,
    clock: Clock,
    tour: Tour,
    after: TourStatus,
    *,
    actor_type: ActorType,
    actor_id: uuid.UUID | None,
) -> None:
    """ "Voll" (AKTIV -> VOLL: the Takt stops) or "Wieder im Takt suchen" (VOLL -> AKTIV, J81:
    searched right away, then in the Takt) on the locked tour, with its audit event. The gaps
    stay as they are, and so do the hits shown: the dispatcher still decides them (J73)."""
    before = TourStatus(tour.status)
    check_tour_transition(before, after, actor_type)
    now = clock.now()
    tour.status = after.value
    tour.next_search_at = now if after is TourStatus.AKTIV else None
    tour.updated_at = now
    await session.flush()
    await audit.record(
        session,
        clock,
        event_type=AuditEventType.TOUR_STATUS_CHANGED,
        actor_type=actor_type,
        actor_id=actor_id,
        vehicle_id=tour.vehicle_id,
        tour_id=tour.id,
        status_before=before.value,
        status_after=after.value,
    )


async def set_gap_search(
    session: AsyncSession,
    clock: Clock,
    gap: Gap,
    *,
    stopped: bool,
    person_id: uuid.UUID | None,
) -> None:
    """Stop the search of the locked open gap until its end point, or resume it (J43, J45,
    I59): the search run skips a stopped gap. The caller records the action and its audit."""
    gap.search_stopped_at = clock.now() if stopped else None
    gap.search_stopped_by = person_id if stopped else None
    await session.flush()
