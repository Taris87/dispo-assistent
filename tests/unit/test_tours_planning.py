"""Planning state of a vehicle (J43, J44, J48, J49; WP 2.5): provisional orders after "Übernehme
ich", orders taken into the tour, the return choice and the start of each working day.

Rule matrix: the RUECKFAHRT starts at the last unloading of the planning state (main tour, orders
in the tour, provisional orders) and the return choice decides whether it is searched at all;
withdrawing the last order gives the gap from before; unknown values stay unknown.
"""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

from dispo_assistent.core.schemas import GeoPoint, Location
from dispo_assistent.tours.gaps import derive_gaps
from dispo_assistent.tours.planning import (
    ChainLink,
    day_starts,
    last_to_withdraw,
    next_to_confirm,
    order_count,
    order_stops,
    planned_stops,
)
from dispo_assistent.tours.schemas import (
    GapDerivation,
    GapDraft,
    GapSkipReason,
    GapTarget,
    GapType,
    OrderPlan,
    OrderStop,
    ReturnChoice,
    SkippedGap,
    StopOrigin,
    StopType,
    TourPlan,
    TourStatus,
)
from tests.unit.test_tours_gaps import (
    FRANKFURT,
    HAMBURG,
    KOELN,
    P_FRANKFURT,
    P_HAMBURG,
    P_KOELN,
    PICKUP_BUFFER,
    START_BUFFER,
    frankfurt_tour,
    hamburg_to_koeln,
    stop,
    tour,
    utc,
    vehicle,
)

DORTMUND = Location(country="DE", postal_code="44135", city="Dortmund")
BREMEN = Location(country="DE", postal_code="28195", city="Bremen")
P_DORTMUND = GeoPoint(longitude=7.4653, latitude=51.5136)
P_BREMEN = GeoPoint(longitude=8.8017, latitude=53.0793)
FIRST = uuid.UUID(int=101)
SECOND = uuid.UUID(int=102)


def order(candidate: uuid.UUID = FIRST, **changes: Any) -> OrderPlan:
    """Köln -> Dortmund on the evening of the 7th, 600 kg: a return load of T-01."""
    values: dict[str, Any] = {
        "candidate_id": candidate,
        "pickup": OrderStop(
            location=KOELN, point=P_KOELN, window_start=utc(7, 15), window_end=utc(7, 16)
        ),
        "delivery": OrderStop(
            location=DORTMUND, point=P_DORTMUND, window_start=utc(7, 17), window_end=utc(7, 18)
        ),
        "weight_kg": 600,
        "loading_meters": Decimal("2.40"),
    }
    values.update(changes)
    return OrderPlan(**values)


def second_order() -> OrderPlan:
    return order(
        SECOND,
        pickup=OrderStop(
            location=DORTMUND, point=P_DORTMUND, window_start=utc(8, 6), window_end=utc(8, 7)
        ),
        delivery=OrderStop(
            location=BREMEN, point=P_BREMEN, window_start=utc(8, 9), window_end=utc(8, 10)
        ),
        weight_kg=300,
        loading_meters=None,
    )


def derive(main: TourPlan, *others: TourPlan) -> GapDerivation:
    return derive_gaps(
        main,
        vehicle=vehicle(),
        vehicle_tours=(main, *others),
        default_types=(GapType.RUECKFAHRT,),
        start_buffer=START_BUFFER,
        pickup_buffer=PICKUP_BUFFER,
    )


def only_gap(result: GapDerivation) -> GapDraft:
    assert result.skipped == ()
    assert len(result.gaps) == 1
    return result.gaps[0]


def in_tour(main: TourPlan, *orders: OrderPlan) -> TourPlan:
    """The orders taken into the tour: their stops follow the main tour's stops."""
    stops = list(main.stops)
    for item in orders:
        stops.extend(order_stops(item, first_sequence=len(stops) + 1))
    return main.model_copy(update={"stops": tuple(stops)})


# --- planning state -------------------------------------------------------------------------


def test_order_stops_load_and_unload_the_order() -> None:
    pickup, delivery = order_stops(order(), first_sequence=3)
    assert (pickup.sequence, pickup.stop_type, pickup.origin) == (
        3,
        StopType.PICKUP,
        StopOrigin.ZWISCHENTOUR,
    )
    assert (delivery.sequence, delivery.stop_type, delivery.origin) == (
        4,
        StopType.DELIVERY,
        StopOrigin.ZWISCHENTOUR,
    )
    assert (pickup.candidate_id, delivery.candidate_id) == (FIRST, FIRST)
    assert (pickup.location, pickup.point, pickup.window_start) == (KOELN, P_KOELN, utc(7, 15))
    assert (delivery.location, delivery.window_end) == (DORTMUND, utc(7, 18))
    assert (pickup.load_change_kg, pickup.load_change_ldm) == (600, Decimal("2.40"))
    assert (delivery.load_change_kg, delivery.load_change_ldm) == (-600, Decimal("-2.40"))


