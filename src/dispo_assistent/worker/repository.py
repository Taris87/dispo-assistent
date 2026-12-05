"""Database access for the tables of the pure modules `tours`, `search` and `matching` (I15).

The pure modules only define tables and value objects; reading and writing them happens here,
in the worker, which is the one place that joins adapters, domain core and database.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.core.schemas import GeoPoint, Location
from dispo_assistent.geo.corridor import corridor_columns
from dispo_assistent.geo.shapes import point_or_none
from dispo_assistent.matching.models import Candidate, Exclusion
from dispo_assistent.matching.schemas import (
    CandidateStatus,
    CorridorPosition,
    ExclusionRule,
    ExclusionScope,
)
from dispo_assistent.offers.models import Offer
from dispo_assistent.tours.gaps import PLANNED_STATUSES
from dispo_assistent.tours.models import Gap, Tour, TourStop
from dispo_assistent.tours.planning import ChainLink
from dispo_assistent.tours.schemas import (
    GapPlan,
    GapStatus,
    GapType,
    OrderPlan,
    OrderStop,
    ReturnChoice,
    StopOrigin,
    StopPlan,
    StopType,
    TourPlan,
    TourStatus,
)
from dispo_assistent.vehicles.models import Vehicle


def _required_point(longitude: float | None, latitude: float | None) -> GeoPoint:
    point = point_or_none(longitude, latitude)
    if point is None:  # pragma: no cover - gap points are NOT NULL in the schema
        raise ValueError("gap point missing")
    return point


async def find_tour_by_source_ref(session: AsyncSession, source_ref: str) -> Tour | None:
    return await session.scalar(select(Tour).where(Tour.source_ref == source_ref))


async def stop_plans(
    session: AsyncSession, tour_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, list[StopPlan]]:
    rows = (
        await session.execute(
            select(
                TourStop,
                func.ST_X(TourStop.point).label("x"),
                func.ST_Y(TourStop.point).label("y"),
            )
            .where(TourStop.tour_id.in_(tour_ids))
            .order_by(TourStop.tour_id, TourStop.sequence)
        )
    ).all()
    stops: dict[uuid.UUID, list[StopPlan]] = {tour_id: [] for tour_id in tour_ids}
    for row in rows:
        stop: TourStop = row.TourStop
        stops[stop.tour_id].append(
            StopPlan(
                sequence=stop.sequence,
                stop_type=StopType(stop.stop_type),
                location=Location.model_validate(stop.location),
                point=point_or_none(row.x, row.y),
                window_start=stop.window_start,
                window_end=stop.window_end,
                load_change_kg=stop.load_change_kg,
                load_change_ldm=stop.load_change_ldm,
                origin=StopOrigin(stop.origin),
                candidate_id=stop.candidate_id,
            )
        )
    return stops


# J58: from "Übernehme ich" on the offer is an order; the chain of a tour holds both kinds.
ORDER_STATUSES = (CandidateStatus.UEBERNOMMEN.value, CandidateStatus.IN_TOUR.value)


def _order_place(location: object) -> Location | None:
    return Location.model_validate(location) if location is not None else None


async def provisional_orders(
    session: AsyncSession, tour_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, list[OrderPlan]]:
    """Orders taken over but not yet in the tour (UEBERNOMMEN), per tour in the order they were
    taken: by the creation of the gap they were taken in (J44). The offer of an order is frozen
    (J72), so its content is the one of the moment it was taken."""
    orders: dict[uuid.UUID, list[OrderPlan]] = {tour_id: [] for tour_id in tour_ids}
    if not tour_ids:
        return orders
    rows = (
        await session.execute(
            select(
                Candidate.id,
                Gap.tour_id,
                Offer,
                func.ST_X(Offer.pickup_point).label("px"),
                func.ST_Y(Offer.pickup_point).label("py"),
                func.ST_X(Offer.delivery_point).label("dx"),
                func.ST_Y(Offer.delivery_point).label("dy"),
            )
            .join(Gap, Gap.id == Candidate.gap_id)
            .join(Offer, Offer.id == Candidate.offer_id)
            .where(
                Gap.tour_id.in_(list(tour_ids)),
                Candidate.status == CandidateStatus.UEBERNOMMEN.value,
            )
            .order_by(Gap.created_at, Gap.id)
        )
    ).all()
    for row in rows:
        offer: Offer = row.Offer
        orders[row.tour_id].append(
            OrderPlan(
                candidate_id=row.id,
                pickup=OrderStop(
                    location=_order_place(offer.pickup_location),
                    point=point_or_none(row.px, row.py),
                    window_start=offer.pickup_window_start,
                    window_end=offer.pickup_window_end,
                ),
                delivery=OrderStop(
                    location=_order_place(offer.delivery_location),
                    point=point_or_none(row.dx, row.dy),
                    window_start=offer.delivery_window_start,
                    window_end=offer.delivery_window_end,
                ),
                weight_kg=offer.weight_kg,
                loading_meters=offer.loading_meters,
            )
        )
    return orders


async def order_chain(session: AsyncSession, tour_id: uuid.UUID) -> list[ChainLink]:
    """The tour's orders (in the tour or provisional) in the order they were taken (J44)."""
    rows = (
        await session.execute(
            select(Candidate.id, Candidate.status)
            .join(Gap, Gap.id == Candidate.gap_id)
            .where(Gap.tour_id == tour_id, Candidate.status.in_(ORDER_STATUSES))
            .order_by(Gap.created_at, Gap.id)
        )
    ).all()
    return [
        ChainLink(candidate_id=row.id, in_tour=row.status == CandidateStatus.IN_TOUR.value)
        for row in rows
    ]


