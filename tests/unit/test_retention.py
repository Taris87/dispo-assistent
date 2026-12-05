"""Deletion job (WP 1.8): the daily run at the end of the Berlin day, also when the clocks change,
and the erasure of every offer column that is not bookkeeping."""

from datetime import UTC, datetime, timedelta

import pytest

from dispo_assistent.offers.models import Offer
from dispo_assistent.worker.retention import (
    ERASED_OFFER_CONTENT,
    KEPT_OFFER_COLUMNS,
    next_daily_run,
)


@pytest.mark.parametrize(
    ("now", "expected", "hours"),
    [
        # Winter: the Berlin day ends at 23:00 UTC; a run exactly at midnight plans the next one.
        (datetime(2026, 12, 7, 9, 0, tzinfo=UTC), datetime(2026, 12, 7, 23, 0, tzinfo=UTC), None),
        (datetime(2026, 12, 7, 23, 0, tzinfo=UTC), datetime(2026, 12, 8, 23, 0, tzinfo=UTC), 24),
        (
            datetime(2026, 12, 7, 22, 59, 59, tzinfo=UTC),
            datetime(2026, 12, 7, 23, 0, tzinfo=UTC),
            None,
        ),
        # Clocks go forward on 28.03.2027: that day has 23 hours and ends at 22:00 UTC.
        (datetime(2027, 3, 27, 23, 0, tzinfo=UTC), datetime(2027, 3, 28, 22, 0, tzinfo=UTC), 23),
        (datetime(2027, 3, 28, 22, 0, tzinfo=UTC), datetime(2027, 3, 29, 22, 0, tzinfo=UTC), 24),
        # Clocks go back on 31.10.2027: that day has 25 hours and ends at 23:00 UTC.
        (datetime(2027, 10, 30, 22, 0, tzinfo=UTC), datetime(2027, 10, 31, 23, 0, tzinfo=UTC), 25),
        (datetime(2027, 10, 31, 23, 0, tzinfo=UTC), datetime(2027, 11, 1, 23, 0, tzinfo=UTC), 24),
    ],
)
def test_the_next_run_is_the_end_of_the_berlin_day(
    now: datetime, expected: datetime, hours: int | None
) -> None:
    assert next_daily_run(now) == expected
    if hours is not None:
        assert expected - now == timedelta(hours=hours)


def test_next_daily_run_needs_an_aware_instant() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        next_daily_run(datetime(2026, 12, 7, 9, 0))  # noqa: DTZ001 - naive on purpose


def test_every_offer_column_is_either_kept_or_erased() -> None:
    """A new column in `offers` must get an erasure rule, otherwise its content would survive."""
    columns = {column.key for column in Offer.__table__.columns}
    assert KEPT_OFFER_COLUMNS | set(ERASED_OFFER_CONTENT) == columns
    assert not KEPT_OFFER_COLUMNS & set(ERASED_OFFER_CONTENT)


def test_only_bookkeeping_is_kept() -> None:
    """DATA_MODEL 3.6: id, source, public_id_hash and deleted_at stay; the rest is bookkeeping
    without offer content (OPEN_QUESTIONS I63)."""
    assert {
        "id",
        "source",
        "public_id_hash",
        "deleted_at",
        "content_hash",
        "first_seen_at",
        "last_seen_at",
        "retention_until",
        "normalizer_version",
    } == KEPT_OFFER_COLUMNS


def test_erased_values_are_empty() -> None:
    nullable = {column.key: column.nullable for column in Offer.__table__.columns}
    for key, value in ERASED_OFFER_CONTENT.items():
        if nullable[key]:
            assert value is None, key
        else:
            assert value == [], key
