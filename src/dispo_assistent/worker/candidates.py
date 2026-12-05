"""Candidate service: every status change is checked against the status machine and writes its
audit event in the same transaction (DATA_MODEL 5, RULES.md rule 8). An offer taken over at one
vehicle is given away at the others (`give_away`, WP 2.7)."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.audit import service as audit
from dispo_assistent.audit.schemas import ActorType, AuditEventType
from dispo_assistent.core.clock import Clock
from dispo_assistent.matching.models import Candidate
from dispo_assistent.matching.reasons import ReasonCode
from dispo_assistent.matching.schemas import CandidateStatus
from dispo_assistent.matching.status import check_transition
from dispo_assistent.matching.taken import GIVEN_AWAY, mark_taken
from dispo_assistent.tours.models import Gap


async def lock_candidate(session: AsyncSession, candidate_id: uuid.UUID) -> Candidate | None:
    """The candidate with a row lock (SELECT ... FOR UPDATE), or None."""
    return await session.scalar(
        select(Candidate)
        .where(Candidate.id == candidate_id)
        .with_for_update()
        .execution_options(populate_existing=True)  # the locked row, not an older read
    )


async def change_status(
    session: AsyncSession,
    clock: Clock,
    candidate: Candidate,
    after: CandidateStatus,
    *,
    actor_type: ActorType,
    actor_id: uuid.UUID | None = None,
    tour_id: uuid.UUID | None = None,
    details: dict[str, Any] | None = None,
    reason_codes: list[str] | None = None,
) -> None:
    """Move `candidate` to `after`; raises InvalidTransition if the status machine forbids it."""
    before = CandidateStatus(candidate.status)
    check_transition(before, after, actor_type)
    candidate.status = after.value
    await session.flush()
    await audit.record(
        session,
        clock,
        event_type=AuditEventType.CANDIDATE_STATUS_CHANGED,
        actor_type=actor_type,
        actor_id=actor_id,
        vehicle_id=candidate.vehicle_id,
        tour_id=tour_id,
        gap_id=candidate.gap_id,
        candidate_id=candidate.id,
        offer_id=candidate.offer_id,
        status_before=before.value,
        status_after=after.value,
        reason_codes=reason_codes,
        details=details or {},
    )


async def give_away(
    session: AsyncSession,
    clock: Clock,
    taken: Candidate,
    *,
    plate: str,
) -> int:
    """Mehrfachtreffer (ARCHITECTURE 9, WP 2.7): "Übernehme ich" on `taken` locks its offer
    everywhere. The offer's other open candidates, at any vehicle, become VERGEBEN and keep the
    plate they were given to ("vergeben an <Kennzeichen>"); decisions stay as they are. Returns
    how many; the caller holds the locks of their tours (`worker.decisions`)."""
    rows = await session.execute(
        select(Candidate, Gap.tour_id)
        .join(Gap, Gap.id == Candidate.gap_id)
        .where(
            Candidate.offer_id == taken.offer_id,
            Candidate.id != taken.id,
            Candidate.status.in_(sorted(status.value for status in GIVEN_AWAY)),
        )
        .order_by(Candidate.id)
        .with_for_update(of=Candidate)
        .execution_options(populate_existing=True)
    )
    others = rows.all()
    for other, tour_id in others:
        other.reason_codes = mark_taken(other.reason_codes, plate)
        await change_status(
            session,
            clock,
            other,
            CandidateStatus.VERGEBEN,
            actor_type=ActorType.SYSTEM,
            tour_id=tour_id,
            reason_codes=[ReasonCode.ALREADY_TAKEN.value],
            details={"taken_candidate_id": str(taken.id)},
        )
    return len(others)
