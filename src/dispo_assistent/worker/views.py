"""Views for Telegram messages, read from the database (tours, gaps, candidates, offers)."""

from __future__ import annotations

import uuid
from collections import Counter

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.core.schemas import GeoPoint, Location
from dispo_assistent.geo.shapes import point_or_none
from dispo_assistent.matching.models import Candidate
from dispo_assistent.matching.reasons import ReasonSeverity
from dispo_assistent.matching.schemas import CandidateOutcome, CandidateStatus
from dispo_assistent.offers.models import Offer
from dispo_assistent.routing.protocols import RoutingProvider
from dispo_assistent.routing.schemas import Route, RoutingProfile
from dispo_assistent.telegram.format import (
    CandidateCounts,
    CandidateView,
    GapView,
    StopView,
    TourView,
)
from dispo_assistent.tours.models import Gap, Tour
from dispo_assistent.tours.schemas import GapStatus, GapType, TourStatus
from dispo_assistent.worker import repository


def _location(value: object) -> Location | None:
    return Location.model_validate(value) if value is not None else None


async def tour_view(session: AsyncSession, tour: Tour, plate: str) -> TourView:
    """The tour with its stops and its open gaps (searching or stopped)."""
    stops = (await repository.stop_plans(session, [tour.id]))[tour.id]
    gaps = await repository.open_gaps(session, tour.id)
    return TourView(
        plate=plate,
        status=TourStatus(tour.status),
        stops=tuple(
            StopView(stop.stop_type, stop.location, stop.window_start, stop.window_end)
            for stop in stops
            if stop.location is not None  # always: tour_stops.location is NOT NULL
        ),
        gaps=tuple(
            GapView(
                gap_id=plan.id,
                gap_type=plan.gap_type,
                start=plan.start_location,
                end=plan.end_location,
                earliest_start=plan.earliest_start,
                latest_end=plan.latest_end,
                search_stopped=row.search_stopped_at is not None,
            )
            for row, plan in gaps
        ),
        next_search_at=tour.next_search_at,
    )


async def candidate_view(session: AsyncSession, candidate: Candidate) -> CandidateView | None:
    """What a hit or review case shows; None once the offer content is deleted."""
    offer = await session.get(Offer, candidate.offer_id)
    gap = await session.get(Gap, candidate.gap_id)
    if offer is None or offer.deleted_at is not None or gap is None:
        return None
    hints = tuple(
        str(found["message_de"])
        for found in candidate.reason_codes
        if found.get("severity") == ReasonSeverity.REVIEW.value
    )
    return CandidateView(
        candidate_id=candidate.id,
        outcome=CandidateOutcome(candidate.outcome),
        gap_type=GapType(gap.gap_type),
        public_id=offer.public_id,
        pickup_location=_location(offer.pickup_location),
        pickup_window=(offer.pickup_window_start, offer.pickup_window_end),
        delivery_location=_location(offer.delivery_location),
        delivery_window=(offer.delivery_window_start, offer.delivery_window_end),
        weight_kg=offer.weight_kg,
        loading_meters=offer.loading_meters,
        body_types=tuple(offer.required_body_types),
        price_amount=offer.price_amount,
        price_currency=offer.price_currency,
        revenue_per_km_eur=candidate.revenue_per_km_eur,
        detour_m=candidate.detour_m,
        routing_provider=candidate.routing_provider,
        review_hints=hints,
        deep_link=offer.deep_link,
        approach_m=candidate.approach_m,
        approach_s=candidate.approach_s,
        approach_from=_location(gap.start_location),
    )


async def taken_over(
    session: AsyncSession,
    tour_id: uuid.UUID,
    *,
    routing: RoutingProvider | None = None,
    profile: RoutingProfile | None = None,
) -> tuple[CandidateView | None, ...]:
    """Orders taken over for the tour's current gaps, by loading time (None: content deleted).

    J47: the approach is chained. The first order keeps its approach from the gap start (the
    main tour's last unloading place); every further one gets the route from the previous
    order's unloading place to its loading place. Without a route it is unknown, never guessed.
    """
    rows = await session.execute(
        select(
            Candidate,
            func.ST_X(Offer.pickup_point).label("px"),
            func.ST_Y(Offer.pickup_point).label("py"),
            func.ST_X(Offer.delivery_point).label("dx"),
            func.ST_Y(Offer.delivery_point).label("dy"),
        )
        .join(Gap, Gap.id == Candidate.gap_id)
        .join(Offer, Offer.id == Candidate.offer_id)
        .where(
            Gap.tour_id == tour_id,
            Gap.status != GapStatus.ERSETZT.value,
            Candidate.status.in_(
                [CandidateStatus.UEBERNOMMEN.value, CandidateStatus.IN_TOUR.value]
            ),
        )
        .order_by(Offer.pickup_window_start.nulls_last(), Candidate.id)
    )
    views: list[CandidateView | None] = []
    previous: tuple[Location | None, GeoPoint | None] | None = None  # None: still the first
    for row in rows.all():
        view = await candidate_view(session, row.Candidate)
        if view is None:
            views.append(None)
            previous = (None, None)  # content deleted: the next approach cannot be told
            continue
        if previous is not None:
            origin, origin_point = previous
            pickup = point_or_none(row.px, row.py)
            distance = duration = None
            if origin_point and pickup and routing is not None and profile is not None:
                route = await routing.route([origin_point, pickup], profile)
                if isinstance(route, Route):
                    distance, duration = route.distance_m, route.duration_s
            view = view._replace(approach_m=distance, approach_s=duration, approach_from=origin)
        previous = (view.delivery_location, point_or_none(row.dx, row.dy))
        views.append(view)
    return tuple(views)


async def candidate_counts(session: AsyncSession, tour_id: uuid.UUID) -> CandidateCounts:
    """Candidates of the tour's current gaps by status, for /status."""
    rows = await session.execute(
        select(Candidate.status, func.count())
        .join(Gap, Gap.id == Candidate.gap_id)
        .where(Gap.tour_id == tour_id, Gap.status != GapStatus.ERSETZT.value)
        .group_by(Candidate.status)
    )
    counts: Counter[str] = Counter({status: int(count) for status, count in rows.all()})
    return CandidateCounts(
        reported=counts[CandidateStatus.GEMELDET.value],
        waiting=counts[CandidateStatus.BEREIT.value]
        + counts[CandidateStatus.ZURUECKGESTELLT.value],
        taken_over=counts[CandidateStatus.UEBERNOMMEN.value]
        + counts[CandidateStatus.IN_TOUR.value],
        rejected=counts[CandidateStatus.ABGELEHNT.value],
    )
