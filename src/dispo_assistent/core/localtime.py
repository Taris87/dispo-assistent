"""Local calendar days in Europe/Berlin (DATA_MODEL: store UTC, display and delete by Berlin days).

The loading day ends at the next local midnight. On the days the clocks change a local day has
23 or 25 hours; the conversion goes through `zoneinfo`, never through a fixed offset.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

LOCAL_TIMEZONE = ZoneInfo("Europe/Berlin")


def local_date(instant: datetime, tz: ZoneInfo = LOCAL_TIMEZONE) -> date:
    """Calendar day of `instant` in `tz`."""
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError("local_date needs a timezone-aware datetime")
    return instant.astimezone(tz).date()


def end_of_local_day(day: date, tz: ZoneInfo = LOCAL_TIMEZONE) -> datetime:
    """The instant (UTC) at which `day` ends in `tz`: the following local midnight, exclusive."""
    next_midnight = datetime.combine(day + timedelta(days=1), time(0), tzinfo=tz)
    return next_midnight.astimezone(UTC)
