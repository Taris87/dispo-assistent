"""The rules of the check stages (ARCHITECTURE 8). Pure: values, settings and time are parameters.

`None` means unknown (RULES.md rule 3). Each rule says what happens with an unknown value:
unknown on the offer is a completeness finding (stage 1) or, for dimensions the API never
delivers, no finding (OPEN_QUESTIONS I24); unknown on the vehicle while the offer asks for it
is a review case (stage 3u). Reason values hold limits, vehicle values and computed figures,
never offer content (OPEN_QUESTIONS I44).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta

from dispo_assistent.core.localtime import local_date
from dispo_assistent.matching.reasons import Reason, ReasonCode, reason
from dispo_assistent.matching.schemas import (
    CorridorPosition,
    OfferForMatching,
    RuleSettings,
    WeightCheck,
    WeightLight,
)
from dispo_assistent.offers.schemas import DataQualityFlag
from dispo_assistent.routing.schemas import Route
from dispo_assistent.tours.schemas import GapPlan
from dispo_assistent.vehicles.schemas import BodyType, Equipment, VehicleProfile

C = ReasonCode
METRES_PER_KM = 1000


def _km(metres: float) -> float:
    return round(metres / METRES_PER_KM, 1)


def _minutes(slack: timedelta) -> int:
    return round(slack.total_seconds() / 60)


# --- stage 1 ----------------------------------------------------------------------------------


def completeness(item: OfferForMatching) -> list[Reason]:
    """Mandatory offer data: places with a point, dates, weight, loading meters, price."""
    offer = item.offer
    found: list[Reason] = []
    places = (
        ("pickup", offer.pickup_location is None or item.pickup_point is None),
        ("delivery", offer.delivery_location is None or item.delivery_point is None),
    )
    missing = [name for name, unknown in places if unknown]
    if missing:
        found.append(reason(C.DATA_MISSING_LOCATION, missing=missing))
    windows = (
        ("pickup", offer.pickup_window_start is None or offer.pickup_window_end is None),
        ("delivery", offer.delivery_window_start is None or offer.delivery_window_end is None),
    )
    missing = [name for name, unknown in windows if unknown]
    if missing:
        found.append(reason(C.DATA_MISSING_DATES, missing=missing))
    if offer.weight_kg is None:
        found.append(reason(C.DATA_MISSING_WEIGHT))
    if offer.loading_meters is None:
        found.append(reason(C.DATA_MISSING_LOADING_METERS))
    if offer.price_amount is None or offer.price_currency is None:
        found.append(reason(C.DATA_MISSING_PRICE))
    if DataQualityFlag.CONTRADICTORY in offer.data_quality:
        found.append(reason(C.DATA_CONTRADICTORY))
    unreadable = set(offer.unparseable_fields)
    if "vehicleProperties" in unreadable or (
        "vehicleProperties.body" in unreadable and not offer.required_body_types
    ):
        found.append(reason(C.DATA_MISSING_EQUIPMENT_INFO))
    return found


# --- stage 2 ----------------------------------------------------------------------------------


def corridor(position: CorridorPosition | None, rules: RuleSettings) -> list[Reason]:
    """Both places within the corridor and the unloading place behind the loading place.

    `None` (a point is unknown) is no corridor finding; stage 1 has made it a review case.
    """
    if position is None:
        return []
    found: list[Reason] = []
    farthest = max(position.pickup_distance_m, position.delivery_distance_m)
    if farthest > rules.corridor_max_distance_km * METRES_PER_KM:
        found.append(
            reason(
                C.CORRIDOR_DISTANCE_EXCEEDED,
                distance_km=_km(farthest),
                limit_km=float(rules.corridor_max_distance_km),
            )
        )
    if position.pickup_fraction >= position.delivery_fraction:
        found.append(reason(C.CORRIDOR_WRONG_DIRECTION))
    return found


# --- stage 3 and 3u -----------------------------------------------------------------------------

_EQUIPMENT_COLUMNS = {
    Equipment.TAIL_LIFT: "has_tail_lift",
    Equipment.LOADING_CRANE: "has_loading_crane",
    Equipment.ADR: "adr_equipped",
}


def equipment_state(vehicle: VehicleProfile, required: str) -> bool | None:
    """Whether the vehicle has the item: its own column wins, then the `equipment` list.

    Not in the list means unknown, not "no"; a value outside our catalogue is unknown too.
    """
    if required not in Equipment:
        return None
    item = Equipment(required)
    column = _EQUIPMENT_COLUMNS.get(item)
    if column is not None:
        value: bool | None = getattr(vehicle, column)
        if value is not None:
            return value
    return True if item in vehicle.equipment else None


def _capacity(
    item: OfferForMatching, gap: GapPlan, unknown: list[str], found: list[Reason]
) -> None:
    offer = item.offer
    if offer.weight_kg is not None:
        if gap.free_kg is None:
            found.append(reason(C.DATA_MISSING_VEHICLE_PAYLOAD))
        elif offer.weight_kg > gap.free_kg:
            found.append(reason(C.VEH_PAYLOAD_EXCEEDED, free_kg=gap.free_kg))
    if offer.loading_meters is not None:
        if gap.free_ldm is None:
            unknown.append("loading_meters")
        elif offer.loading_meters > gap.free_ldm:
            found.append(reason(C.VEH_LOADING_METERS_EXCEEDED, free_ldm=float(gap.free_ldm)))


def total_weight(
    *,
    weight_kg: int | None,
    free_kg: int | None,
    tzgm_kg: int | None,
    payload_kg: int | None,
    curb_weight_kg: int | None,
) -> WeightCheck:
    """Total weight with the further load against F.1 (J49, J74).

    Total = empty weight + load already on the section + the offer's weight. The load on the
    section is payload minus the gap's free payload; without an entered empty weight it is
    F.1 minus payload. Any unknown value makes the light unknown (RULES.md rule 3); the review
    case then comes from the missing value itself (weight, payload or F.1).
    """
    empty = curb_weight_kg
    if empty is None and tzgm_kg is not None and payload_kg is not None:
        empty = tzgm_kg - payload_kg
    load = payload_kg - free_kg if payload_kg is not None and free_kg is not None else None
    if weight_kg is None or tzgm_kg is None or empty is None or load is None:
        return WeightCheck(light=WeightLight.UNBEKANNT, total_kg=None, limit_kg=tzgm_kg)
    total = empty + load + weight_kg
    light = WeightLight.GRUEN if total <= tzgm_kg else WeightLight.ROT
    return WeightCheck(light=light, total_kg=total, limit_kg=tzgm_kg)


def weight_light(
    *, weight_kg: int | None, free_kg: int | None, vehicle: VehicleProfile
) -> WeightCheck:
    """`total_weight` with the values of the vehicle profile."""
    return total_weight(
        weight_kg=weight_kg,
        free_kg=free_kg,
        tzgm_kg=vehicle.tzgm_kg,
        payload_kg=vehicle.payload_kg,
        curb_weight_kg=vehicle.curb_weight_kg,
    )


def _total_weight(
    item: OfferForMatching, gap: GapPlan, vehicle: VehicleProfile, found: list[Reason]
) -> None:
    """A red light discards, unless the payload check has already named the same excess."""
    check = weight_light(weight_kg=item.offer.weight_kg, free_kg=gap.free_kg, vehicle=vehicle)
    if check.light is WeightLight.ROT and not any(r.code is C.VEH_PAYLOAD_EXCEEDED for r in found):
        found.append(
            reason(C.VEH_TOTAL_WEIGHT_EXCEEDED, total_kg=check.total_kg, limit_kg=check.limit_kg)
        )


def _dimensions(
    item: OfferForMatching,
    vehicle: VehicleProfile,
    rules: RuleSettings,
    unknown: list[str],
    found: list[Reason],
) -> None:
    offer = item.offer
    checks = (
        ("cargo_length_cm", offer.length_cm, vehicle.cargo_length_cm, C.VEH_LENGTH_EXCEEDED),
        ("cargo_width_cm", offer.width_cm, vehicle.cargo_width_cm, C.VEH_WIDTH_EXCEEDED),
        ("cargo_height_cm", offer.height_cm, vehicle.cargo_height_cm, C.VEH_HEIGHT_EXCEEDED),
    )
    height_exceeded = False
    for name, required, inner, code in checks:
        if required is None:
            continue
        if inner is None:
            unknown.append(name)
        elif required > inner:
            found.append(reason(code, inner_cm=inner))
            height_exceeded = height_exceeded or code is C.VEH_HEIGHT_EXCEEDED
    if (
        offer.height_cm is not None
        and offer.height_cm >= rules.height_check_cm
        and not height_exceeded
    ):
        found.append(reason(C.HEIGHT_REQUIRES_CHECK, check_from_cm=rules.height_check_cm))


def _vehicle_kind(
    item: OfferForMatching,
    vehicle: VehicleProfile,
    unknown_equipment: list[str],
    unclear: list[str],
    found: list[Reason],
) -> bool:
    """Body type and equipment; returns whether the body type of the vehicle is unknown."""
    offer = item.offer
    body_unknown = False
    required_bodies = set(offer.required_body_types)
    if required_bodies:
        if vehicle.body_type is None:
            body_unknown = True
        elif vehicle.body_type is BodyType.OTHER and BodyType.OTHER in required_bodies:
            unclear.append("body_type")  # "other" on both sides says nothing
        elif vehicle.body_type.value not in required_bodies:
            found.append(reason(C.VEH_BODY_TYPE_MISMATCH, vehicle_body=vehicle.body_type.value))
    missing: list[str] = []
    for required in offer.required_equipment:
        state = equipment_state(vehicle, required)
        if state is False:
            missing.append(required)
        elif state is None:
            unknown_equipment.append(required)
    if missing:
        found.append(reason(C.VEH_EQUIPMENT_MISSING, equipment=missing))
    if "vehicleProperties.equipment" in offer.unparseable_fields:
        unclear.append("equipment")
    return body_unknown


def hard_rules(
    item: OfferForMatching,
    *,
    gap: GapPlan,
    vehicle: VehicleProfile,
    rules: RuleSettings,
    now: datetime,
) -> list[Reason]:
    """Stage 3 (rules without routing) and 3u (vehicle value unknown, but asked for)."""
    offer = item.offer
    found: list[Reason] = []
    unknown_dimensions: list[str] = []
    unknown_equipment: list[str] = []
    unclear: list[str] = []
    _capacity(item, gap, unknown_dimensions, found)
    _total_weight(item, gap, vehicle, found)
    _dimensions(item, vehicle, rules, unknown_dimensions, found)
    if unknown_dimensions:
        found.append(reason(C.DATA_MISSING_VEHICLE_DIMENSIONS, fields=unknown_dimensions))
    body_unknown = _vehicle_kind(item, vehicle, unknown_equipment, unclear, found)
    if body_unknown or unknown_equipment:
        values: dict[str, object] = {}
        if unknown_equipment:
            values["equipment"] = unknown_equipment
        if body_unknown:
            values["body_type"] = "unknown"
        found.append(reason(C.DATA_MISSING_VEHICLE_EQUIPMENT, **values))
    if unclear:
        found.append(reason(C.REQUIREMENT_UNCLEAR, fields=unclear))
    # OPEN_QUESTIONS I25, decided 01.12.2026: only a known "dangerous" counts, unknown is no case.
    if offer.dangerous_goods is True and rules.exclude_dangerous_goods:
        found.append(reason(C.OFFER_EXCLUDED_BY_RULE, rule="rules.exclude_dangerous_goods"))
    foreign = sorted(
        {
            place.country
            for place in (offer.pickup_location, offer.delivery_location)
            if place is not None and place.country not in vehicle.countries
        }
    )
    if foreign:
        found.append(
            reason(C.VEH_COUNTRY_NOT_ALLOWED, countries=foreign, allowed=sorted(vehicle.countries))
        )
    if offer.pickup_window_end is not None and offer.pickup_window_end <= now:
        found.append(reason(C.OFFER_EXPIRED))
    return found


# --- stage 4 ----------------------------------------------------------------------------------


def detour(base: Route, via: Route, rules: RuleSettings) -> tuple[list[Reason], int, int]:
    """Detour = gap through pickup and delivery minus the gap alone (ARCHITECTURE 8).

    Both limits apply. Without a direct distance (start = end) only the km limit can apply.
    """
    detour_m = via.distance_m - base.distance_m
    detour_s = via.duration_s - base.duration_s
    percent = detour_m * 100 / base.distance_m if base.distance_m > 0 else None
    exceeded = detour_m > rules.detour_max_km * METRES_PER_KM or (
        percent is not None and percent > rules.detour_max_percent
    )
    found: list[Reason] = []
    if exceeded:
        values: dict[str, object] = {
            "detour_km": _km(detour_m),
            "limit_km": float(rules.detour_max_km),
            "limit_percent": float(rules.detour_max_percent),
        }
        if percent is not None:
            values["detour_percent"] = round(percent, 1)
        found.append(reason(C.DETOUR_EXCEEDED, **values))
    return found, detour_m, detour_s


class _Windows:
    """Collects the time checks of one schedule: slack per window and the findings."""

    def __init__(self) -> None:
        self.slacks: list[timedelta] = []
        self.tight: list[tuple[str, timedelta]] = []
        self.found: list[Reason] = []

    def check(
        self,
        name: str,
        *,
        arrival: datetime,
        deadline: datetime,
        buffer: timedelta,
        late: ReasonCode,
    ) -> None:
        slack = deadline - arrival
        self.slacks.append(slack)
        if slack < timedelta(0):
            self.found.append(reason(late, slack_min=_minutes(slack)))
        elif slack < buffer:
            self.tight.append((name, slack))

    def reasons(self) -> list[Reason]:
        found = list(self.found)
        if self.tight:
            found.append(
                reason(
                    C.TIME_TIGHT,
                    windows=[name for name, _ in self.tight],
                    slack_min=_minutes(min(slack for _, slack in self.tight)),
                )
            )
        return found

    def slack_s(self) -> int | None:
        return round(min(self.slacks).total_seconds()) if self.slacks else None


def _workday_end(
    day_starts: Mapping[date, datetime],
    moment: datetime,
    rules: RuleSettings,
    own: Sequence[datetime] = (),
) -> datetime:
    """End of the working day `moment` falls on: the day starts with the vehicle's earliest stop
    on that local day, or with an earlier stop of the offer itself, else with `moment` (J73)."""
    day = local_date(moment)
    starts = [stop for stop in own if local_date(stop) == day]
    if day in day_starts:
        starts.append(day_starts[day])
    return min(starts, default=moment) + rules.workday


def _minutes_left(span: timedelta) -> int:
    return max(_minutes(span), 0)


def working_day(
    *,
    departure: datetime,
    loading: datetime,
    unloading: datetime,
    day_starts: Mapping[date, datetime],
    rules: RuleSettings,
) -> list[Reason]:
    """C17 and C18 as review cases, never as exclusions: overtime is possible and the dispatcher
    decides (J48, J49, J73). The unloading must start within its working day (waiting counts);
    an order loaded on the gap's own day needs the minimum remainder from the departure."""
    found: list[Reason] = []
    end = _workday_end(day_starts, unloading, rules, own=(loading,))
    if unloading > end:
        found.append(
            reason(
                C.TIME_WORKDAY_EXCEEDED,
                overtime_min=_minutes(unloading - end),
                workday_min=_minutes(rules.workday),
            )
        )
    if local_date(loading) == local_date(departure):
        remaining = _workday_end(day_starts, departure, rules) - departure
        if remaining < rules.min_remaining:
            found.append(
                reason(
                    C.TIME_WORKDAY_SHORT,
                    remaining_min=_minutes_left(remaining),
                    min_remaining_min=_minutes(rules.min_remaining),
                )
            )
    return found


