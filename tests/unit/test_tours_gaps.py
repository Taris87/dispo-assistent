"""Gap derivation RUECKFAHRT (ARCHITECTURE 6): target is the loading place of the vehicle's next
main tour, otherwise its home; unknown values stay unknown."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from dispo_assistent.core.schemas import GeoPoint, Location
from dispo_assistent.tours.gaps import derive_gaps, derive_return_gap, next_tour
from dispo_assistent.tours.schemas import (
    GapDraft,
    GapSkipReason,
    GapTarget,
    GapType,
    SkippedGap,
    StopPlan,
    StopType,
    TourPlan,
    TourStatus,
)
from dispo_assistent.vehicles.schemas import VehicleProfile

VEHICLE_ID = uuid.UUID("00000000-0000-7000-8000-000000000001")
HAMBURG = Location(country="DE", postal_code="20095", city="Hamburg")
KOELN = Location(country="DE", postal_code="50667", city="Köln")
FRANKFURT = Location(country="DE", postal_code="60311", city="Frankfurt am Main")
P_HAMBURG = GeoPoint(longitude=9.9931, latitude=53.5503)
P_KOELN = GeoPoint(longitude=6.9542, latitude=50.9381)
P_FRANKFURT = GeoPoint(longitude=8.6812, latitude=50.1115)
START_BUFFER = timedelta(minutes=30)
PICKUP_BUFFER = timedelta(minutes=60)


def utc(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=UTC)


def stop(sequence: int, stop_type: StopType, **changes: Any) -> StopPlan:
    values: dict[str, Any] = {
        "sequence": sequence,
        "stop_type": stop_type,
        "location": HAMBURG,
        "point": P_HAMBURG,
        "window_start": None,
        "window_end": None,
    }
    values.update(changes)
    return StopPlan(**values)


def tour(*stops: StopPlan, number: int = 1, **changes: Any) -> TourPlan:
    values: dict[str, Any] = {
        "id": uuid.UUID(int=number),
        "vehicle_id": VEHICLE_ID,
        "status": TourStatus.AKTIV,
        "gap_types": None,
        "stops": stops,
    }
    values.update(changes)
    return TourPlan(**values)


def hamburg_to_koeln(number: int = 1, **changes: Any) -> TourPlan:
    """T-01 of the fixtures: Hamburg 06:00-08:00 -> Köln 13:00-15:00 local (05:00/12:00 UTC)."""
    return tour(
        stop(1, StopType.PICKUP, window_start=utc(7, 5), window_end=utc(7, 7)),
        stop(
            2,
            StopType.DELIVERY,
            location=KOELN,
            point=P_KOELN,
            window_start=utc(7, 12),
            window_end=utc(7, 14),
        ),
        number=number,
        **changes,
    )


def frankfurt_tour(number: int, day: int, **changes: Any) -> TourPlan:
    return tour(
        stop(
            1,
            StopType.PICKUP,
            location=FRANKFURT,
            point=P_FRANKFURT,
            window_start=utc(day, 7),
            window_end=utc(day, 9),
        ),
        stop(2, StopType.DELIVERY, window_start=utc(day, 15), window_end=utc(day, 17)),
        number=number,
        **changes,
    )


def vehicle(**changes: Any) -> VehicleProfile:
    values: dict[str, Any] = {
        "id": VEHICLE_ID,
        "plate": "XX-TS 001",
        "body_type": "BOX",
        "tzgm_kg": 3500,
        "payload_kg": 1100,
        "loading_meters": Decimal("4.20"),
        "countries": ("DE",),
        "home_location": HAMBURG,
        "home_point": P_HAMBURG,
    }
    values.update(changes)
    return VehicleProfile(**values)


def derive(
    main: TourPlan, others: tuple[TourPlan, ...] = (), **vehicle_changes: Any
) -> GapDraft | SkippedGap:
    return derive_return_gap(
        main,
        vehicle=vehicle(**vehicle_changes),
        next_tour=next_tour(main, others),
        start_buffer=START_BUFFER,
        pickup_buffer=PICKUP_BUFFER,
    )


# --- with and without a next tour ---------------------------------------------------------


def test_without_a_next_tour_the_gap_returns_home() -> None:
    assert derive(hamburg_to_koeln()) == GapDraft(
        gap_type=GapType.RUECKFAHRT,
        target=GapTarget.HEIMAT,
        start_location=KOELN,
        end_location=HAMBURG,
        start_point=P_KOELN,
        end_point=P_HAMBURG,
        earliest_start=utc(7, 14, 30),  # end of the unloading window + start buffer
        latest_end=None,  # home has no deadline
        free_kg=1100,  # full capacity
        free_ldm=Decimal("4.20"),
    )


def test_with_a_next_tour_the_gap_ends_at_its_loading_place() -> None:
    gap = derive(hamburg_to_koeln(), (frankfurt_tour(2, day=9),))
    assert isinstance(gap, GapDraft)
    assert gap.target is GapTarget.NAECHSTE_TOUR
    assert (gap.end_location, gap.end_point) == (FRANKFURT, P_FRANKFURT)
    assert gap.latest_end == utc(9, 6)  # start of the loading window - pickup buffer
    assert gap.earliest_start == utc(7, 14, 30)


def test_the_earliest_following_tour_is_the_next_one() -> None:
    main = hamburg_to_koeln()
    later = frankfurt_tour(2, day=11)
    sooner = frankfurt_tour(3, day=9)
    earlier = frankfurt_tour(4, day=5)
    assert next_tour(main, (later, earlier, sooner, main)) == sooner


@pytest.mark.parametrize("status", [TourStatus.ABGESCHLOSSEN, TourStatus.STORNIERT])
def test_finished_or_cancelled_tours_are_not_next(status: TourStatus) -> None:
    main = hamburg_to_koeln()
    assert next_tour(main, (frankfurt_tour(2, day=9, status=status),)) is None


def test_a_full_tour_still_counts_as_next() -> None:
    main = hamburg_to_koeln()
    full = frankfurt_tour(2, day=9, status=TourStatus.VOLL)
    assert next_tour(main, (full,)) == full


def test_tours_of_other_vehicles_are_ignored() -> None:
    other_vehicle = frankfurt_tour(2, day=9, vehicle_id=uuid.UUID(int=99))
    assert next_tour(hamburg_to_koeln(), (other_vehicle,)) is None


def test_next_tour_without_a_pickup_stop_starts_at_its_first_stop() -> None:
    only_delivery = tour(
        stop(1, StopType.DELIVERY, location=FRANKFURT, point=P_FRANKFURT, window_start=utc(9, 7)),
        number=2,
    )
    gap = derive(hamburg_to_koeln(), (only_delivery,))
    assert isinstance(gap, GapDraft)
    assert gap.end_location == FRANKFURT


def test_next_tour_deadline_falls_back_to_the_window_end_and_may_be_unknown() -> None:
    no_start = frankfurt_tour(2, day=9)
    no_start = no_start.model_copy(
        update={"stops": (no_start.stops[0].model_copy(update={"window_start": None}),)}
    )
    gap = derive(hamburg_to_koeln(), (no_start,))
    assert isinstance(gap, GapDraft)
    assert gap.latest_end == utc(9, 8)

    no_window = tour(stop(1, StopType.PICKUP, location=FRANKFURT, point=P_FRANKFURT), number=3)
    gap = derive_return_gap(
        hamburg_to_koeln(),
        vehicle=vehicle(),
        next_tour=no_window,
        start_buffer=START_BUFFER,
        pickup_buffer=PICKUP_BUFFER,
    )
    assert isinstance(gap, GapDraft)
    assert (gap.target, gap.end_location, gap.latest_end) == (
        GapTarget.NAECHSTE_TOUR,
        FRANKFURT,
        None,
    )


# --- unknown values -------------------------------------------------------------------------


def test_unknown_capacity_stays_unknown() -> None:
    gap = derive(hamburg_to_koeln(), payload_kg=None, loading_meters=None)
    assert isinstance(gap, GapDraft)
    assert (gap.free_kg, gap.free_ldm) == (None, None)


def test_start_falls_back_to_the_window_start_and_may_be_unknown() -> None:
    main = hamburg_to_koeln()
    delivery = main.stops[1]
    only_start = main.model_copy(
        update={"stops": (main.stops[0], delivery.model_copy(update={"window_end": None}))}
    )
    gap = derive(only_start)
    assert isinstance(gap, GapDraft)
    assert gap.earliest_start == utc(7, 12, 30)

    no_window = main.model_copy(
        update={
            "stops": (
                main.stops[0],
                delivery.model_copy(update={"window_start": None, "window_end": None}),
            )
        }
    )
    gap = derive(no_window)
    assert isinstance(gap, GapDraft)
    assert gap.earliest_start is None


def test_the_last_delivery_of_a_multi_drop_tour_starts_the_gap() -> None:
    multi = tour(
        stop(1, StopType.PICKUP, window_start=utc(7, 5)),
        stop(2, StopType.DELIVERY, location=FRANKFURT, point=P_FRANKFURT, window_end=utc(7, 10)),
        stop(3, StopType.DELIVERY, location=KOELN, point=P_KOELN, window_end=utc(7, 14)),
    )
    gap = derive(multi)
    assert isinstance(gap, GapDraft)
    assert (gap.start_location, gap.earliest_start) == (KOELN, utc(7, 14, 30))


@pytest.mark.parametrize(
    ("main", "vehicle_changes", "reason"),
    [
        (tour(stop(1, StopType.PICKUP)), {}, GapSkipReason.NO_DELIVERY_STOP),
        (
            tour(stop(1, StopType.PICKUP), stop(2, StopType.DELIVERY, point=None)),
            {},
            GapSkipReason.START_POINT_UNKNOWN,
        ),
        (hamburg_to_koeln(), {"home_location": None, "home_point": None}, GapSkipReason.NO_TARGET),
        (hamburg_to_koeln(), {"home_point": None}, GapSkipReason.TARGET_POINT_UNKNOWN),
    ],
)
def test_gaps_that_cannot_be_derived_name_the_reason(
    main: TourPlan, vehicle_changes: dict[str, Any], reason: GapSkipReason
) -> None:
    assert derive(main, **vehicle_changes) == SkippedGap(gap_type=GapType.RUECKFAHRT, reason=reason)


def test_next_tour_with_an_unknown_point_is_not_guessed() -> None:
    next_one = frankfurt_tour(2, day=9)
    next_one = next_one.model_copy(
        update={"stops": (next_one.stops[0].model_copy(update={"point": None}), next_one.stops[1])}
    )
    assert derive(hamburg_to_koeln(), (next_one,)) == SkippedGap(
        gap_type=GapType.RUECKFAHRT, reason=GapSkipReason.TARGET_POINT_UNKNOWN
    )


def without_times(plan: TourPlan) -> TourPlan:
    return plan.model_copy(
        update={
            "stops": tuple(
                s.model_copy(update={"window_start": None, "window_end": None}) for s in plan.stops
            )
        }
    )


def test_unknown_tour_times_leave_the_next_tour_open() -> None:
    main = without_times(hamburg_to_koeln())
    result = derive_gaps(
        main,
        vehicle=vehicle(),
        vehicle_tours=(main, frankfurt_tour(2, day=9)),
        default_types=(GapType.RUECKFAHRT,),
        start_buffer=START_BUFFER,
        pickup_buffer=PICKUP_BUFFER,
    )
    assert result.gaps == ()
    assert result.skipped == (
        SkippedGap(gap_type=GapType.RUECKFAHRT, reason=GapSkipReason.NEXT_TOUR_UNKNOWN),
    )


def test_unknown_times_of_another_tour_leave_the_next_tour_open() -> None:
    main = hamburg_to_koeln()
    result = derive_gaps(
        main,
        vehicle=vehicle(),
        vehicle_tours=(without_times(frankfurt_tour(2, day=9)),),
        default_types=(GapType.RUECKFAHRT,),
        start_buffer=START_BUFFER,
        pickup_buffer=PICKUP_BUFFER,
    )
    assert [s.reason for s in result.skipped] == [GapSkipReason.NEXT_TOUR_UNKNOWN]


def test_unknown_tour_times_without_other_tours_still_return_home() -> None:
    main = without_times(hamburg_to_koeln())
    result = derive_gaps(
        main,
        vehicle=vehicle(),
        vehicle_tours=(main,),
        default_types=(GapType.RUECKFAHRT,),
        start_buffer=START_BUFFER,
        pickup_buffer=PICKUP_BUFFER,
    )
    assert [gap.target for gap in result.gaps] == [GapTarget.HEIMAT]
    assert result.gaps[0].earliest_start is None


# --- gap types and tour status ------------------------------------------------------------


def test_default_types_apply_and_later_stages_are_reported() -> None:
    main = hamburg_to_koeln()
    result = derive_gaps(
        main,
        vehicle=vehicle(),
        vehicle_tours=(),
        default_types=(GapType.ZULADUNG, GapType.RUECKFAHRT),
        start_buffer=START_BUFFER,
        pickup_buffer=PICKUP_BUFFER,
    )
    assert [gap.gap_type for gap in result.gaps] == [GapType.RUECKFAHRT]
    assert result.skipped == (
        SkippedGap(gap_type=GapType.ZULADUNG, reason=GapSkipReason.NOT_IN_STAGE_1),
    )


@pytest.mark.parametrize(
    ("gap_types", "expected"),
    [((), []), ((GapType.RUECKFAHRT,), [GapType.RUECKFAHRT])],
)
def test_the_tour_choice_overrides_the_default(
    gap_types: tuple[GapType, ...], expected: list[GapType]
) -> None:
    result = derive_gaps(
        hamburg_to_koeln(gap_types=gap_types),
        vehicle=vehicle(),
        vehicle_tours=(),
        default_types=(GapType.ZULADUNG,),
        start_buffer=START_BUFFER,
        pickup_buffer=PICKUP_BUFFER,
    )
    assert [gap.gap_type for gap in result.gaps] == expected
    assert result.skipped == ()


@pytest.mark.parametrize("status", [TourStatus.ABGESCHLOSSEN, TourStatus.STORNIERT])
def test_finished_or_cancelled_tours_have_no_gaps(status: TourStatus) -> None:
    result = derive_gaps(
        hamburg_to_koeln(status=status),
        vehicle=vehicle(),
        vehicle_tours=(),
        default_types=(GapType.RUECKFAHRT,),
        start_buffer=START_BUFFER,
        pickup_buffer=PICKUP_BUFFER,
    )
    assert result.gaps == ()
    assert result.skipped == ()


def test_stops_are_ordered_and_sequences_unique() -> None:
    main = tour(stop(2, StopType.DELIVERY), stop(1, StopType.PICKUP))
    assert [s.sequence for s in main.stops] == [1, 2]
    with pytest.raises(ValidationError, match="unique"):
        tour(stop(1, StopType.PICKUP), stop(1, StopType.DELIVERY))


def test_next_tour_is_none_while_the_order_is_unknown() -> None:
    main = without_times(hamburg_to_koeln())
    assert next_tour(main, (frankfurt_tour(2, day=9),)) is None


def test_derive_gaps_reports_a_gap_without_target() -> None:
    result = derive_gaps(
        hamburg_to_koeln(),
        vehicle=vehicle(home_location=None, home_point=None),
        vehicle_tours=(),
        default_types=(GapType.RUECKFAHRT,),
        start_buffer=START_BUFFER,
        pickup_buffer=PICKUP_BUFFER,
    )
    assert result.gaps == ()
    assert result.skipped == (
        SkippedGap(gap_type=GapType.RUECKFAHRT, reason=GapSkipReason.NO_TARGET),
    )
