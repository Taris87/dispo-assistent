"""Settings service: read with scope resolution, write with a new global version and an audit
event in the same transaction, seed start values on first start.

A key may only get a value in the scopes its definition names (WP 2.8). Removing a vehicle or
tour value writes a version without a value (JSON null, I113), so the history stays complete and
the next scope applies again. The audit names who changed it and from where: the web app writes
as WEB (J61), a seeded start value as SYSTEM.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Mapping
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.audit import service as audit
from dispo_assistent.audit.schemas import ActorType, AuditEventType
from dispo_assistent.core.clock import Clock
from dispo_assistent.core.ids import new_id
from dispo_assistent.settings.defaults import DefaultEntry
from dispo_assistent.settings.definitions import (
    SETTING_DEFINITIONS,
    definition_for,
    validate_setting,
)
from dispo_assistent.settings.models import Setting
from dispo_assistent.settings.resolve import SettingRow, resolve
from dispo_assistent.settings.schemas import SettingScope


class MissingSettingError(LookupError):
    """A defined key has no value in any applicable scope."""


class SettingsService:
    def __init__(self, session: AsyncSession, clock: Clock) -> None:
        self._session = session
        self._clock = clock

    async def get(
        self,
        key: str,
        *,
        vehicle_id: uuid.UUID | None = None,
        tour_id: uuid.UUID | None = None,
    ) -> SettingRow | None:
        """The effective value and its version for the asked scope, or None if unset."""
        definition_for(key)
        statement = select(Setting).where(
            Setting.key == key, or_(*self._scopes(vehicle_id, tour_id))
        )
        rows = [
            SettingRow(
                key=row.key,
                scope=SettingScope(row.scope),
                scope_id=row.scope_id,
                value=row.value,
                version=row.version,
                changed_by=row.changed_by,
                valid_from=row.valid_from,
            )
            for row in (await self._session.scalars(statement)).all()
        ]
        return resolve(rows, vehicle_id=vehicle_id, tour_id=tour_id)

    async def require(
        self,
        key: str,
        *,
        vehicle_id: uuid.UUID | None = None,
        tour_id: uuid.UUID | None = None,
    ) -> SettingRow:
        found = await self.get(key, vehicle_id=vehicle_id, tour_id=tour_id)
        if found is None:
            raise MissingSettingError(key)
        return found

    async def set(
        self,
        key: str,
        value: object,
        *,
        scope: SettingScope = SettingScope.GLOBAL,
        scope_id: uuid.UUID | None = None,
        changed_by: uuid.UUID | None,
        comment: str | None = None,
        actor_type: ActorType | None = None,
    ) -> SettingRow:
        """Write a new version of `key` for the scope and record SETTING_CHANGED."""
        self._check_scope(key, scope, scope_id)
        return await self._write(
            key,
            validate_setting(key, value),
            scope=scope,
            scope_id=scope_id,
            changed_by=changed_by,
            comment=comment,
            actor_type=actor_type,
        )

    async def remove(
        self,
        key: str,
        *,
        scope: SettingScope,
        scope_id: uuid.UUID | None = None,
        changed_by: uuid.UUID | None,
        comment: str | None = None,
        actor_type: ActorType | None = None,
    ) -> SettingRow:
        """Remove the vehicle or tour value of `key`: a new version without a value (I113)."""
        if scope is SettingScope.GLOBAL:
            raise ValueError("a GLOBAL value cannot be removed, only changed")
        self._check_scope(key, scope, scope_id)
        return await self._write(
            key,
            None,
            scope=scope,
            scope_id=scope_id,
            changed_by=changed_by,
            comment=comment,
            actor_type=actor_type,
        )

    @staticmethod
    def _check_scope(key: str, scope: SettingScope, scope_id: uuid.UUID | None) -> None:
        if (scope is SettingScope.GLOBAL) != (scope_id is None):
            raise ValueError("GLOBAL needs no scope_id; VEHICLE and TOUR need one")
        if scope not in definition_for(key).scopes:
            raise ValueError(f"{key} cannot have a value in scope {scope.value}")

    async def _write(
        self,
        key: str,
        checked: Any,
        *,
        scope: SettingScope,
        scope_id: uuid.UUID | None,
        changed_by: uuid.UUID | None,
        comment: str | None,
        actor_type: ActorType | None,
    ) -> SettingRow:
        now = self._clock.now()
        row = Setting(
            id=new_id(),
            key=key,
            scope=scope.value,
            scope_id=scope_id,
            value=checked,
            valid_from=now,
            changed_by=changed_by,
            comment=comment,
        )
        self._session.add(row)
        await self._session.flush()
        await self._session.refresh(row, attribute_names=["version"])
        if actor_type is None:
            actor_type = ActorType.ADMIN if changed_by is not None else ActorType.SYSTEM
        details: dict[str, Any] = {
            "key": key,
            "scope": scope.value,
            "scope_id": str(scope_id) if scope_id else None,
            "version": row.version,
            "value": checked,
            "comment": comment,
        }
        if checked is None:
            details["removed"] = True
        await audit.record(
            self._session,
            self._clock,
            event_type=AuditEventType.SETTING_CHANGED,
            actor_type=actor_type,
            actor_id=changed_by,
            vehicle_id=scope_id if scope is SettingScope.VEHICLE else None,
            tour_id=scope_id if scope is SettingScope.TOUR else None,
            details=details,
        )
        return SettingRow(
            key=key,
            scope=scope,
            scope_id=scope_id,
            value=checked,
            version=row.version,
            changed_by=changed_by,
            valid_from=now,
        )

    async def newest_version(
        self,
        keys: Collection[str],
        *,
        vehicle_id: uuid.UUID | None = None,
        tour_id: uuid.UUID | None = None,
    ) -> int:
        """Highest version of any of these keys that applies to the vehicle and tour (GLOBAL
        always), 0 if none: a candidate evaluated with an older settings version must be
        evaluated again (J86). A removal counts too, since the value changes with it."""
        if not keys:
            return 0
        value = await self._session.scalar(
            select(func.max(Setting.version)).where(
                Setting.key.in_(list(keys)), or_(*self._scopes(vehicle_id, tour_id))
            )
        )
        return int(value) if value is not None else 0

    @staticmethod
    def _scopes(vehicle_id: uuid.UUID | None, tour_id: uuid.UUID | None) -> list[Any]:
        conditions: list[Any] = [Setting.scope == SettingScope.GLOBAL.value]
        if vehicle_id is not None:
            conditions.append(
                (Setting.scope == SettingScope.VEHICLE.value) & (Setting.scope_id == vehicle_id)
            )
        if tour_id is not None:
            conditions.append(
                (Setting.scope == SettingScope.TOUR.value) & (Setting.scope_id == tour_id)
            )
        return conditions

    async def current_version(self) -> int:
        """Highest version written so far (0 before the first write)."""
        value = await self._session.scalar(select(func.max(Setting.version)))
        return int(value) if value is not None else 0

    async def seed_defaults(self, defaults: Mapping[str, DefaultEntry]) -> list[str]:
        """Write a GLOBAL start value for every key that has none yet; returns the seeded keys."""
        present = set(
            (
                await self._session.scalars(
                    select(Setting.key).where(Setting.scope == SettingScope.GLOBAL.value).distinct()
                )
            ).all()
        )
        seeded: list[str] = []
        for key in SETTING_DEFINITIONS:
            if key in present:
                continue
            entry = defaults[key]
            await self.set(key, entry.value, changed_by=None, comment=entry.comment)
            seeded.append(key)
        return seeded

    @staticmethod
    def keys() -> list[str]:
        return list(SETTING_DEFINITIONS)

    @staticmethod
    def describe(key: str) -> str:
        return definition_for(key).description_de

    def __repr__(self) -> str:
        return f"SettingsService(keys={len(SETTING_DEFINITIONS)})"


def as_plain(value: Any) -> Any:
    """JSONB values come back as plain Python; kept as a hook for future typed access."""
    return value
