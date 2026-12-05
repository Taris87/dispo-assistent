"""What the tour pages of the web app show, read from the database (WP 2.3; ARCHITECTURE 24.2).

Read only. Lines come as GeoJSON from PostGIS, simplified to about ten metres for drawing;
they are the routing provider's lines (RULES.md rule 4), never a straight line in their place.
A hit is a candidate of one of the tour's current gaps (not ERSETZT) that is still in play or was
decided (DATA_MODEL 5.2), or was given away to another vehicle ("vergeben an", WP 2.7); offers
whose content is deleted are counted, not shown. The detail also counts the held-back hits of the
open gaps ("Mehr anzeigen", J79) and knows whether a "Weiter suchen" waits for the worker.
"""

from __future__ import annotations

import json
import uuid
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.core.clock import Clock
from dispo_assistent.core.schemas import GeoPoint, Location
from dispo_assistent.geo.shapes import point_or_none
from dispo_assistent.matching.models import Candidate
from dispo_assistent.matching.schemas import CandidateOutcome, CandidateStatus
from dispo_assistent.matching.taken import taken_by
from dispo_assistent.offers.models import Offer
from dispo_assistent.settings.service import SettingsService
from dispo_assistent.tours.models import Gap, Tour
from dispo_assistent.tours.schemas import (
    GapStatus,
    GapType,
    OrderPlan,
    ReturnChoice,
    StopPlan,
    TourStatus,
)
from dispo_assistent.tours.status import PLANNED_STATUSES
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.worker import repository
from dispo_assistent.worker.search_requests import is_requested

SIMPLIFY_DEGREES = 0.0001  # about 10 m: the map can be zoomed in (WP 2.8 follow-up, I121)
HIT_STATUSES = (
    CandidateStatus.IN_TOUR,
    CandidateStatus.UEBERNOMMEN,
    CandidateStatus.GEMELDET,
    CandidateStatus.BEREIT,
    CandidateStatus.ZURUECKGESTELLT,
    CandidateStatus.ABGELEHNT,
    CandidateStatus.VERGEBEN,
)
MAX_HITS_SHOWN = 9  # one digit per pin on the map; the rest on the offers page (WP 2.4)


@dataclass(frozen=True)
class TourRow:
    id: uuid.UUID
    vehicle_id: uuid.UUID
    plate: str
    vehicle_label: str | None
    vehicle_class: str
    body_type: str | None
    status: TourStatus
    source: str
    source_ref: str | None
    gap_types: tuple[GapType, ...] | None
    next_search_at: datetime | None
    stops: tuple[StopPlan, ...]
    hits: int
    return_choice: ReturnChoice | None = None  # J43


@dataclass(frozen=True)
class GapRow:
    id: uuid.UUID
    gap_type: GapType
    start: Location
    end: Location
    earliest_start: datetime | None
    latest_end: datetime | None
    search_stopped: bool
    line: tuple[GeoPoint, ...] | None


@dataclass(frozen=True)
class HitRow:
    candidate_id: uuid.UUID
    status: CandidateStatus
    outcome: str
    pickup: Location | None
    delivery: Location | None
    pickup_window: tuple[datetime | None, datetime | None]
    price_amount: Decimal | None
    price_currency: str | None
    revenue_per_km_eur: Decimal | None
    pickup_point: GeoPoint | None
    taken_by: str | None = None  # VERGEBEN: the plate the offer was given to (WP 2.7)


@dataclass(frozen=True)
class TourSettings:
    corridor_km: int | float
    detour_km: int | float
    start_buffer_min: int


@dataclass(frozen=True)
class TourDetail:
    row: TourRow
    route: tuple[GeoPoint, ...] | None
    stop_points: tuple[GeoPoint | None, ...]
    gaps: tuple[GapRow, ...]
    hits: tuple[HitRow, ...]
    hidden_hits: int  # hits beyond MAX_HITS_SHOWN or with deleted offer content
    settings: TourSettings
    orders: tuple[OrderPlan, ...] = ()  # provisional orders after the tour (J44)
    held_back: int = 0  # held-back hits of the open gaps ("Mehr anzeigen", J79)
    search_requested: bool = False  # "Weiter suchen" waits for the worker (WP 2.7)


@dataclass(frozen=True)
class VehicleChoice:
    id: uuid.UUID
    plate: str
    label: str | None
    vehicle_class: str
    body_type: str | None
    is_active: bool
    home: Location | None


def _line(geojson: str | None) -> tuple[GeoPoint, ...] | None:
    if geojson is None:
        return None
    coordinates = json.loads(geojson).get("coordinates") or []
    points = tuple(GeoPoint(longitude=float(x), latitude=float(y)) for x, y, *_ in coordinates)
    return points if len(points) > 1 else None


