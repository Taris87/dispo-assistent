"""Permission table Rolle x Aktion (DATA_MODEL 3.10) and the server-side check of every action
(ARCHITECTURE 11.3, 24.3, SECURITY T3). Start values: ADMIN everything, every other role
nothing. Changes at runtime are data, never code. A missing row, an unknown or a deactivated
person means no. Telegram finds the person by Telegram user id, the web app by person id."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.core.clock import Clock
from dispo_assistent.persons.models import Permission, Person
from dispo_assistent.persons.schemas import AdminAction, Role


class DenialReason(StrEnum):
    UNKNOWN_USER = "UNKNOWN_USER"
    INACTIVE = "INACTIVE"
    NOT_ALLOWED = "NOT_ALLOWED"


@dataclass(frozen=True)
class PermissionCheck:
    allowed: bool
    person: Person | None
    reason: DenialReason | None


async def check_permission(
    session: AsyncSession, telegram_user_id: int, action: AdminAction
) -> PermissionCheck:
    """Whether the person with this Telegram user id may perform `action`."""
    person = await session.scalar(select(Person).where(Person.telegram_user_id == telegram_user_id))
    return await _decide(session, person, action)


async def check_person_permission(
    session: AsyncSession, person_id: uuid.UUID, action: AdminAction
) -> PermissionCheck:
    """Whether this person (e.g. behind a web account) may perform `action`."""
    return await _decide(session, await session.get(Person, person_id), action)


async def _decide(
    session: AsyncSession, person: Person | None, action: AdminAction
) -> PermissionCheck:
    if person is None:
        return PermissionCheck(allowed=False, person=None, reason=DenialReason.UNKNOWN_USER)
    if not person.is_active:
        return PermissionCheck(allowed=False, person=person, reason=DenialReason.INACTIVE)
    allowed = await session.scalar(
        select(Permission.allowed).where(
            Permission.role == person.role, Permission.action == action.value
        )
    )
    if allowed is not True:
        return PermissionCheck(allowed=False, person=person, reason=DenialReason.NOT_ALLOWED)
    return PermissionCheck(allowed=True, person=person, reason=None)


@dataclass(frozen=True)
class PermissionDefault:
    role: Role
    action: AdminAction
    allowed: bool


def default_permissions() -> list[PermissionDefault]:
    """Every role x action pair exactly once; only ADMIN is allowed."""
    return [
        PermissionDefault(role=role, action=action, allowed=role is Role.ADMIN)
        for role in Role
        for action in AdminAction
    ]


async def seed_permissions(session: AsyncSession, clock: Clock) -> int:
    """Insert missing role x action rows; existing rows are left untouched. Returns the count."""
    existing = {
        (row.role, row.action)
        for row in (await session.execute(select(Permission.role, Permission.action))).all()
    }
    now = clock.now()
    inserted = 0
    for default in default_permissions():
        if (default.role.value, default.action.value) in existing:
            continue
        session.add(
            Permission(
                role=default.role.value,
                action=default.action.value,
                allowed=default.allowed,
                changed_by=None,
                changed_at=now,
            )
        )
        inserted += 1
    await session.flush()
    return inserted
