"""Server-side permission check per action (ARCHITECTURE 11.3, SECURITY T3)."""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.core.clock import FixedClock
from dispo_assistent.core.ids import new_id
from dispo_assistent.persons.models import Permission, Person
from dispo_assistent.persons.permissions import (
    DenialReason,
    check_permission,
    check_person_permission,
    seed_permissions,
)
from dispo_assistent.persons.schemas import AdminAction, Role

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 7, 9, tzinfo=UTC)


async def user(
    session: AsyncSession, telegram_user_id: int, role: Role, *, active: bool = True
) -> Person:
    row = Person(
        id=new_id(),
        telegram_user_id=telegram_user_id,
        display_name=f"TEST-Nutzer {telegram_user_id}",
        role=role.value,
        is_active=active,
        created_at=NOW,
        deactivated_at=None if active else NOW,
    )
    session.add(row)
    await session.flush()
    return row


async def test_the_admin_may_and_a_member_may_not(session: AsyncSession) -> None:
    await seed_permissions(session, FixedClock(NOW))
    admin = await user(session, 1001, Role.ADMIN)
    await user(session, 1002, Role.MITGLIED)
    for action in AdminAction:
        allowed = await check_permission(session, 1001, action)
        assert allowed.allowed and allowed.person is not None and allowed.person.id == admin.id
        assert allowed.reason is None
        denied = await check_permission(session, 1002, action)
        assert (denied.allowed, denied.reason) == (False, DenialReason.NOT_ALLOWED)


async def test_unknown_and_inactive_users_are_denied(session: AsyncSession) -> None:
    await seed_permissions(session, FixedClock(NOW))
    await user(session, 1003, Role.ADMIN, active=False)
    unknown = await check_permission(session, 999, AdminAction.UEBERNEHMEN)
    assert (unknown.allowed, unknown.person, unknown.reason) == (
        False,
        None,
        DenialReason.UNKNOWN_USER,
    )
    inactive = await check_permission(session, 1003, AdminAction.UEBERNEHMEN)
    assert (inactive.allowed, inactive.reason) == (False, DenialReason.INACTIVE)


async def test_the_web_app_checks_by_person(session: AsyncSession) -> None:
    """A person with or without Telegram is checked by id (J61), with the same rules."""
    await seed_permissions(session, FixedClock(NOW))
    admin = await user(session, 1005, Role.ADMIN)
    driver = await user(session, 1006, Role.FAHRER)
    allowed = await check_person_permission(session, admin.id, AdminAction.UEBERNEHMEN)
    assert (allowed.allowed, allowed.person) == (True, admin)
    denied = await check_person_permission(session, driver.id, AdminAction.STATUS_ABRUFEN)
    assert (denied.allowed, denied.reason) == (False, DenialReason.NOT_ALLOWED)  # J66: no rights
    unknown = await check_person_permission(session, uuid.uuid4(), AdminAction.UEBERNEHMEN)
    assert (unknown.allowed, unknown.reason) == (False, DenialReason.UNKNOWN_USER)


async def test_the_table_decides_not_the_code(session: AsyncSession) -> None:
    await seed_permissions(session, FixedClock(NOW))
    await user(session, 1004, Role.MITGLIED)
    await session.execute(
        update(Permission)
        .where(Permission.role == "MITGLIED", Permission.action == "STATUS_ABRUFEN")
        .values(allowed=True)
    )
    assert (await check_permission(session, 1004, AdminAction.STATUS_ABRUFEN)).allowed
    assert not (await check_permission(session, 1004, AdminAction.UEBERNEHMEN)).allowed


async def test_a_missing_row_means_no(session: AsyncSession) -> None:
    await user(session, 1005, Role.ADMIN)  # no permission rows seeded
    missing = await check_permission(session, 1005, AdminAction.UEBERNEHMEN)
    assert (missing.allowed, missing.reason) == (False, DenialReason.NOT_ALLOWED)