def time_windows(
    item: OfferForMatching,
    *,
    gap: GapPlan,
    legs: Sequence[tuple[int, int]],
    rules: RuleSettings,
    now: datetime,
    day_starts: Mapping[date, datetime],
) -> tuple[list[Reason], int | None]:
    """Loading window, delivery window and the next fixed stop, each with its buffer, and the
    working day of the vehicle (`working_day`, from `day_starts`).

    Departure at the gap start, not before now; waiting when a window has not opened yet; no
    separate loading time (OPEN_QUESTIONS I47). `legs` are (distance_m, duration_s) of start ->
    pickup -> delivery -> end. `gap.latest_end` already holds the next tour's loading buffer
    (I35), so that stop is late only after `latest_end + pickup_buffer`. Unknown offer windows
    are not checked (stage 1 found them), nor are the windows of a contradictory offer, which
    are as good as unknown (review case DATA_CONTRADICTORY); an unknown gap start is a review
    case.
    """
    if gap.earliest_start is None:
        return [reason(C.DATA_MISSING_DATES, missing=["gap_start"])], None
    offer = item.offer
    if DataQualityFlag.CONTRADICTORY in offer.data_quality:
        offer = offer.model_copy(
            update={
                "pickup_window_start": None,
                "pickup_window_end": None,
                "delivery_window_start": None,
                "delivery_window_end": None,
            }
        )
    windows = _Windows()
    departure = max(gap.earliest_start, now)
    clock = departure + timedelta(seconds=legs[0][1])
    if offer.pickup_window_end is not None:
        windows.check(
            "pickup",
            arrival=clock,
            deadline=offer.pickup_window_end,
            buffer=rules.pickup_buffer,
            late=C.TIME_PICKUP_UNREACHABLE,
        )
    if offer.pickup_window_start is not None:
        clock = max(clock, offer.pickup_window_start)
    loading = clock
    clock += timedelta(seconds=legs[1][1])
    if offer.delivery_window_end is not None:
        windows.check(
            "delivery",
            arrival=clock,
            deadline=offer.delivery_window_end,
            buffer=rules.delivery_buffer,
            late=C.TIME_DELIVERY_UNREACHABLE,
        )
    if offer.delivery_window_start is not None:
        clock = max(clock, offer.delivery_window_start)
    workday = working_day(
        departure=departure,
        loading=loading,
        unloading=clock,
        day_starts=day_starts,
        rules=rules,
    )
    clock += timedelta(seconds=legs[2][1])
    if gap.latest_end is not None:
        windows.check(
            "next_stop",
            arrival=clock,
            deadline=gap.latest_end + rules.pickup_buffer,
            buffer=rules.pickup_buffer,
            late=C.TIME_NEXT_STOP_UNREACHABLE,
        )
    return [*windows.reasons(), *workday], windows.slack_s()
