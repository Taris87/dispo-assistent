"""Use case behind the settings page: change values (WP 2.8; ARCHITECTURE 15, 24.2; DATA_MODEL
3.13).

Order like every action of the web app (worker.web_actions):

1. The right EINSTELLUNG_AENDERN, server side; without it `admin_actions` DENIED and
   ACTION_DENIED, and the input is not even looked at.
2. The input: a key the web app may not change (J82), a scope the key cannot have, or a value
   that does not fit its definition rejects the whole form; nothing is written.
3. Each changed key becomes its own settings version with SETTING_CHANGED (origin WEB) and an
   `admin_actions` row APPLIED, in one transaction (rule 8). A value equal to the current one
   of its scope writes nothing; removing a vehicle or tour value writes a version without a value
   (I113).

Effect: rule values apply from the next search run of each tour, which evaluates the open
candidates again (J86, worker.matching). Keys that shape the gaps derive the gaps of every
vehicle they reach again at once, like a changed tour (J87, I80): changed gaps become ERSETZT
and the tours are searched right away. Before that the planned tours of those vehicles are
locked in the order of their ids, like a decision locks them (I104), so a running search or
decision finishes first.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.audit.schemas import ActorType
from dispo_assistent.core.clock import Clock
from dispo_assistent.persons.schemas import AdminAction
from dispo_assistent.settings.definitions import SETTING_DEFINITIONS, validate_setting
from dispo_assistent.settings.models import Setting
from dispo_assistent.settings.schemas import SettingScope
from dispo_assistent.settings.service import SettingsService
from dispo_assistent.telegram.schemas import ActionResult
from dispo_assistent.tours.models import Tour
from dispo_assistent.tours.status import PLANNED_STATUSES
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.worker.tours import refresh_and_search
from dispo_assistent.worker.web_actions import Outcome, allowed, record_action

# Keys the gap derivation reads (worker.tours.refresh_gaps): a change derives the gaps again.
GAP_KEYS = frozenset({"gaps.start_buffer_min", "gaps.default_types", "time.pickup_buffer_min"})

NOT_CHANGEABLE = "Dieser Wert ist in der Web-App nicht änderbar."
GLOBAL_ONLY = "Dieser Wert gilt nur für alle Fahrzeuge gemeinsam."
NO_TOUR_VALUE = "Dieser Wert gilt nur für alle Fahrzeuge oder je Fahrzeug, nicht je Tour."
NOT_REMOVABLE = "Den allgemeinen Wert kann man ändern, aber nicht aufheben."
CHANGED_MEANWHILE = (
    "Inzwischen hat jemand diesen Wert geändert (Version {version}); oben steht der neue Wert. "
    "Bitte prüfen und erneut speichern."
)


@dataclass(frozen=True)
class Target:
    """Where the values apply: all vehicles, one vehicle or one tour."""

    scope: SettingScope = SettingScope.GLOBAL
    scope_id: uuid.UUID | None = None

    @property
    def vehicle_id(self) -> uuid.UUID | None:
        return self.scope_id if self.scope is SettingScope.VEHICLE else None

    @property
    def tour_id(self) -> uuid.UUID | None:
        return self.scope_id if self.scope is SettingScope.TOUR else None


@dataclass(frozen=True)
class SettingChange:
    """The wanted value of one key; `remove` takes a vehicle or tour value back (I113)."""

    key: str
    value: Any = None
    remove: bool = False


@dataclass(frozen=True)
class ChangeResult:
    outcome: Outcome
    saved: tuple[str, ...] = ()
    errors: Mapping[str, str] = field(default_factory=dict)
    refreshed_vehicles: int = 0


def scope_problem(key: str, scope: SettingScope) -> str | None:
    """Why the web app may not change `key` in `scope`, or None."""
    definition = SETTING_DEFINITIONS.get(key)
    if definition is None or not definition.changeable:
        return NOT_CHANGEABLE
    if scope not in definition.scopes:
        return NO_TOUR_VALUE if SettingScope.VEHICLE in definition.scopes else GLOBAL_ONLY
    return None


def _problem(change: SettingChange, scope: SettingScope) -> str | None:
    found = scope_problem(change.key, scope)
    if found is not None:
        return found
    if change.remove:
        return NOT_REMOVABLE if scope is SettingScope.GLOBAL else None
    return SETTING_DEFINITIONS[change.key].problem(change.value)


async def target_exists(session: AsyncSession, target: Target) -> bool:
    if target.scope is SettingScope.GLOBAL:
        return True
    model = Vehicle if target.scope is SettingScope.VEHICLE else Tour
    return await session.get(model, target.scope_id) is not None


async def value_in_scope(session: AsyncSession, key: str, target: Target) -> Setting | None:
    """The newest version of `key` in exactly this scope (also a removal), or None."""
    statement = select(Setting).where(Setting.key == key, Setting.scope == target.scope.value)
    statement = (
        statement.where(Setting.scope_id.is_(None))
        if target.scope_id is None
        else statement.where(Setting.scope_id == target.scope_id)
    )
    return await session.scalar(statement.order_by(Setting.version.desc()).limit(1))


async def _vehicles_reached(session: AsyncSession, target: Target) -> list[uuid.UUID]:
    if target.scope is SettingScope.VEHICLE:
        return [target.scope_id] if target.scope_id is not None else []
    statement = select(Tour.vehicle_id).where(
        Tour.status.in_([status.value for status in PLANNED_STATUSES])
    )
    if target.tour_id is not None:
        statement = select(Tour.vehicle_id).where(Tour.id == target.tour_id)
    return sorted(set((await session.scalars(statement)).all()))


async def _refresh(session: AsyncSession, clock: Clock, target: Target) -> int:
    vehicles = await _vehicles_reached(session, target)
    if not vehicles:
        return 0
    await session.execute(  # wait for a running search or decision, never deadlock with one
        select(Tour.id)
        .where(
            Tour.vehicle_id.in_(vehicles),
            Tour.status.in_([status.value for status in PLANNED_STATUSES]),
        )
        .order_by(Tour.id)
        .with_for_update()
    )
    for vehicle_id in vehicles:
        await refresh_and_search(session, clock, vehicle_id)
    return len(vehicles)


async def change_settings(
    session: AsyncSession,
    clock: Clock,
    person_id: uuid.UUID,
    target: Target,
    changes: Sequence[SettingChange],
    errors: Mapping[str, str],
    seen_version: int | None = None,
) -> ChangeResult:
    """Apply the parsed form (`errors`: what the form itself could not read).

    `seen_version` is the newest settings version when the form was drawn: a value someone
    else changed since then is not overwritten unseen (I120); the form comes back instead.
    """
    action = AdminAction.EINSTELLUNG_AENDERN
    if not await allowed(
        session, clock, person_id, action, vehicle_id=target.vehicle_id, tour_id=target.tour_id
    ):
        return ChangeResult(Outcome.DENIED)
    if not await target_exists(session, target):
        return ChangeResult(Outcome.NOT_FOUND)
    problems = dict(errors)
    for change in changes:
        if change.key not in problems and (found := _problem(change, target.scope)) is not None:
            problems[change.key] = found
    if problems:
        return ChangeResult(Outcome.INVALID, errors=problems)
    if seen_version is not None:
        for change in changes:
            current = await value_in_scope(session, change.key, target)
            if current is None or current.version <= seen_version:
                continue
            wanted = None if change.remove else validate_setting(change.key, change.value)
            if current.value != wanted:
                problems[change.key] = CHANGED_MEANWHILE.format(version=current.version)
        if problems:
            return ChangeResult(Outcome.INVALID, errors=problems)

    service = SettingsService(session, clock)
    saved: list[str] = []
    for change in changes:
        current = await value_in_scope(session, change.key, target)
        current_value = current.value if current is not None else None
        if change.remove:
            if current_value is None:
                continue
            row = await service.remove(
                change.key,
                scope=target.scope,
                scope_id=target.scope_id,
                changed_by=person_id,
                actor_type=ActorType.WEB,
            )
        else:
            checked = validate_setting(change.key, change.value)
            if current_value is not None and current_value == checked:
                continue
            row = await service.set(
                change.key,
                checked,
                scope=target.scope,
                scope_id=target.scope_id,
                changed_by=person_id,
                actor_type=ActorType.WEB,
            )
        await record_action(
            session,
            clock,
            person_id,
            action,
            ActionResult.APPLIED,
            vehicle_id=target.vehicle_id,
            tour_id=target.tour_id,
            payload={
                "key": change.key,
                "scope": target.scope.value,
                "scope_id": str(target.scope_id) if target.scope_id else None,
                "version": row.version,
                "removed": change.remove,
            },
        )
        saved.append(change.key)
    if not saved:
        return ChangeResult(Outcome.UNCHANGED)
    refreshed = await _refresh(session, clock, target) if GAP_KEYS.intersection(saved) else 0
    return ChangeResult(Outcome.SAVED, saved=tuple(saved), refreshed_vehicles=refreshed)
