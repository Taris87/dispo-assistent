"""Exclusions and rejection statistics: the service behind "Ablehnen" and its questions (WP 2.6;
J30, J75 to J78; DATA_MODEL 3.9, 3.17, 5.2; ARCHITECTURE 8 stage 0).

Called by the decision use case (`worker.decisions`) inside its transaction, after the right,
the row locks and the state are checked there:

- "Ablehnen" counts the rejection at once: one `rejection_stats` row with the Berlin day, the
  vehicle and the gap type, "kein Ausschluss" and "ohne Grund" (J78).
- "Nur diese Tour" and "Alle Fahrzeuge" store an exclusion of the offer number's hash; it ends
  with the offer (`expires_at` = the offer's deadline when it was made, the deletion job removes
  it with the offer, I100). The offer's other candidates that are still open in its scope are
  discarded at once with EXCLUDED_BY_ADMIN (J77).
- Each answer completes the row of its rejection. The rows have no candidate and no offer, so
  the answer changes any row with the same day, vehicle, gap type and values so far: the sums
  are right whichever row it is. A rejection from before WP 2.6 has no row; its answer adds one.

The state of the questions comes from the applied actions of the candidate (`dialog`).
"""

from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.audit.schemas import ActorType
from dispo_assistent.core.clock import Clock
from dispo_assistent.core.ids import new_id
from dispo_assistent.core.localtime import local_date
from dispo_assistent.matching.evaluate import excluded_by_admin
from dispo_assistent.matching.models import Candidate, Exclusion, RejectionStat
from dispo_assistent.matching.reasons import ReasonCode
from dispo_assistent.matching.rejection import (
    CLOSED_BY_EXCLUSION,
    DIALOG_ACTIONS,
    DialogAction,
    RejectionDialog,
    rejection_dialog,
)
from dispo_assistent.matching.schemas import (
    CandidateOutcome,
    CandidateStatus,
    ExclusionScope,
    RejectionReason,
    RejectionScope,
)
from dispo_assistent.offers.models import Offer
from dispo_assistent.persons.schemas import AdminAction
from dispo_assistent.telegram.models import AdminActionRecord
from dispo_assistent.telegram.schemas import ActionResult
from dispo_assistent.tours.models import Gap
from dispo_assistent.tours.schemas import GapType
from dispo_assistent.worker.candidates import change_status

REASON_KEY = "rejection_reason"  # `admin_actions.payload` of "Grund"


async def dialog(session: AsyncSession, candidate_id: uuid.UUID) -> RejectionDialog | None:
    """The questions after the candidate's last "Ablehnen", from its applied actions."""
    rows = await session.execute(
        select(AdminActionRecord.action, AdminActionRecord.received_at, AdminActionRecord.payload)
        .where(
            AdminActionRecord.candidate_id == candidate_id,
            AdminActionRecord.result == ActionResult.APPLIED.value,
            AdminActionRecord.action.in_(sorted(action.value for action in DIALOG_ACTIONS)),
        )
        .order_by(AdminActionRecord.received_at, AdminActionRecord.id)
    )
    return rejection_dialog(
        [
            DialogAction(
                AdminAction(action),
                received_at,
                RejectionReason(payload[REASON_KEY]) if REASON_KEY in payload else None,
            )
            for action, received_at, payload in rows.all()
        ]
    )


async def count_rejection(
    session: AsyncSession, clock: Clock, candidate: Candidate, gap_type: GapType
) -> None:
    """J78: every rejection counts at once, without exclusion and reason until they follow."""
    session.add(
        RejectionStat(
            id=new_id(),
            day=local_date(clock.now()),
            vehicle_id=candidate.vehicle_id,
            gap_type=gap_type.value,
            reason=RejectionReason.OHNE.value,
            scope=RejectionScope.KEIN_AUSSCHLUSS.value,
        )
    )
    await session.flush()


async def complete_rejection(
    session: AsyncSession,
    *,
    current: RejectionDialog,
    vehicle_id: uuid.UUID,
    gap_type: GapType,
    scope: RejectionScope | None = None,
    reason: RejectionReason | None = None,
) -> None:
    """Write an answer into one row of the rejection (module docstring)."""
    day: date = local_date(current.rejected_at)
    values = {
        "scope": (scope or current.scope).value,
        "reason": (reason or current.reason).value,
    }
    row_id = await session.scalar(
        select(RejectionStat.id)
        .where(
            RejectionStat.day == day,
            RejectionStat.vehicle_id == vehicle_id,
            RejectionStat.gap_type == gap_type.value,
            RejectionStat.scope == current.scope.value,
            RejectionStat.reason == current.reason.value,
        )
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if row_id is None:  # rejected before the statistics existed
        session.add(
            RejectionStat(
                id=new_id(), day=day, vehicle_id=vehicle_id, gap_type=gap_type.value, **values
            )
        )
    else:
        await session.execute(
            update(RejectionStat).where(RejectionStat.id == row_id).values(**values)
        )
    await session.flush()


async def exclude(
    session: AsyncSession,
    clock: Clock,
    candidate: Candidate,
    scope: ExclusionScope,
    *,
    tour_id: uuid.UUID | None,
    person_id: uuid.UUID,
) -> int:
    """Store the exclusion and discard the offer's other open candidates in its scope (J77);
    returns how many were discarded. The caller holds the locks of their tours."""
    offer = await session.get(Offer, candidate.offer_id)
    if offer is None:  # pragma: no cover - a foreign key holds the offer
        raise RuntimeError("candidate without offer")
    session.add(
        Exclusion(
            id=new_id(),
            offer_public_id_hash=offer.public_id_hash,
            scope=scope.value,
            tour_id=tour_id if scope is ExclusionScope.TOUR else None,
            created_by=person_id,
            created_at=clock.now(),
            expires_at=offer.retention_until,
        )
    )
    statement = (
        select(Candidate, Gap.tour_id)
        .join(Gap, Gap.id == Candidate.gap_id)
        .where(
            Candidate.offer_id == candidate.offer_id,
            Candidate.id != candidate.id,
            Candidate.status.in_(sorted(status.value for status in CLOSED_BY_EXCLUSION)),
        )
        .order_by(Candidate.id)
        .with_for_update(of=Candidate)
    )
    if scope is ExclusionScope.TOUR:
        statement = statement.where(Gap.tour_id == tour_id)
    evaluation = excluded_by_admin(scope)
    closed = (await session.execute(statement)).all()
    for other, other_tour in closed:
        other.outcome = CandidateOutcome.VERWORFEN.value
        other.reason_codes = [found.model_dump(mode="json") for found in evaluation.reasons]
        other.rank_score = None
        await change_status(
            session,
            clock,
            other,
            CandidateStatus.VERWORFEN,
            actor_type=ActorType.SYSTEM,
            tour_id=other_tour,
            reason_codes=[ReasonCode.EXCLUDED_BY_ADMIN.value],
            details={"exclusion": scope.value, "rejected_candidate_id": str(candidate.id)},
        )
    await session.flush()
    return len(closed)