async def orders_among(session: AsyncSession, offer_ids: Collection[uuid.UUID]) -> set[uuid.UUID]:
    """The offers among `offer_ids` that are orders already (a candidate UEBERNOMMEN or
    IN_TOUR): they are not evaluated again for any gap (J58, J72)."""
    if not offer_ids:
        return set()
    found = await session.scalars(
        select(Candidate.offer_id)
        .where(Candidate.offer_id.in_(list(offer_ids)), Candidate.status.in_(ORDER_STATUSES))
        .distinct()
    )
    return set(found)


async def exclusion_rules(
    session: AsyncSession, offer_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, list[ExclusionRule]]:
    """The stored exclusions of these offers, matched by the hash of the offer number (J59)."""
    if not offer_ids:
        return {}
    rows = await session.execute(
        select(Offer.id, Exclusion.scope, Exclusion.tour_id)
        .join(Exclusion, Exclusion.offer_public_id_hash == Offer.public_id_hash)
        .where(Offer.id.in_(list(offer_ids)))
    )
    found: dict[uuid.UUID, list[ExclusionRule]] = {}
    for offer_id, scope, tour_id in rows.all():
        found.setdefault(offer_id, []).append(
            ExclusionRule(scope=ExclusionScope(scope), tour_id=tour_id)
        )
    return found


async def is_order(session: AsyncSession, offer_id: uuid.UUID) -> bool:
    """Whether the offer is an order: its content is frozen while it is (J72)."""
    return bool(await orders_among(session, [offer_id]))


def _plan(tour: Tour, stops: list[StopPlan], orders: list[OrderPlan]) -> TourPlan:
    return TourPlan(
        id=tour.id,
        vehicle_id=tour.vehicle_id,
        status=TourStatus(tour.status),
        gap_types=(
            tuple(GapType(value) for value in tour.gap_types)
            if tour.gap_types is not None
            else None
        ),
        stops=tuple(stops),
        return_choice=ReturnChoice(tour.return_choice) if tour.return_choice else None,
        orders=tuple(orders),
    )


async def planned_tours(session: AsyncSession, vehicle_id: uuid.UUID) -> list[TourPlan]:
    """The vehicle's tours in status AKTIV or VOLL that have stops."""
    tours = (
        await session.scalars(
            select(Tour)
            .where(
                Tour.vehicle_id == vehicle_id,
                Tour.status.in_([status.value for status in PLANNED_STATUSES]),
            )
            .order_by(Tour.created_at, Tour.id)
        )
    ).all()
    ids = [tour.id for tour in tours]
    stops = await stop_plans(session, ids)
    orders = await provisional_orders(session, ids)
    return [_plan(tour, stops[tour.id], orders[tour.id]) for tour in tours if stops[tour.id]]


async def tour_stop_points(session: AsyncSession, tour_id: uuid.UUID) -> list[GeoPoint | None]:
    stops = await stop_plans(session, [tour_id])
    return [stop.point for stop in stops[tour_id]]