def test_an_unknown_load_stays_unknown_on_both_stops() -> None:
    pickup, delivery = order_stops(order(weight_kg=None, loading_meters=None), first_sequence=3)
    assert (pickup.load_change_kg, pickup.load_change_ldm) == (None, None)
    assert (delivery.load_change_kg, delivery.load_change_ldm) == (None, None)


def test_provisional_orders_follow_the_tour_in_their_order() -> None:
    main = hamburg_to_koeln(orders=(order(), second_order()))
    stops = planned_stops(main)
    assert [s.sequence for s in stops] == [1, 2, 3, 4, 5, 6]
    assert [s.origin for s in stops] == [StopOrigin.HAUPTTOUR] * 2 + [StopOrigin.ZWISCHENTOUR] * 4
    assert [s.candidate_id for s in stops[2:]] == [FIRST, FIRST, SECOND, SECOND]
    assert planned_stops(hamburg_to_koeln()) == hamburg_to_koeln().stops


def test_order_count_counts_orders_in_the_tour_and_provisional_ones() -> None:
    assert order_count(hamburg_to_koeln()) == 0
    assert order_count(hamburg_to_koeln(orders=(order(),))) == 1
    assert order_count(in_tour(hamburg_to_koeln(orders=(second_order(),)), order())) == 2


# --- J44: further planning starts at the provisional order ------------------------------------


def test_the_return_starts_at_the_unloading_of_the_provisional_order() -> None:
    gap = only_gap(derive(hamburg_to_koeln(orders=(order(),))))
    assert gap == GapDraft(
        gap_type=GapType.RUECKFAHRT,
        target=GapTarget.HEIMAT,
        start_location=DORTMUND,
        end_location=HAMBURG,
        start_point=P_DORTMUND,
        end_point=P_HAMBURG,
        earliest_start=utc(7, 18, 30),  # end of the order's unloading window + start buffer
        latest_end=None,
        free_kg=1100,  # empty again after the order
        free_ldm=Decimal("4.20"),
    )


def test_a_chain_of_orders_continues_at_the_last_one() -> None:
    gap = only_gap(derive(hamburg_to_koeln(orders=(order(), second_order()))))
    assert (gap.start_location, gap.earliest_start) == (BREMEN, utc(8, 10, 30))


def test_withdrawing_the_last_order_restores_the_gap_from_before() -> None:
    before = derive(hamburg_to_koeln(orders=(order(),)))
    with_second = derive(hamburg_to_koeln(orders=(order(), second_order())))
    assert with_second != before
    assert derive(hamburg_to_koeln(orders=(order(),))) == before
    assert derive(hamburg_to_koeln()) == derive(hamburg_to_koeln(orders=()))
    assert only_gap(derive(hamburg_to_koeln())).start_location == KOELN


def test_an_order_taken_into_the_tour_plans_like_the_provisional_one() -> None:
    provisional = derive(hamburg_to_koeln(orders=(order(),)))
    confirmed = derive(in_tour(hamburg_to_koeln(), order()))
    assert confirmed == provisional
    mixed = derive(in_tour(hamburg_to_koeln(orders=(second_order(),)), order()))
    assert only_gap(mixed).start_location == BREMEN


def test_the_next_tour_follows_the_end_of_the_last_order() -> None:
    main = hamburg_to_koeln(orders=(order(),))
    gap = only_gap(derive(main, frankfurt_tour(2, day=9)))
    assert (gap.start_location, gap.target, gap.end_location) == (
        DORTMUND,
        GapTarget.NAECHSTE_TOUR,
        FRANKFURT,
    )
    assert (gap.end_point, gap.latest_end) == (P_FRANKFURT, utc(9, 6))


def test_an_order_with_an_unknown_unloading_point_gives_no_gap() -> None:
    unknown = OrderStop(location=DORTMUND, point=None, window_start=utc(7, 17), window_end=None)
    result = derive(hamburg_to_koeln(orders=(order(delivery=unknown),)))
    assert result.gaps == ()
    assert result.skipped == (
        SkippedGap(gap_type=GapType.RUECKFAHRT, reason=GapSkipReason.START_POINT_UNKNOWN),
    )