def _simplified(column: Any) -> Any:
    return func.ST_AsGeoJSON(func.ST_Simplify(column, SIMPLIFY_DEGREES))


def _location(value: object) -> Location | None:
    return Location.model_validate(value) if value is not None else None


async def _hit_counts(session: AsyncSession, tour_ids: Collection[uuid.UUID]) -> Counter[uuid.UUID]:
    if not tour_ids:
        return Counter()
    rows = await session.execute(
        select(Gap.tour_id, func.count())
        .select_from(Candidate)
        .join(Gap, Gap.id == Candidate.gap_id)
        .where(
            Gap.tour_id.in_(list(tour_ids)),
            Gap.status != GapStatus.ERSETZT.value,
            Candidate.status.in_([status.value for status in HIT_STATUSES]),
        )
        .group_by(Gap.tour_id)
    )
    return Counter({tour_id: int(count) for tour_id, count in rows.all() if tour_id is not None})


def _status_order() -> Any:
    return case(
        (Tour.status == TourStatus.AKTIV.value, 0),
        (Tour.status == TourStatus.VOLL.value, 1),
        else_=2,
    )


async def list_tours(
    session: AsyncSession, *, finished: bool = False, tour_ids: Collection[uuid.UUID] = ()
) -> list[TourRow]:
    """Planned tours (with `finished` also cancelled and completed ones), active first."""
    statement = select(Tour, Vehicle).join(Vehicle, Vehicle.id == Tour.vehicle_id)
    if tour_ids:
        statement = statement.where(Tour.id.in_(list(tour_ids)))
    elif not finished:
        statement = statement.where(Tour.status.in_([status.value for status in PLANNED_STATUSES]))
    rows = (
        await session.execute(statement.order_by(_status_order(), Tour.created_at.desc(), Tour.id))
    ).all()
    tours = [row.Tour for row in rows]
    stops = await repository.stop_plans(session, [tour.id for tour in tours])
    hits = await _hit_counts(session, [tour.id for tour in tours])
    result = []
    for row in rows:
        tour: Tour = row.Tour
        vehicle: Vehicle = row.Vehicle
        result.append(
            TourRow(
                id=tour.id,
                vehicle_id=vehicle.id,
                plate=vehicle.plate,
                vehicle_label=vehicle.label,
                vehicle_class=vehicle.vehicle_class,
                body_type=vehicle.body_type,
                status=TourStatus(tour.status),
                source=tour.source,
                source_ref=tour.source_ref,
                gap_types=(
                    tuple(GapType(value) for value in tour.gap_types)
                    if tour.gap_types is not None
                    else None
                ),
                next_search_at=tour.next_search_at,
                stops=tuple(stops[tour.id]),
                hits=hits[tour.id],
                return_choice=(
                    ReturnChoice(tour.return_choice) if tour.return_choice is not None else None
                ),
            )
        )
    return sorted(result, key=_timetable_order)


def _timetable_order(row: TourRow) -> tuple[bool, bool, float]:
    """Planned tours first, by their first stop time; unknown times and finished tours last."""
    first = row.stops[0] if row.stops else None
    moment = (first.window_start or first.window_end) if first is not None else None
    return (
        row.status not in PLANNED_STATUSES,
        moment is None,
        moment.timestamp() if moment is not None else 0.0,
    )


async def _settings(session: AsyncSession, clock: Clock, row: TourRow) -> TourSettings:
    service = SettingsService(session, clock)
    scope = {"vehicle_id": row.vehicle_id, "tour_id": row.id}
    corridor = (await service.require("corridor.max_distance_km", **scope)).value
    detour = (await service.require("detour.max_km", **scope)).value
    buffer = (await service.require("gaps.start_buffer_min", **scope)).value
    return TourSettings(corridor_km=corridor, detour_km=detour, start_buffer_min=buffer)


async def _gaps(session: AsyncSession, tour_id: uuid.UUID) -> tuple[GapRow, ...]:
    rows = await session.execute(
        select(Gap, _simplified(Gap.line).label("line"))
        .where(Gap.tour_id == tour_id, Gap.status == GapStatus.OFFEN.value)
        .order_by(Gap.created_at, Gap.id)
    )
    return tuple(
        GapRow(
            id=row.Gap.id,
            gap_type=GapType(row.Gap.gap_type),
            start=Location.model_validate(row.Gap.start_location),
            end=Location.model_validate(row.Gap.end_location),
            earliest_start=row.Gap.earliest_start,
            latest_end=row.Gap.latest_end,
            search_stopped=row.Gap.search_stopped_at is not None,
            line=_line(row.line),
        )
        for row in rows.all()
    )