async def open_gaps(session: AsyncSession, tour_id: uuid.UUID) -> list[tuple[Gap, GapPlan]]:
    """The tour's gaps in status OFFEN, as row and as value object."""
    rows = (
        await session.execute(
            select(
                Gap,
                func.ST_X(Gap.start_point).label("sx"),
                func.ST_Y(Gap.start_point).label("sy"),
                func.ST_X(Gap.end_point).label("ex"),
                func.ST_Y(Gap.end_point).label("ey"),
            )
            .where(Gap.tour_id == tour_id, Gap.status == GapStatus.OFFEN.value)
            .order_by(Gap.created_at, Gap.id)
        )
    ).all()
    result: list[tuple[Gap, GapPlan]] = []
    for row in rows:
        gap: Gap = row.Gap
        plan = GapPlan(
            id=gap.id,
            tour_id=gap.tour_id,
            vehicle_id=gap.vehicle_id,
            gap_type=GapType(gap.gap_type),
            status=GapStatus(gap.status),
            start_location=Location.model_validate(gap.start_location),
            end_location=Location.model_validate(gap.end_location),
            start_point=_required_point(row.sx, row.sy),
            end_point=_required_point(row.ex, row.ey),
            earliest_start=gap.earliest_start,
            latest_end=gap.latest_end,
            free_kg=gap.free_kg,
            free_ldm=gap.free_ldm,
        )
        result.append((gap, plan))
    return result


async def claim_due_tour(
    session: AsyncSession, now: datetime, *, exclude: Collection[uuid.UUID] = ()
) -> Tour | None:
    """Lock the most overdue active tour of an active vehicle; tours locked by another worker
    are skipped. A tour of an inactive vehicle stays due and runs once the vehicle is active
    again (OPEN_QUESTIONS I73)."""
    statement = (
        select(Tour)
        .join(Vehicle, Vehicle.id == Tour.vehicle_id)
        .where(
            Tour.status == TourStatus.AKTIV.value,
            Tour.next_search_at.is_not(None),
            Tour.next_search_at <= now,
            Vehicle.is_active.is_(True),
        )
        .order_by(Tour.next_search_at, Tour.id)
        .limit(1)
        .with_for_update(of=Tour, skip_locked=True)
    )
    if exclude:
        statement = statement.where(Tour.id.not_in(list(exclude)))
    return await session.scalar(statement)


async def candidates_for(
    session: AsyncSession, gap_id: uuid.UUID, offer_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, Candidate]:
    """The gap's candidates for these offers, locked for the evaluation, by offer id."""
    if not offer_ids:
        return {}
    rows = await session.scalars(
        select(Candidate)
        .where(Candidate.gap_id == gap_id, Candidate.offer_id.in_(list(offer_ids)))
        .with_for_update()
    )
    return {candidate.offer_id: candidate for candidate in rows}


async def corridor_positions(
    session: AsyncSession, gap_id: uuid.UUID, offer_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, CorridorPosition]:
    """PostGIS pre-filter (ARCHITECTURE 8): where each offer lies relative to the gap line.

    Offers without both points and a gap without a line give no position.
    """
    if not offer_ids:
        return {}
    rows = await session.execute(
        select(Offer.id, *corridor_columns(Gap.line, Offer.pickup_point, Offer.delivery_point))
        .select_from(Offer)
        .join(Gap, Gap.id == gap_id)
        .where(
            Offer.id.in_(list(offer_ids)),
            Offer.pickup_point.is_not(None),
            Offer.delivery_point.is_not(None),
            Gap.line.is_not(None),
        )
    )
    return {
        row.id: CorridorPosition(
            pickup_distance_m=row.pickup_distance_m,
            delivery_distance_m=row.delivery_distance_m,
            pickup_fraction=row.pickup_fraction,
            delivery_fraction=row.delivery_fraction,
        )
        for row in rows
    }


async def gap_has_line(session: AsyncSession, gap_id: uuid.UUID) -> bool:
    """Whether the gap's route line exists (the corridor needs it)."""
    return bool(await session.scalar(select(Gap.line.is_not(None)).where(Gap.id == gap_id)))


async def planned_tours_of(session: AsyncSession, vehicle_id: uuid.UUID) -> list[Tour]:
    """The vehicle's tours in status AKTIV or VOLL, oldest first."""
    return list(
        (
            await session.scalars(
                select(Tour)
                .where(
                    Tour.vehicle_id == vehicle_id,
                    Tour.status.in_([status.value for status in PLANNED_STATUSES]),
                )
                .order_by(Tour.created_at, Tour.id)
            )
        ).all()
    )
