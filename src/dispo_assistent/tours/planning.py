"""The planning state of a vehicle (J43, J44, J48, J49; WP 2.5). Pure: no database, no clock.

"Übernehme ich" plans an order provisionally: the further planning and search start at it (J44).
The planning state of a tour is therefore its own stops (main tour and orders taken into the tour
with "In Tour übernehmen") followed by the provisional orders in the order they were taken. An
order on the way back is always picked up after the previous unloading, so the orders of a tour
form a chain: it is confirmed from the front and withdrawn from the back ("die jeweils letzte
Annahme").
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict

from dispo_assistent.core.localtime import local_date
from dispo_assistent.tours.schemas import OrderPlan, StopOrigin, StopPlan, StopType, TourPlan
from dispo_assistent.tours.status import PLANNED_STATUSES


def order_stops(order: OrderPlan, *, first_sequence: int) -> tuple[StopPlan, StopPlan]:
    """Loading (+load) and unloading (-load) stop of the order; an unknown load stays unknown."""
    minus_kg = -order.weight_kg if order.weight_kg is not None else None
    minus_ldm = -order.loading_meters if order.loading_meters is not None else None
    places = (
        (order.pickup, StopType.PICKUP, order.weight_kg, order.loading_meters),
        (order.delivery, StopType.DELIVERY, minus_kg, minus_ldm),
    )
    pickup, delivery = (
        StopPlan(
            sequence=first_sequence + offset,
            stop_type=stop_type,
            location=place.location,
            point=place.point,
            window_start=place.window_start,
            window_end=place.window_end,
            load_change_kg=kg,
            load_change_ldm=ldm,
            origin=StopOrigin.ZWISCHENTOUR,
            candidate_id=order.candidate_id,
        )
        for offset, (place, stop_type, kg, ldm) in enumerate(places)
    )
    return pickup, delivery


def planned_stops(tour: TourPlan) -> tuple[StopPlan, ...]:
    """The tour's stops, then the stops of its provisional orders in their order (J44)."""
    stops = list(tour.stops)
    for order in tour.orders:
        stops.extend(order_stops(order, first_sequence=stops[-1].sequence + 1))
    return tuple(stops)


def order_count(tour: TourPlan) -> int:
    """Orders of the tour: taken into the tour or planned provisionally."""
    return sum(
        1
        for stop in planned_stops(tour)
        if stop.origin is StopOrigin.ZWISCHENTOUR and stop.stop_type is StopType.PICKUP
    )


def stop_time(stop: StopPlan, *, prefer_end: bool) -> datetime | None:
    """One instant for a stop: the preferred window bound, else the other one, else None."""
    if prefer_end:
        return stop.window_end if stop.window_end is not None else stop.window_start
    return stop.window_start if stop.window_start is not None else stop.window_end


def day_starts(tours: Sequence[TourPlan]) -> dict[date, datetime]:
    """When each working day of the vehicle starts: its earliest stop on that local day (J48,
    J49, J73). Stops without any time say nothing about a day; so do tours no longer planned."""
    starts: dict[date, datetime] = {}
    for tour in tours:
        if tour.status not in PLANNED_STATUSES:
            continue
        for stop in planned_stops(tour):
            moment = stop_time(stop, prefer_end=False)
            if moment is None:
                continue
            day = local_date(moment)
            if day not in starts or moment < starts[day]:
                starts[day] = moment
    return starts


class ChainLink(BaseModel):
    """An order of a tour in its chain: taken into the tour or still provisional."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    candidate_id: uuid.UUID
    in_tour: bool


def next_to_confirm(chain: Sequence[ChainLink]) -> uuid.UUID | None:
    """The order that "In Tour übernehmen" may confirm now: the first provisional one."""
    return next((link.candidate_id for link in chain if not link.in_tour), None)


def last_to_withdraw(chain: Sequence[ChainLink]) -> uuid.UUID | None:
    """The order that may be withdrawn: the last one, if it is still provisional (J44)."""
    if not chain or chain[-1].in_tour:
        return None
    return chain[-1].candidate_id