def test_an_order_with_unknown_unloading_times_leaves_the_start_unknown() -> None:
    unknown = OrderStop(location=DORTMUND, point=P_DORTMUND, window_start=None, window_end=None)
    gap = only_gap(derive(hamburg_to_koeln(orders=(order(delivery=unknown),))))
    assert (gap.start_location, gap.earliest_start) == (DORTMUND, None)


# --- J43: return choice ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("choice", "orders", "start", "skip"),
    [
        (None, (), KOELN, None),
        (None, ("first",), DORTMUND, None),
        (ReturnChoice.KOMPLETT, (), KOELN, None),
        (ReturnChoice.KOMPLETT, ("first", "second"), BREMEN, None),
        (ReturnChoice.EIN_AUFTRAG, (), KOELN, None),
        (ReturnChoice.EIN_AUFTRAG, ("first",), None, GapSkipReason.RETURN_FILLED),
        (ReturnChoice.EIN_AUFTRAG, ("in_tour",), None, GapSkipReason.RETURN_FILLED),
        (ReturnChoice.KEIN_AUFTRAG, (), None, GapSkipReason.RETURN_NOT_WANTED),
        (ReturnChoice.KEIN_AUFTRAG, ("first",), None, GapSkipReason.RETURN_NOT_WANTED),
    ],
)
def test_return_choice_matrix(
    choice: ReturnChoice | None,
    orders: tuple[str, ...],
    start: Location | None,
    skip: GapSkipReason | None,
) -> None:
    main = hamburg_to_koeln(return_choice=choice)
    provisional = tuple(
        {"first": order(), "second": second_order()}[name] for name in orders if name != "in_tour"
    )
    main = main.model_copy(update={"orders": provisional})
    if "in_tour" in orders:
        main = in_tour(main, order())
    result = derive(main)
    if skip is None:
        assert only_gap(result).start_location == start
    else:
        assert result.gaps == ()
        assert result.skipped == (SkippedGap(gap_type=GapType.RUECKFAHRT, reason=skip),)


# --- J48, J49: working days -----------------------------------------------------------------


def test_each_day_starts_with_the_earliest_stop_of_the_vehicle() -> None:
    main = hamburg_to_koeln(orders=(order(), second_order()))
    other = frankfurt_tour(2, day=9)
    assert day_starts((main, other)) == {
        date(2026, 12, 7): utc(7, 5),  # loading window of T-01
        date(2026, 12, 8): utc(8, 6),  # loading window of the second order
        date(2026, 12, 9): utc(9, 7),
    }


def test_a_day_is_the_local_day_and_a_window_end_stands_in_for_its_start() -> None:
    late_evening = datetime(2026, 12, 7, 23, 30, tzinfo=UTC)  # 00:30 on the 8th in Berlin
    late = tour(
        stop(1, StopType.PICKUP, window_start=None, window_end=late_evening),
        stop(2, StopType.DELIVERY),
    )
    assert day_starts((late,)) == {date(2026, 12, 8): late_evening}


@pytest.mark.parametrize("status", [TourStatus.STORNIERT, TourStatus.ABGESCHLOSSEN])
def test_cancelled_and_finished_tours_start_no_day(status: TourStatus) -> None:
    assert day_starts((hamburg_to_koeln(status=status),)) == {}


def test_a_later_stop_on_the_same_day_does_not_move_its_start() -> None:
    early = hamburg_to_koeln()
    later = frankfurt_tour(2, day=7)
    assert day_starts((later, early))[date(2026, 12, 7)] == utc(7, 5)


# --- J44: the chain of a tour's orders --------------------------------------------------------


def test_orders_are_confirmed_from_the_front_and_withdrawn_from_the_back() -> None:
    chain = (
        ChainLink(candidate_id=FIRST, in_tour=True),
        ChainLink(candidate_id=SECOND, in_tour=False),
        ChainLink(candidate_id=uuid.UUID(int=103), in_tour=False),
    )
    assert next_to_confirm(chain) == SECOND
    assert last_to_withdraw(chain) == uuid.UUID(int=103)


def test_an_order_in_the_tour_cannot_be_withdrawn() -> None:
    chain = (ChainLink(candidate_id=FIRST, in_tour=True),)
    assert next_to_confirm(chain) is None
    assert last_to_withdraw(chain) is None
    assert next_to_confirm(()) is None
    assert last_to_withdraw(()) is None
