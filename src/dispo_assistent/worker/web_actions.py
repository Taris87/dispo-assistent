"""What every action of the web app does around its change (ARCHITECTURE 24.3; SECURITY T3).

1. The right of the person, server side from `permissions`. Without it: an `admin_actions` row
   with source WEB and result DENIED and the audit event ACTION_DENIED; the input is not even
   looked at.
2. A target in a state that forbids the action: `admin_actions` with INVALID_STATE and the audit
   event ACTION_INVALID_STATE (DATA_MODEL 5).
3. An applied change: `admin_actions` with APPLIED next to the change's own audit event, in the
   same transaction (RULES.md rule 8).

Opening a page needs one of its rights; a refusal is audited, but opening a page is no action and
writes no `admin_actions` row. Used by the vehicle pages (WP 2.2) and the tour pages (WP 2.3).
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from enum import StrEnum
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.audit import service as audit
from dispo_assistent.audit.schemas import ActorType, AuditEventType
from dispo_assistent.core.clock import Clock
from dispo_assistent.core.ids import new_id
from dispo_assistent.persons.permissions import PermissionCheck, check_person_permission
from dispo_assistent.persons.schemas import AdminAction
from dispo_assistent.telegram.models import AdminActionRecord
from dispo_assistent.telegram.schemas import ActionResult, ActionSource


class Outcome(StrEnum):
    SAVED = "SAVED"
    UNCHANGED = "UNCHANGED"
    DENIED = "DENIED"
    INVALID = "INVALID"
    NOT_FOUND = "NOT_FOUND"
    INVALID_STATE = "INVALID_STATE"  # the target's status forbids the action
    UNAVAILABLE = "UNAVAILABLE"  # an external source did not answer


def _reason(check: PermissionCheck) -> str | None:
    return check.reason.value if check.reason is not None else None


async def record_action(
    session: AsyncSession,
    clock: Clock,
    person_id: uuid.UUID,
    action: AdminAction,
    result: ActionResult,
    *,
    vehicle_id: uuid.UUID | None = None,
    tour_id: uuid.UUID | None = None,
    payload: dict[str, Any],
) -> None:
    """One `admin_actions` row with source WEB (DATA_MODEL 3.12)."""
    session.add(
        AdminActionRecord(
            id=new_id(),
            callback_id=None,
            source=ActionSource.WEB.value,
            telegram_user_id=None,
            person_id=person_id,
            action=action.value,
            vehicle_id=vehicle_id,
            tour_id=tour_id,
            payload=payload,
            result=result.value,
            received_at=clock.now(),
        )
    )
    await session.flush()


async def allowed(
    session: AsyncSession,
    clock: Clock,
    person_id: uuid.UUID,
    action: AdminAction,
    *,
    vehicle_id: uuid.UUID | None = None,
    tour_id: uuid.UUID | None = None,
) -> bool:
    """Whether the person may perform `action`; a refusal is recorded and audited."""
    check = await check_person_permission(session, person_id, action)
    if check.allowed:
        return True
    reason = _reason(check)
    await record_action(
        session,
        clock,
        person_id,
        action,
        ActionResult.DENIED,
        vehicle_id=vehicle_id,
        tour_id=tour_id,
        payload={"reason": reason},
    )
    await audit.record(
        session,
        clock,
        event_type=AuditEventType.ACTION_DENIED,
        actor_type=ActorType.WEB,
        actor_id=person_id,
        vehicle_id=vehicle_id,
        tour_id=tour_id,
        details={"action": action.value, "source": ActionSource.WEB.value, "reason": reason},
    )
    return False


async def refuse_state(
    session: AsyncSession,
    clock: Clock,
    person_id: uuid.UUID,
    action: AdminAction,
    *,
    status: str,
    vehicle_id: uuid.UUID | None = None,
    tour_id: uuid.UUID | None = None,
) -> None:
    """The target's status forbids the action: recorded and audited, nothing changes."""
    await record_action(
        session,
        clock,
        person_id,
        action,
        ActionResult.INVALID_STATE,
        vehicle_id=vehicle_id,
        tour_id=tour_id,
        payload={"status": status},
    )
    await audit.record(
        session,
        clock,
        event_type=AuditEventType.ACTION_INVALID_STATE,
        actor_type=ActorType.WEB,
        actor_id=person_id,
        vehicle_id=vehicle_id,
        tour_id=tour_id,
        details={"action": action.value, "source": ActionSource.WEB.value, "status": status},
    )


async def may_open(
    session: AsyncSession,
    clock: Clock,
    person_id: uuid.UUID,
    actions: Sequence[AdminAction],
    *,
    page: str,
) -> bool:
    """Whether the person holds one of these rights; a refusal is audited (ACTION_DENIED)."""
    checks = [await check_person_permission(session, person_id, action) for action in actions]
    if any(check.allowed for check in checks):
        return True
    await audit.record(
        session,
        clock,
        event_type=AuditEventType.ACTION_DENIED,
        actor_type=ActorType.WEB,
        actor_id=person_id,
        details={
            "page": page,
            "actions": [action.value for action in actions],
            "source": ActionSource.WEB.value,
            "reason": _reason(checks[0]),
        },
    )
    return False
