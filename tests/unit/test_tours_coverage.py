"""Coverage of the planning goal for the dashboard (J24, J65, J68; WP 2.4; OPEN_QUESTIONS I84):
how many of a vehicle's next working days have a firmly planned main tour. Pure."""

from datetime import UTC, date, datetime

import pytest

from dispo_assistent.tours.coverage import Coverage, TourSpan, coverage, total, working_days_ahead

MON, TUE, WED, THU, FRI, SAT, SUN = (date(2026, 12, day) for day in range(7, 14))
WEEKDAYS = (1, 2, 3, 4, 5)


def at(day: date, hour: int) -> datetime:
    """`hour` o'clock in Berlin on `day` (UTC+1 in December)."""
    return datetime(day.year, day.month, day.day, hour - 1, tzinfo=UTC)


def span(first: datetime | None, last: datetime | None) -> TourSpan:
    return TourSpan(first=first, last=last)


@pytest.mark.parametrize(
    ("today", "count", "expected"),
    [
        (MON, 3, (MON, TUE, WED)),
        (THU, 3, (THU, FRI, date(2026, 12, 14))),  # the weekend is skipped
        (SAT, 2, (date(2026, 12, 14), date(2026, 12, 15))),
        (MON, 0, ()),
    ],
)
def test_the_next_working_days_count_today(today: date, count: int, expected: tuple[date]) -> None:
    assert working_days_ahead(today, WEEKDAYS, count) == expected


def test_working_days_of_the_vehicle_decide() -> None:
    assert working_days_ahead(FRI, (6, 7), 3) == (SAT, SUN, date(2026, 12, 19))


def test_without_working_days_there_is_nothing_to_cover() -> None:
    assert working_days_ahead(MON, (), 3) == ()


@pytest.mark.parametrize(("weekdays", "count"), [((0,), 1), ((8,), 1), (WEEKDAYS, -1)])
def test_wrong_input_is_refused(weekdays: tuple[int, ...], count: int) -> None:
    with pytest.raises(ValueError, match=r"weekday|count"):
        working_days_ahead(MON, weekdays, count)


def test_a_tour_covers_every_working_day_from_its_first_to_its_last_stop() -> None:
    result = coverage(MON, WEEKDAYS, 3, [span(at(MON, 6), at(TUE, 15))])

    assert result.days == (MON, TUE, WED)
    assert result.covered == (MON, TUE)
    assert (result.percent, result.unplaced_tours) == (67, 0)


def test_tours_outside_the_days_and_overlaps_count_once() -> None:
    spans = [
        span(at(TUE, 6), at(TUE, 15)),
        span(at(TUE, 16), at(WED, 9)),
        span(at(FRI, 6), at(FRI, 9)),  # beyond the three days
        span(at(date(2026, 12, 4), 6), at(date(2026, 12, 4), 9)),  # last week
    ]

    result = coverage(MON, WEEKDAYS, 3, spans)

    assert result.covered == (TUE, WED)
    assert result.percent == 67


def test_one_known_time_places_the_tour_on_that_day() -> None:
    result = coverage(MON, WEEKDAYS, 3, [span(None, at(WED, 15)), span(at(MON, 23), None)])

    assert result.covered == (MON, WED)


def test_the_local_day_counts_not_the_utc_day() -> None:
    late = datetime(2026, 12, 7, 23, 30, tzinfo=UTC)  # Tuesday 00:30 in Berlin

    assert coverage(MON, WEEKDAYS, 3, [span(late, late)]).covered == (TUE,)


def test_a_tour_without_any_time_is_not_counted_but_named() -> None:
    result = coverage(MON, WEEKDAYS, 3, [span(None, None)])

    assert (result.covered, result.unplaced_tours, result.percent) == ((), 1, 0)


def test_swapped_times_still_cover_their_days() -> None:
    assert coverage(MON, WEEKDAYS, 3, [span(at(TUE, 15), at(MON, 6))]).covered == (MON, TUE)


def test_without_days_the_percentage_is_unknown() -> None:
    result = coverage(MON, (), 3, [span(at(MON, 6), at(MON, 9))])

    assert (result.days, result.covered, result.percent) == ((), (), None)


def test_the_total_adds_up_days_not_percentages() -> None:
    full = Coverage(days=(MON, TUE, WED), covered=(MON, TUE, WED), unplaced_tours=0)
    one = Coverage(days=(MON,), covered=(), unplaced_tours=0)
    none = Coverage(days=(), covered=(), unplaced_tours=0)

    assert total([full, one, none]) == 75
    assert total([none]) is None
    assert total([]) is None
