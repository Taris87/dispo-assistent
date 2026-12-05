"""Gap derivation (ARCHITECTURE 6). Stage 1 derives RUECKFAHRT; other types are reported as
skipped until their stage. Pure: tours, vehicle, buffers and default types are parameters.

Since WP 2.5 the RUECKFAHRT starts at the last unloading of the tour's planning state, which
includes orders taken into the tour and provisional orders (J44, `tours.planning`), and the
return choice of the tour decides whether it is searched at all (J43).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta

from dispo_assistent.tours.planning import order_count, planned_stops, stop_time
from dispo_assistent.tours.schemas import (
    GapDerivation,
    GapDraft,
    GapSkipReason,
    GapTarget,
    GapType,
    ReturnChoice,
    SkippedGap,
    StopType,
    TourPlan,
)
from dispo_assistent.tours.status import PLANNED_STATUSES
from dispo_assistent.vehicles.schemas import VehicleProfile

__all__ = ["PLANNED_STATUSES", "derive_gaps", "derive_return_gap", "next_tour"]


class _OrderUnknownError(Exception):
    """The order of the vehicle's tours cannot be told because times are unknown."""


def _tour_start(tour: TourPlan) -> datetime | None:
    return stop_time(tour.stops[0], prefer_end=False)


def _tour_end(tour: TourPlan) -> datetime | None:
    end = stop_time(planned_stops(tour)[-1], prefer_end=True)
    return end if end is not None else _tour_start(tour)


def _next_tour(tour: TourPlan, vehicle_tours: Sequence[TourPlan]) -> TourPlan | None:
    others = [
        other
        for other in vehicle_tours
        if other.id != tour.id
        and other.vehicle_id == tour.vehicle_id
        and other.status in PLANNED_STATUSES
    ]
    if not others:
        return None
    reference = _tour_end(tour)
    starts = [(_tour_start(other), other) for other in others]
    if reference is None or any(start is None for start, _ in starts):
        raise _OrderUnknownError
    following = [
        (start, str(other.id), other)
        for start, other in starts
        if start is not None and start >= reference
    ]
    return min(following)[2] if following else None


def next_tour(tour: TourPlan, vehicle_tours: Sequence[TourPlan]) -> TourPlan | None:
    """The vehicle's planned tour that starts first after `tour` ends, or None.

    Raises nothing: if the order is unknown, it returns None; `derive_gaps` reports that case.
    """
    try:
        return _next_tour(tour, vehicle_tours)
    except _OrderUnknownError:
        return None


def _return_skipped(tour: TourPlan) -> GapSkipReason | None:
    """J43: "kein Auftrag" plans the way back empty; "nur ein Auftrag" once one is taken."""
    if tour.return_choice is ReturnChoice.KEIN_AUFTRAG:
        return GapSkipReason.RETURN_NOT_WANTED
    if tour.return_choice is ReturnChoice.EIN_AUFTRAG and order_count(tour):
        return GapSkipReason.RETURN_FILLED
    return None


def derive_return_gap(
    tour: TourPlan,
    *,
    vehicle: VehicleProfile,
    next_tour: TourPlan | None,
    start_buffer: timedelta,
    pickup_buffer: timedelta,
) -> GapDraft | SkippedGap:
    """RUECKFAHRT: from the last unloading stop of the planning state, after its window plus
    `start_buffer`, to the loading place of `next_tour` (by its window start minus
    `pickup_buffer`), else home."""
    gap_type = GapType.RUECKFAHRT
    skip = _return_skipped(tour)
    if skip is not None:
        return SkippedGap(gap_type=gap_type, reason=skip)
    deliveries = [stop for stop in planned_stops(tour) if stop.stop_type is StopType.DELIVERY]
    if not deliveries:
        return SkippedGap(gap_type=gap_type, reason=GapSkipReason.NO_DELIVERY_STOP)
    last = deliveries[-1]
    if last.point is None or last.location is None:
        return SkippedGap(gap_type=gap_type, reason=GapSkipReason.START_POINT_UNKNOWN)
    unloaded = stop_time(last, prefer_end=True)
    earliest_start = unloaded + start_buffer if unloaded is not None else None

    if next_tour is not None:
        pickups = [stop for stop in next_tour.stops if stop.stop_type is StopType.PICKUP]
        target_stop = pickups[0] if pickups else next_tour.stops[0]
        target, end_location, end_point = (
            GapTarget.NAECHSTE_TOUR,
            target_stop.location,
            target_stop.point,
        )
        loading = stop_time(target_stop, prefer_end=False)
        latest_end = loading - pickup_buffer if loading is not None else None
    else:
        if vehicle.home_location is None:
            return SkippedGap(gap_type=gap_type, reason=GapSkipReason.NO_TARGET)
        target, end_location, end_point = (
            GapTarget.HEIMAT,
            vehicle.home_location,
            vehicle.home_point,
        )
        latest_end = None  # home has no deadline
    if end_point is None or end_location is None:
        return SkippedGap(gap_type=gap_type, reason=GapSkipReason.TARGET_POINT_UNKNOWN)

    return GapDraft(
        gap_type=gap_type,
        target=target,
        start_location=last.location,
        end_location=end_location,
        start_point=last.point,
        end_point=end_point,
        earliest_start=earliest_start,
        latest_end=latest_end,
        free_kg=vehicle.payload_kg,  # full capacity on the way back
        free_ldm=vehicle.loading_meters,
    )


def derive_gaps(
    tour: TourPlan,
    *,
    vehicle: VehicleProfile,
    vehicle_tours: Sequence[TourPlan],
    default_types: Sequence[GapType],
    start_buffer: timedelta,
    pickup_buffer: timedelta,
) -> GapDerivation:
    """All wanted gaps of `tour`: its own gap types, else the default from settings."""
    if tour.status not in PLANNED_STATUSES:
        return GapDerivation()
    wanted = tour.gap_types if tour.gap_types is not None else tuple(default_types)
    gaps: list[GapDraft] = []
    skipped: list[SkippedGap] = []
    for gap_type in (member for member in GapType if member in wanted):
        if gap_type is not GapType.RUECKFAHRT:
            skipped.append(SkippedGap(gap_type=gap_type, reason=GapSkipReason.NOT_IN_STAGE_1))
            continue
        try:
            following = _next_tour(tour, vehicle_tours)
        except _OrderUnknownError:
            skipped.append(SkippedGap(gap_type=gap_type, reason=GapSkipReason.NEXT_TOUR_UNKNOWN))
            continue
        result = derive_return_gap(
            tour,
            vehicle=vehicle,
            next_tour=following,
            start_buffer=start_buffer,
            pickup_buffer=pickup_buffer,
        )
        if isinstance(result, GapDraft):
            gaps.append(result)
        else:
            skipped.append(result)
    return GapDerivation(gaps=tuple(gaps), skipped=tuple(skipped))
