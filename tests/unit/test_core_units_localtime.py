"""Units, local calendar days and typed adapter errors from `core`."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from dispo_assistent.core.errors import (
    AdapterError,
    InvalidResponse,
    NotConfiguredError,
    ProviderUnavailable,
    RateLimited,
)
from dispo_assistent.core.localtime import LOCAL_TIMEZONE, end_of_local_day, local_date
from dispo_assistent.core.units import tonnes_to_kg


@pytest.mark.parametrize(
    ("tonnes", "kg"),
    [("5.55", 5550), ("0.8", 800), ("0.80", 800), ("0", 0), ("99.99", 99990), ("1.234", 1234)],
)
def test_tonnes_to_kg_is_exact(tonnes: str, kg: int) -> None:
    assert tonnes_to_kg(Decimal(tonnes)) == kg


@pytest.mark.parametrize("tonnes", ["1.2345", "-0.01", "NaN", "Infinity"])
def test_tonnes_to_kg_rejects_fractions_of_a_kilogram_and_non_finite_values(tonnes: str) -> None:
    with pytest.raises(ValueError, match="tonnes"):
        tonnes_to_kg(Decimal(tonnes))


@given(st.integers(min_value=0, max_value=9999))
def test_tonnes_with_two_decimals_are_whole_tens_of_kilograms(hundredths: int) -> None:
    assert tonnes_to_kg(Decimal(hundredths) / 100) == hundredths * 10


def test_end_of_local_day_in_winter_and_summer() -> None:
    assert end_of_local_day(date(2026, 12, 8)) == datetime(2026, 12, 8, 23, 0, tzinfo=UTC)
    assert end_of_local_day(date(2026, 7, 1)) == datetime(2026, 7, 1, 22, 0, tzinfo=UTC)


def test_end_of_local_day_on_the_day_summer_time_starts_has_23_hours() -> None:
    day = date(2026, 3, 29)
    end = end_of_local_day(day)
    assert end == datetime(2026, 3, 29, 22, 0, tzinfo=UTC)
    assert end - end_of_local_day(day - timedelta(days=1)) == timedelta(hours=23)


def test_end_of_local_day_on_the_day_summer_time_ends_has_25_hours() -> None:
    day = date(2026, 10, 25)
    end = end_of_local_day(day)
    assert end == datetime(2026, 10, 25, 23, 0, tzinfo=UTC)
    assert end - end_of_local_day(day - timedelta(days=1)) == timedelta(hours=25)


@given(st.dates(min_value=date(2000, 1, 1), max_value=date(2099, 12, 30)))
def test_end_of_local_day_is_the_next_local_midnight(day: date) -> None:
    end = end_of_local_day(day)
    assert end.tzinfo is UTC
    local = end.astimezone(LOCAL_TIMEZONE)
    assert (local.date(), local.hour, local.minute, local.second) == (
        day + timedelta(days=1),
        0,
        0,
        0,
    )
    assert local_date(end - timedelta(microseconds=1)) == day
    assert local_date(end) == day + timedelta(days=1)


def test_local_date_uses_europe_berlin() -> None:
    assert local_date(datetime(2026, 12, 7, 23, 30, tzinfo=UTC)) == date(2026, 12, 8)
    assert local_date(datetime(2026, 7, 1, 21, 59, tzinfo=UTC)) == date(2026, 7, 1)


def test_local_date_rejects_naive_datetimes() -> None:
    with pytest.raises(ValueError, match="timezone"):
        local_date(datetime(2026, 12, 7, 12, 0))  # noqa: DTZ001 - naive on purpose


@pytest.mark.parametrize(
    "error", [ProviderUnavailable, RateLimited, InvalidResponse, NotConfiguredError]
)
def test_adapter_errors_share_one_base(error: type[AdapterError]) -> None:
    assert issubclass(error, AdapterError)
    assert not issubclass(error, ValueError)