def _hit_order() -> Any:
    return case(
        *((Candidate.status == status.value, index) for index, status in enumerate(HIT_STATUSES)),
        else_=len(HIT_STATUSES),
    )


async def _hits(session: AsyncSession, tour_id: uuid.UUID) -> tuple[tuple[HitRow, ...], int]:
    rows = await session.execute(
        select(
            Candidate,
            Offer,
            func.ST_X(Offer.pickup_point).label("px"),
            func.ST_Y(Offer.pickup_point).label("py"),
        )
        .join(Gap, Gap.id == Candidate.gap_id)
        .join(Offer, Offer.id == Candidate.offer_id)
        .where(
            Gap.tour_id == tour_id,
            Gap.status != GapStatus.ERSETZT.value,
            Candidate.status.in_([status.value for status in HIT_STATUSES]),
        )
        .order_by(
            _hit_order(),
            Candidate.rank_score.desc().nulls_last(),
            Offer.pickup_window_start.nulls_last(),
            Candidate.id,
        )
    )
    shown: list[HitRow] = []
    hidden = 0
    for row in rows.all():
        candidate: Candidate = row.Candidate
        offer: Offer = row.Offer
        if offer.deleted_at is not None or len(shown) >= MAX_HITS_SHOWN:
            hidden += 1
            continue
        shown.append(
            HitRow(
                candidate_id=candidate.id,
                status=CandidateStatus(candidate.status),
                outcome=candidate.outcome,
                pickup=_location(offer.pickup_location),
                delivery=_location(offer.delivery_location),
                pickup_window=(offer.pickup_window_start, offer.pickup_window_end),
                price_amount=offer.price_amount,
                price_currency=offer.price_currency,
                revenue_per_km_eur=candidate.revenue_per_km_eur,
                pickup_point=point_or_none(row.px, row.py),
                taken_by=taken_by(candidate.reason_codes)
                if candidate.status == CandidateStatus.VERGEBEN.value
                else None,
            )
        )
    return tuple(shown), hidden


async def held_back_count(session: AsyncSession, tour_id: uuid.UUID) -> int:
    """Held-back hits of the tour's open gaps: what "Mehr anzeigen" can still show (J79)."""
    found = await session.scalar(
        select(func.count())
        .select_from(Candidate)
        .join(Gap, Gap.id == Candidate.gap_id)
        .where(
            Gap.tour_id == tour_id,
            Gap.status == GapStatus.OFFEN.value,
            Candidate.status == CandidateStatus.ZURUECKGESTELLT.value,
            Candidate.outcome == CandidateOutcome.TREFFER.value,
        )
    )
    return int(found or 0)


async def tour_detail(session: AsyncSession, clock: Clock, tour_id: uuid.UUID) -> TourDetail | None:
    """The tour with its route, open gaps with their lines, hits and the corridor settings."""
    rows = await list_tours(session, tour_ids=[tour_id])
    if not rows:
        return None
    row = rows[0]
    route = await session.scalar(select(_simplified(Tour.route_line)).where(Tour.id == tour_id))
    hits, hidden = await _hits(session, tour_id)
    return TourDetail(
        row=row,
        route=_line(route),
        stop_points=tuple(stop.point for stop in row.stops),
        gaps=await _gaps(session, tour_id),
        hits=hits,
        hidden_hits=hidden,
        settings=await _settings(session, clock, row),
        orders=tuple((await repository.provisional_orders(session, [tour_id]))[tour_id]),
        held_back=await held_back_count(session, tour_id),
        search_requested=await is_requested(session, tour_id),
    )


async def vehicle_choices(session: AsyncSession) -> list[VehicleChoice]:
    """Every vehicle by plate, active or not (the form offers the active ones)."""
    vehicles = (await session.scalars(select(Vehicle).order_by(Vehicle.plate))).all()
    return [
        VehicleChoice(
            id=vehicle.id,
            plate=vehicle.plate,
            label=vehicle.label,
            vehicle_class=vehicle.vehicle_class,
            body_type=vehicle.body_type,
            is_active=vehicle.is_active,
            home=_location(vehicle.home_location),
        )
        for vehicle in vehicles
    ]


async def vehicles_without_tour(session: AsyncSession) -> list[VehicleChoice]:
    """Active vehicles without a planned tour (the free day follows with stage 3)."""
    planned = set(
        (
            await session.scalars(
                select(Tour.vehicle_id).where(
                    Tour.status.in_([status.value for status in PLANNED_STATUSES])
                )
            )
        ).all()
    )
    return [
        choice
        for choice in await vehicle_choices(session)
        if choice.is_active and choice.id not in planned
    ]
