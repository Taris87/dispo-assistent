"""Pure scope resolution for settings: the more specific scope wins, then the highest version
(DATA_MODEL 3.13, ARCHITECTURE 15).

A version without a value (JSON null) removes a vehicle or tour value again (WP 2.8, I113):
when it is the newest version of its scope, the next scope applies, as if the specific value had
never been set. A GLOBAL value is never removed (validation rejects an empty value).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from dispo_assistent.settings.schemas import SettingScope


@dataclass(frozen=True)
class SettingRow:
    key: str
    scope: SettingScope
    scope_id: uuid.UUID | None
    value: Any
    version: int
    # Who wrote the version and since when (WP 2.8); None: start value or not loaded.
    changed_by: uuid.UUID | None = None
    valid_from: datetime | None = None

    @property
    def removed(self) -> bool:
        """This version removes the value of its scope (I113)."""
        return self.value is None


def _best(
    rows: Iterable[SettingRow], scope: SettingScope, scope_id: uuid.UUID | None
) -> SettingRow | None:
    matching = [row for row in rows if row.scope is scope and row.scope_id == scope_id]
    if not matching:
        return None
    newest = max(matching, key=lambda row: row.version)
    return None if newest.removed else newest


def resolve(
    rows: Iterable[SettingRow],
    *,
    vehicle_id: uuid.UUID | None = None,
    tour_id: uuid.UUID | None = None,
) -> SettingRow | None:
    """TOUR (if asked) beats VEHICLE (if asked) beats GLOBAL; within a scope the newest version."""
    rows = list(rows)
    if tour_id is not None:
        found = _best(rows, SettingScope.TOUR, tour_id)
        if found is not None:
            return found
    if vehicle_id is not None:
        found = _best(rows, SettingScope.VEHICLE, vehicle_id)
        if found is not None:
            return found
    return _best(rows, SettingScope.GLOBAL, None)


_SPECIFICITY = {SettingScope.GLOBAL: 0, SettingScope.VEHICLE: 1, SettingScope.TOUR: 2}


def reaches(change: SettingScope, effective: SettingScope) -> bool:
    """Whether a new value in scope `change` would apply where today a value of scope
    `effective` applies (same vehicle or tour): a more specific value keeps applying."""
    return _SPECIFICITY[effective] <= _SPECIFICITY[change]
