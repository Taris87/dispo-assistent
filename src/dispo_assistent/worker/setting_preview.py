"""Use case behind the preview of the settings page (WP 2.8; work package: "Vorschau
für Puffer, Umweg und Korridor: zeigt für die aktuellen Kandidaten, wie sich das Ergebnis mit dem
neuen Wert ändern würde, ohne etwas zu speichern").

Read only. The right EINSTELLUNG_AENDERN is checked like for saving; only a refusal writes
(`admin_actions` DENIED, ACTION_DENIED). Everything else reads: the current candidates are the
open ones that the next search run would evaluate again after a change (J86: VERWORFEN, BEREIT,
GEMELDET, ZURUECKGESTELLT) in the open gaps of the planned tours the change reaches, without
candidates closed by an exclusion and without offers that are an order or deleted.

Each is evaluated twice by the pure `matching.preview`: with the values that apply today for its
vehicle and tour, and with the new value wherever the change reaches (a more specific vehicle or
tour value keeps applying). The buffers after unloading and before the next loading shift the
gap (J87). Routes come only from the route cache: no routing provider is asked and nothing is
stored (RULES.md rule 4, OPEN_QUESTIONS I114); a route the cache does not have leaves the result
open until the next search run.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.core.clock import Clock
from dispo_assistent.core.schemas import GeoPoint, Location
from dispo_assistent.exchange.schemas import Provider
from dispo_assistent.matching.models import Candidate
from dispo_assistent.matching.preview import (
    CaseResult,
    GapShift,
    PreviewCase,
    PreviewChange,
    Scenario,
    compare,
    route_request,
)
from dispo_assistent.matching.reasons import Reason, ReasonCode
from dispo_assistent.matching.schemas import OfferForMatching
from dispo_assistent.offers.models import Offer
from dispo_assistent.offers.schemas import DataQualityFlag, NormalizedOffer
from dispo_assistent.persons.schemas import AdminAction
from dispo_assistent.routing.cache import cached_routes
from dispo_assistent.routing.profiles import profile_for
from dispo_assistent.routing.schemas import RouteResult
from dispo_assistent.settings.definitions import SETTING_DEFINITIONS
from dispo_assistent.settings.resolve import SettingRow, reaches
from dispo_assistent.settings.service import SettingsService
from dispo_assistent.tours.models import Gap, Tour
from dispo_assistent.tours.planning import day_starts
from dispo_assistent.tours.schemas import GapPlan, GapType
from dispo_assistent.tours.status import PLANNED_STATUSES
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.vehicles.repository import load_vehicle_profile
from dispo_assistent.vehicles.schemas import VehicleProfile
from dispo_assistent.worker import repository
from dispo_assistent.worker.matching import OPEN_STATUSES, RULE_KEYS, rules_from
from dispo_assistent.worker.setting_changes import Target, scope_problem, target_exists
from dispo_assistent.worker.web_actions import Outcome, allowed

START_BUFFER = "gaps.start_buffer_min"
PICKUP_BUFFER = "time.pickup_buffer_min"
# The values the preview covers (work package: Puffer, Umweg, Korridor).
PREVIEW_KEYS = (
    START_BUFFER,
    PICKUP_BUFFER,
    "time.delivery_buffer_min",
    "detour.max_km",
    "detour.max_percent",
    "corridor.max_distance_km",
)
_READ_KEYS = (*RULE_KEYS, START_BUFFER)
NO_PREVIEW = "Für diesen Wert gibt es keine Vorschau."
# The order of the rows: what disappears first, what stays open last.
_ORDER = (
    PreviewChange.DROPPED,
    PreviewChange.NEW,
    PreviewChange.TO_REVIEW,
    PreviewChange.TO_HIT,
    PreviewChange.OPEN,
)


@dataclass(frozen=True)
class PreviewRow:
    """One candidate whose result the new value would change (or leave open)."""

    candidate_id: uuid.UUID
    plate: str
    tour_label: str
    status: str
    pickup: Location | None
    delivery: Location | None
    change: PreviewChange
    gained: tuple[Reason, ...]


@dataclass(frozen=True)
class BufferExample:
    """ "So wirkt der Puffer" with a real return trip: unloading until, buffer, start."""

    plate: str
    unloaded: datetime
    buffer_min: int
    start: datetime


@dataclass(frozen=True)
class PreviewResult:
    outcome: Outcome | None  # None: computed; otherwise DENIED, NOT_FOUND or INVALID
    rows: tuple[PreviewRow, ...] = ()
    counts: Mapping[PreviewChange, int] = field(default_factory=dict)
    total: int = 0
    errors: Mapping[str, str] = field(default_factory=dict)
    example: BufferExample | None = None


@dataclass
class _Tour:
    tour: Tour
    plate: str
    vehicle: VehicleProfile
    before: Scenario
    after: Scenario
    reached: bool


def _point(longitude: float | None, latitude: float | None) -> GeoPoint | None:
    if longitude is None or latitude is None:
        return None
    return GeoPoint(longitude=longitude, latitude=latitude)


def _location(value: dict[str, Any] | None) -> Location | None:
    return Location.model_validate(value) if value is not None else None


def offer_item(
    offer: Offer, pickup: GeoPoint | None, delivery: GeoPoint | None
) -> OfferForMatching:
    """A stored offer as the evaluation sees it (DATA_MODEL 3.6); `public_id` must be known."""
    return OfferForMatching(
        offer_id=offer.id,
        offer=NormalizedOffer(
            source=Provider(offer.source),
            public_id=offer.public_id or "",
            public_id_hash=offer.public_id_hash,
            deep_link=offer.deep_link,
            content_hash=offer.content_hash,
            pickup_location=_location(offer.pickup_location),
            delivery_location=_location(offer.delivery_location),
            pickup_window_start=offer.pickup_window_start,
            pickup_window_end=offer.pickup_window_end,
            delivery_window_start=offer.delivery_window_start,
            delivery_window_end=offer.delivery_window_end,
            weight_kg=offer.weight_kg,
            loading_meters=offer.loading_meters,
            length_cm=offer.length_cm,
            width_cm=offer.width_cm,
            height_cm=offer.height_cm,
            pallets=offer.pallets,
            pieces=offer.pieces,
            required_body_types=tuple(offer.required_body_types),
            required_equipment=tuple(offer.required_equipment),
            dangerous_goods=offer.dangerous_goods,
            price_amount=offer.price_amount,
            price_currency=offer.price_currency,
            provider_company_ref=offer.provider_company_ref,
            free_text=offer.free_text,
            data_quality=tuple(DataQualityFlag(flag) for flag in offer.data_quality),
            unparseable_fields=(),
            fetched_at=offer.last_seen_at,
            retention_until=offer.retention_until,
            normalizer_version=offer.normalizer_version,
        ),
        pickup_point=pickup,
        delivery_point=delivery,
    )


async def _planned_tours(session: AsyncSession, target: Target) -> list[tuple[Tour, str]]:
    statement = (
        select(Tour, Vehicle.plate)
        .join(Vehicle, Vehicle.id == Tour.vehicle_id)
        .where(Tour.status.in_([status.value for status in PLANNED_STATUSES]))
        .order_by(Vehicle.plate, Tour.id)
    )
    if target.vehicle_id is not None:
        statement = statement.where(Tour.vehicle_id == target.vehicle_id)
    if target.tour_id is not None:
        statement = statement.where(Tour.id == target.tour_id)
    return [(row.Tour, row.plate) for row in (await session.execute(statement)).all()]


def _minutes(value: Any) -> timedelta:
    return timedelta(minutes=value)


async def _scenarios(
    settings: SettingsService,
    tour: Tour,
    target: Target,
    values: Mapping[str, Any],
) -> tuple[Scenario, Scenario, bool]:
    current: dict[str, SettingRow] = {
        key: await settings.require(key, vehicle_id=tour.vehicle_id, tour_id=tour.id)
        for key in _READ_KEYS
    }
    now = {key: row.value for key, row in current.items()}
    new = dict(now)
    for key, value in values.items():
        if reaches(target.scope, current[key].scope):
            new[key] = value
    shift = GapShift(
        start=_minutes(new[START_BUFFER]) - _minutes(now[START_BUFFER]),
        end=_minutes(new[PICKUP_BUFFER]) - _minutes(now[PICKUP_BUFFER]),
    )
    before = Scenario(rules=rules_from(now))
    after = Scenario(rules=rules_from(new), shift=shift)
    return before, after, new != now


async def _cases(
    session: AsyncSession, gap: GapPlan, vehicle: VehicleProfile, starts: Mapping[Any, datetime]
) -> list[tuple[Candidate, Offer, PreviewCase]]:
    rows = (
        await session.execute(
            select(
                Candidate,
                Offer,
                func.ST_X(Offer.pickup_point).label("px"),
                func.ST_Y(Offer.pickup_point).label("py"),
                func.ST_X(Offer.delivery_point).label("dx"),
                func.ST_Y(Offer.delivery_point).label("dy"),
            )
            .join(Offer, Offer.id == Candidate.offer_id)
            .where(
                Candidate.gap_id == gap.id,
                Candidate.status.in_(sorted(OPEN_STATUSES)),
                Offer.deleted_at.is_(None),
                Offer.public_id.is_not(None),
            )
            .order_by(Candidate.id)
        )
    ).all()
    excluded = ReasonCode.EXCLUDED_BY_ADMIN.value
    usable = [
        row
        for row in rows
        if not any(found.get("code") == excluded for found in row.Candidate.reason_codes)
    ]
    orders = await repository.orders_among(session, [row.Offer.id for row in usable])
    usable = [row for row in usable if row.Offer.id not in orders]
    positions = await repository.corridor_positions(
        session, gap.id, [row.Offer.id for row in usable]
    )
    return [
        (
            row.Candidate,
            row.Offer,
            PreviewCase(
                item=offer_item(row.Offer, _point(row.px, row.py), _point(row.dx, row.dy)),
                gap=gap,
                vehicle=vehicle,
                position=positions.get(row.Offer.id),
                day_starts=starts,
            ),
        )
        for row in usable
    ]


async def _routes(
    session: AsyncSession,
    vehicle: VehicleProfile,
    pending: Sequence[tuple[PreviewCase, Scenario, Scenario]],
    now: datetime,
) -> dict[tuple[GeoPoint, ...], RouteResult]:
    profile = profile_for(vehicle)
    if profile is None:  # without F.1 the evaluation asks for no route
        return {}
    wanted: list[tuple[GeoPoint, ...]] = []
    for case, before, after in pending:
        for scenario in (before, after):
            request = route_request(case, scenario, now=now)
            if request is not None:
                wanted.extend((request.base, request.via))
    return await cached_routes(session, list(dict.fromkeys(wanted)), profile, now=now)


def _row(
    candidate: Candidate, offer: Offer, plate: str, tour: Tour, result: CaseResult
) -> PreviewRow:
    return PreviewRow(
        candidate_id=candidate.id,
        plate=plate,
        tour_label=tour.source_ref or plate,
        status=candidate.status,
        pickup=_location(offer.pickup_location),
        delivery=_location(offer.delivery_location),
        change=result.change,
        gained=result.gained,
    )


async def buffer_example(
    session: AsyncSession, clock: Clock, target: Target, new_buffer: int | None = None
) -> BufferExample | None:
    """The earliest open return trip in reach with a known start, with the buffer that applies
    to it today, or `new_buffer` (only if the change reaches it)."""
    settings = SettingsService(session, clock)
    for tour, plate in await _planned_tours(session, target):
        gap = await session.scalar(
            select(Gap)
            .where(
                Gap.tour_id == tour.id,
                Gap.status == "OFFEN",
                Gap.gap_type == GapType.RUECKFAHRT.value,
                Gap.earliest_start.is_not(None),
            )
            .order_by(Gap.earliest_start, Gap.id)
            .limit(1)
        )
        if gap is None or gap.earliest_start is None:
            continue
        row = await settings.require(START_BUFFER, vehicle_id=tour.vehicle_id, tour_id=tour.id)
        unloaded = gap.earliest_start - _minutes(row.value)
        buffer = row.value
        if new_buffer is not None and reaches(target.scope, row.scope):
            buffer = new_buffer
        return BufferExample(
            plate=plate, unloaded=unloaded, buffer_min=buffer, start=unloaded + _minutes(buffer)
        )
    return None


async def preview(
    session: AsyncSession,
    clock: Clock,
    person_id: uuid.UUID,
    target: Target,
    values: Mapping[str, Any],
    errors: Mapping[str, str],
) -> PreviewResult:
    """What the new `values` (keys of PREVIEW_KEYS) would change for the current candidates."""
    if not await allowed(
        session,
        clock,
        person_id,
        AdminAction.EINSTELLUNG_AENDERN,
        vehicle_id=target.vehicle_id,
        tour_id=target.tour_id,
    ):
        return PreviewResult(Outcome.DENIED)
    if not await target_exists(session, target):
        return PreviewResult(Outcome.NOT_FOUND)
    problems = dict(errors)
    for key, value in values.items():
        if key in problems:
            continue
        found = scope_problem(key, target.scope)
        if found is None:
            found = SETTING_DEFINITIONS[key].problem(value) if key in PREVIEW_KEYS else NO_PREVIEW
        if found is not None:
            problems[key] = found
    if problems:
        return PreviewResult(Outcome.INVALID, errors=problems)

    now = clock.now()
    settings = SettingsService(session, clock)
    counts: Counter[PreviewChange] = Counter()
    rows: list[PreviewRow] = []
    profiles: dict[uuid.UUID, VehicleProfile] = {}
    starts_of: dict[uuid.UUID, Mapping[Any, datetime]] = {}
    for tour, plate in await _planned_tours(session, target):
        before, after, reached = await _scenarios(settings, tour, target, values)
        if tour.vehicle_id not in profiles:
            profiles[tour.vehicle_id] = await load_vehicle_profile(session, tour.vehicle_id)
            starts_of[tour.vehicle_id] = day_starts(
                await repository.planned_tours(session, tour.vehicle_id)
            )
        vehicle = profiles[tour.vehicle_id]
        for _, gap in await repository.open_gaps(session, tour.id):
            cases = await _cases(session, gap, vehicle, starts_of[tour.vehicle_id])
            if not reached:
                counts[PreviewChange.UNCHANGED] += len(cases)
                continue
            routes = await _routes(
                session, vehicle, [(case, before, after) for _, _, case in cases], now
            )
            for candidate, offer, case in cases:
                result = compare(case, before=before, after=after, now=now, routes=routes)
                counts[result.change] += 1
                if result.change is not PreviewChange.UNCHANGED:
                    rows.append(_row(candidate, offer, plate, tour, result))
    rows.sort(key=lambda row: (_ORDER.index(row.change), row.plate, row.tour_label))
    new_buffer = values.get(START_BUFFER)
    return PreviewResult(
        None,
        rows=tuple(rows),
        counts=dict(counts),
        total=sum(counts.values()),
        example=await buffer_example(session, clock, target, new_buffer),
    )
