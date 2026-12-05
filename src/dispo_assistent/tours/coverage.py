"""Coverage of the planning goal (J24, J65, J68; WP 2.4; OPEN_QUESTIONS I84). Pure.

The goal: every vehicle has firmly planned main tours for its next `planning.target_days` working
days. The days looked at are the vehicle's next working days (ISO weekdays, today included); a day
is covered when a main tour of the vehicle runs on it, from the local day of its first known stop
time to the local day of its last (Europe/Berlin). A tour without any known time cannot be placed:
it covers nothing and is counted separately, so the page can say so (RULES.md rule 3).
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from dispo_assistent.core.localtime import local_date

_WEEKDAYS = range(1, 8)


@dataclass(frozen=True)
class TourSpan:
    """First and last known stop time of a main tour; None where unknown."""

    first: datetime | None
    last: datetime | None


@dataclass(frozen=True)
class Coverage:
    days: tuple[date, ...]  # the working days looked at
    covered: tuple[date, ...]
    unplaced_tours: int  # tours without any known time, not counted

    @property
    def percent(self) -> int | None:
        """Covered share of the days in whole percent; None without days."""
        if not self.days:
            return None
        return round(100 * len(self.covered) / len(self.days))


def working_days_ahead(today: date, working_days: Collection[int], count: int) -> tuple[date, ...]:
    """The next `count` working days (ISO weekdays 1 to 7) from `today` on, today included."""
    if count < 0:
        raise ValueError("count must not be negative")
    if any(weekday not in _WEEKDAYS for weekday in working_days):
        raise ValueError("a weekday is 1 (Monday) to 7 (Sunday)")
    if not working_days:
        return ()
    days: list[date] = []
    day = today
    while len(days) < count:
        if day.isoweekday() in working_days:
            days.append(day)
        day += timedelta(days=1)
    return tuple(days)


def coverage(
    today: date, working_days: Collection[int], target_days: int, spans: Sequence[TourSpan]
) -> Coverage:
    """Which of the vehicle's next `target_days` working days its main tours cover."""
    days = working_days_ahead(today, working_days, target_days)
    covered: set[date] = set()
    unplaced = 0
    for span in spans:
        first = span.first or span.last
        last = span.last or span.first
        if first is None or last is None:
            unplaced += 1
            continue
        start, end = sorted((local_date(first), local_date(last)))
        covered.update(day for day in days if start <= day <= end)
    return Coverage(days=days, covered=tuple(sorted(covered)), unplaced_tours=unplaced)


def total(coverages: Iterable[Coverage]) -> int | None:
    """Covered days of all vehicles over all their days, in whole percent; None without days."""
    days = covered = 0
    for item in coverages:
        days += len(item.days)
        covered += len(item.covered)
    if not days:
        return None
    return round(100 * covered / days)
