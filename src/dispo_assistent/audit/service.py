"""Writes audit events inside the caller's transaction (RULES.md rule 8)."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.audit.models import AuditEvent
from dispo_assistent.audit.schemas import ActorType, AuditEventType
from dispo_assistent.core.clock import Clock
from dispo_assistent.core.ids import new_id


async def record(
    session: AsyncSession,
    clock: Clock,
    *,
    event_type: AuditEventType,
    actor_type: ActorType,
    actor_id: uuid.UUID | None = None,
    vehicle_id: uuid.UUID | None = None,
    tour_id: uuid.UUID | None = None,
    gap_id: uuid.UUID | None = None,
    candidate_id: uuid.UUID | None = None,
    offer_id: uuid.UUID | None = None,
    status_before: str | None = None,
    status_after: str | None = None,
    reason_codes: list[Any] | None = None,
    details: dict[str, Any] | None = None,
) -> AuditEvent:
    """Add one event to the session. Details must not contain offer free text or secrets."""
    event = AuditEvent(
        id=new_id(),
        occurred_at=clock.now(),
        event_type=event_type.value,
        actor_type=actor_type.value,
        actor_id=actor_id,
        vehicle_id=vehicle_id,
        tour_id=tour_id,
        gap_id=gap_id,
        candidate_id=candidate_id,
        offer_id=offer_id,
        status_before=status_before,
        status_after=status_after,
        reason_codes=reason_codes,
        details=details if details is not None else {},
    )
    session.add(event)
    await session.flush()
    return event
