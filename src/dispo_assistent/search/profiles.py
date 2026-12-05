"""Search profile "Umkreis-Paar" (ARCHITECTURE 7.2) as an exchange filter object.

Pure: gap, vehicle, settings values and the current time are parameters. A vehicle value that
is unknown sets no filter; the candidate becomes a review case later (ARCHITECTURE 7.2).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal

from dispo_assistent.core.localtime import local_date
from dispo_assistent.core.schemas import GeoPoint, Location
from dispo_assistent.exchange.schemas import (
    BODY_TO_OWN,
    Address,
    Area,
    AreaSearch,
    DateInterval,
    FreightOfferSearch,
    GeoCoordinate,
    MetreRange,
    TonRange,
    VehicleBody,
    VehicleProperties,
    VehicleType,
)
from dispo_assistent.search.schemas import ProfileSkipReason
from dispo_assistent.tours.schemas import GapPlan
from dispo_assistent.vehicles.schemas import BodyType, VehicleProfile

_API_MAXIMUM = Decimal("99.99")  # "Tons" and "Metres": at most 99.99
_HUNDREDTHS = Decimal("0.01")

# Own body -> every exchange body that maps onto it (inverse of OPEN_QUESTIONS I26). OTHER has
# no exchange counterpart and therefore sets no filter.
_EXCHANGE_BODIES: Mapping[BodyType, tuple[VehicleBody, ...]] = {
    own: tuple(body for body in VehicleBody if BODY_TO_OWN.get(body) is own)
    for own in BodyType
    if own is not BodyType.OTHER
}

# exchange vehicle types by their upper mass, as the type names state.
_VEHICLE_TYPES: tuple[tuple[int, VehicleType], ...] = (
    (3500, VehicleType.VEHICLE_UP_TO_3_5_T),
    (7500, VehicleType.VEHICLE_UP_TO_7_5_T),
    (12000, VehicleType.VEHICLE_UP_TO_12_T),
)


def _area(location: Location, point: GeoPoint, radius_km: float) -> AreaSearch:
    address = Address(
        country=location.country,
        postal_code=location.postal_code,
        city=location.city,
        geo_coordinate=GeoCoordinate(longitude=point.longitude, latitude=point.latitude),
    )
    return AreaSearch(area=Area(address=address, size_km=math.ceil(radius_km)))


def _loading_dates(gap: GapPlan, *, horizon_days: int, now: datetime) -> DateInterval | None:
    today = local_date(now)
    first: date = today
    if gap.earliest_start is not None:
        first = max(today, local_date(gap.earliest_start))
    last = today + timedelta(days=horizon_days)
    if gap.latest_end is not None:
        last = min(last, local_date(gap.latest_end))
    if first > last:
        return None
    return DateInterval(start=first, end=last)


def _upper(value: Decimal) -> Decimal:
    return min(value.quantize(_HUNDREDTHS, rounding=ROUND_FLOOR), _API_MAXIMUM)


def _vehicle_properties(vehicle: VehicleProfile) -> VehicleProperties | None:
    """Body and type are both mandatory in the filter: without either, no vehicle filter."""
    bodies = _EXCHANGE_BODIES.get(vehicle.body_type) if vehicle.body_type is not None else None
    if not bodies or vehicle.tzgm_kg is None:
        return None
    for upper_kg, vehicle_type in _VEHICLE_TYPES:
        if vehicle.tzgm_kg <= upper_kg:
            return VehicleProperties(body=bodies, type=(vehicle_type,))
    return None  # heavier vehicles: TRAILER or WAGGON_AND_DRAG cannot be told from the mass


def area_pair_profile(
    gap: GapPlan,
    vehicle: VehicleProfile,
    *,
    area_radius_km: float,
    horizon_days: int,
    now: datetime,
) -> FreightOfferSearch | ProfileSkipReason:
    """The exchange search for `gap`, or the reason why the gap is not searched."""
    if {gap.start_location.country, gap.end_location.country} - set(vehicle.countries):
        return ProfileSkipReason.COUNTRY_NOT_ALLOWED
    loading_date = _loading_dates(gap, horizon_days=horizon_days, now=now)
    if loading_date is None:
        return ProfileSkipReason.OUTSIDE_HORIZON
    weight = (
        TonRange(inclusive_maximum=_upper(Decimal(gap.free_kg) / 1000))
        if gap.free_kg is not None
        else None
    )
    length = (
        MetreRange(inclusive_maximum=_upper(gap.free_ldm)) if gap.free_ldm is not None else None
    )
    return FreightOfferSearch(
        inclusive_right_upper_bound_date_time=now,
        start_location=_area(gap.start_location, gap.start_point, area_radius_km),
        destination_location=_area(gap.end_location, gap.end_point, area_radius_km),
        loading_date=loading_date,
        weight_range_t=weight,
        length_range_m=length,
        vehicle_properties=_vehicle_properties(vehicle),
    )
