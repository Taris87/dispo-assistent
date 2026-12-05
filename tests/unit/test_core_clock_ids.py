"""Clock and ID generation live in core and are injected into the domain core (RULES.md rule 7)."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from dispo_assistent.core.clock import FixedClock, SystemClock
from dispo_assistent.core.ids import new_id


def test_system_clock_returns_timezone_aware_utc() -> None:
    now = SystemClock().now()
    assert now.tzinfo is not None
    assert now.utcoffset() == timedelta(0)
    assert abs((datetime.now(UTC) - now).total_seconds()) < 5


def test_fixed_clock_returns_the_given_instant_and_can_advance() -> None:
    at = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    clock = FixedClock(at)
    assert clock.now() == at
    clock.advance(seconds=90)
    assert clock.now() == at + timedelta(seconds=90)


def test_fixed_clock_rejects_naive_datetimes() -> None:
    with pytest.raises(ValueError, match="timezone"):
        FixedClock(datetime(2026, 12, 1, 12, 0))  # noqa: DTZ001 - naive on purpose


def test_new_id_is_a_version_7_uuid() -> None:
    value = new_id()
    assert isinstance(value, uuid.UUID)
    assert value.version == 7


def test_new_ids_are_unique_and_sort_by_creation_order() -> None:
    ids = [new_id() for _ in range(50)]
    assert len(set(ids)) == 50
    assert ids == sorted(ids)
