"""„Übernehme ich“, „Ablehnen“ with its questions „Ausschließen?“ and „Grund“, „In Tour
übernehmen“ and „Zurückziehen“: one use case for Telegram and the web app (J29, J30, J44, J65,
J75 to J78; ARCHITECTURE 9, 11.2 to 11.4; DATA_MODEL 3.9, 3.12, 3.17, 5.2; SECURITY T3 to T5;
WP 2.4 to WP 2.7).

The order of checks is the same for both sources:

1. The one-time key was used before (Telegram: `callback_query.id`; web: the key of the action
   token): duplicate, nothing changes, only ACTION_DUPLICATE (T4).
2. The right of the person from the permission table (T3). Without it: `admin_actions` DENIED
   and ACTION_DENIED.
3. The candidate under a row lock (T4), after its tour (the planning changes the tour, and a
   search run locks the tour before the candidates: the same order, no deadlock) and with its
   gap. It must exist and pass the caller's own check of the target (Telegram: the pressed
   message belongs to it, T5); otherwise DENIED with reason TARGET. „Alle Fahrzeuge“ also
   discards the offer's open candidates at other tours (J77), and „Übernehme ich“ gives them
   away (VERGEBEN, Mehrfachtreffer, WP 2.7): both lock all their tours first, in the order of
   their ids, so two such clicks on the same offer, even at two vehicles at the same time, wait
   for each other and the second finds its candidate VERGEBEN ("vergeben an <Kennzeichen>").
4. The state the decision needs, otherwise INVALID_STATE and ACTION_INVALID_STATE: "nicht mehr
   möglich". „Übernehme ich“ and „Ablehnen“: the gap is still open (a changed tour replaces its
   gaps, I80) and the candidate is shown (GEMELDET). „In Tour übernehmen“: the candidate is
   UEBERNOMMEN, its tour is planned and it is the first provisional order of the tour's chain,
   with both places known. „Zurückziehen“: the candidate is UEBERNOMMEN and the last order of
   the chain (J44: "die jeweils letzte Annahme"). The questions after „Ablehnen“: the candidate
   is ABGELEHNT and exactly this question waits (first „Ausschließen?“, then „Grund“, each
   once); „Nur diese Tour“ needs a gap of a main tour.
5. The status change through the candidate service, „Übernehme ich“ with the offer's other open
   candidates VERGEBEN (ARCHITECTURE 9), the planning through the tour service (J44:
   gap BELEGT and the gaps from the order on; withdrawn: the gaps from the point before; in the
   tour: stops added, gaps derived again), the exclusion and the statistics through the rejection
   service (`worker.rejections`), `admin_actions` APPLIED and ACTION_APPLIED, all in the same
   transaction (RULES.md rule 8).

Every `admin_actions` row carries the key, so a key is used up by its first answer. Two requests
with the same key at the same time meet at the unique column: the caller catches the
IntegrityError of the second and records it as a duplicate (`record_duplicate`).
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from dispo_assistent.audit import service as audit
from dispo_assistent.audit.schemas import ActorType, AuditEventType
from dispo_assistent.core.clock import Clock
from dispo_assistent.core.ids import new_id
from dispo_assistent.matching.models import Candidate
from dispo_assistent.matching.rejection import (
    CLOSED_BY_EXCLUSION,
    EXCLUSION_ANSWERS,
    RejectionDialog,
    exclusion_scope,
)
from dispo_assistent.matching.schemas import CandidateStatus, RejectionReason
from dispo_assistent.matching.taken import GIVEN_AWAY, taken_by
from dispo_assistent.persons.models import Person
from dispo_assistent.persons.permissions import PermissionCheck
from dispo_assistent.persons.schemas import AdminAction, Role
from dispo_assistent.telegram.models import AdminActionRecord
from dispo_assistent.telegram.schemas import ActionResult, ActionSource
from dispo_assistent.tours.models import Gap, Tour
from dispo_assistent.tours.planning import last_to_withdraw, next_to_confirm
from dispo_assistent.tours.schemas import GapStatus, GapType, OrderPlan, TourStatus
from dispo_assistent.tours.status import is_planned
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.worker import rejections, repository, tours
from dispo_assistent.worker.candidates import change_status, give_away, lock_candidate

TARGET = "TARGET"
_EVENTS = {
    ActionResult.APPLIED: AuditEventType.ACTION_APPLIED,
    ActionResult.DENIED: AuditEventType.ACTION_DENIED,
    ActionResult.INVALID_STATE: AuditEventType.ACTION_INVALID_STATE,
    ActionResult.DUPLICATE: AuditEventType.ACTION_DUPLICATE,
}


# Why an order cannot be confirmed or withdrawn now (payload `reason` of INVALID_STATE).
NOT_FIRST = "NOT_FIRST"  # an earlier order of the tour is still provisional
NOT_LAST = "NOT_LAST"  # a later order follows; it has to be withdrawn first
TOUR_NOT_PLANNED = "TOUR_NOT_PLANNED"  # the tour is finished or cancelled
PLACE_UNKNOWN = "PLACE_UNKNOWN"  # loading or unloading place of the order unknown
ANSWERED = "ANSWERED"  # this question after „Ablehnen“ does not wait (answered, or not yet)
NO_TOUR = "NO_TOUR"  # „Nur diese Tour“ for a gap without a main tour


class Decision(StrEnum):
    UEBERNEHMEN = "UEBERNEHMEN"
    ABLEHNEN = "ABLEHNEN"
    IN_TOUR_UEBERNEHMEN = "IN_TOUR_UEBERNEHMEN"
    ZURUECKZIEHEN = "ZURUECKZIEHEN"
    # The questions after „Ablehnen“ (J30): „Ausschließen?“ and the optional reason.
    AUSSCHLIESSEN_TOUR = "AUSSCHLIESSEN_TOUR"
    AUSSCHLIESSEN_ALLE = "AUSSCHLIESSEN_ALLE"
    NICHT_AUSSCHLIESSEN = "NICHT_AUSSCHLIESSEN"
    GRUND = "GRUND"

    @property
    def action(self) -> AdminAction:
        return AdminAction(self.value)

    @property
    def after(self) -> CandidateStatus | None:
        """The new status; None for a question after „Ablehnen“, which keeps ABGELEHNT."""
        return _AFTER.get(self)

    @property
    def is_question(self) -> bool:
        return self.action in EXCLUSION_ANSWERS or self is Decision.GRUND

    @property
    def before(self) -> CandidateStatus:
        """The status the candidate must have: shown, rejected, or taken over (an order)."""
        if self in (Decision.UEBERNEHMEN, Decision.ABLEHNEN):
            return CandidateStatus.GEMELDET
        if self.is_question:
            return CandidateStatus.ABGELEHNT
        return CandidateStatus.UEBERNOMMEN


_AFTER = {
    Decision.UEBERNEHMEN: CandidateStatus.UEBERNOMMEN,
    Decision.ABLEHNEN: CandidateStatus.ABGELEHNT,
    Decision.IN_TOUR_UEBERNEHMEN: CandidateStatus.IN_TOUR,
    Decision.ZURUECKZIEHEN: CandidateStatus.ZURUECKGEZOGEN,
}


@dataclass(frozen=True)
class Origin:
    """Who acts, from where, with which one-time key (None: no key, e.g. /status). Plain values
    only, so it outlives the session it was read in."""

    source: ActionSource
    key: str | None
    person_id: uuid.UUID | None
    is_admin: bool = False
    telegram_user_id: int | None = None

    @classmethod
    def of(
        cls,
        source: ActionSource,
        key: str | None,
        person: Person | None,
        telegram_user_id: int | None = None,
    ) -> Origin:
        return cls(
            source=source,
            key=key,
            person_id=person.id if person is not None else None,
            is_admin=person is not None and person.role == Role.ADMIN.value,
            telegram_user_id=telegram_user_id,
        )

    @property
    def actor_type(self) -> ActorType:
        """The actor of the ACTION_* audit events."""
        if self.source is ActionSource.WEB:
            return ActorType.WEB
        return ActorType.ADMIN if self.is_admin else ActorType.MITGLIED

    @property
    def deciding_as(self) -> ActorType:
        """The actor of the status change: a person with the right decides as the admin."""
        return ActorType.WEB if self.source is ActionSource.WEB else ActorType.ADMIN


@dataclass(frozen=True)
class DecisionResult:
    result: ActionResult
    candidate: Candidate | None = None
    tour_id: uuid.UUID | None = None
    status: CandidateStatus | None = None  # the candidate's status when it came too late
    gap_replaced: bool = False  # the tour was changed: the gap of the candidate is replaced
    gap_taken: bool = False  # an order is taken in the candidate's gap already (J44)
    reason: str | None = None  # why it was denied, or why the order cannot be changed now
    taken_by: str | None = None  # VERGEBEN: the plate the offer was given to (WP 2.7)


async def is_used(session: AsyncSession, key: str | None) -> bool:
    if key is None:
        return False
    found = await session.scalar(
        select(func.count())
        .select_from(AdminActionRecord)
        .where(AdminActionRecord.callback_id == key)
    )
    return bool(found)


async def record(
    session: AsyncSession,
    clock: Clock,
    origin: Origin,
    action: AdminAction,
    result: ActionResult,
    *,
    candidate_id: uuid.UUID | None = None,
    tour_id: uuid.UUID | None = None,
    vehicle_id: uuid.UUID | None = None,
    gap_id: uuid.UUID | None = None,
    payload: dict[str, Any] | None = None,
) -> None:
    """One `admin_actions` row with the key and its ACTION_* audit event, in this transaction."""
    session.add(
        AdminActionRecord(
            id=new_id(),
            callback_id=origin.key,
            source=origin.source.value,
            telegram_user_id=origin.telegram_user_id,
            person_id=origin.person_id,
            action=action.value,
            candidate_id=candidate_id,
            tour_id=tour_id,
            vehicle_id=vehicle_id,
            payload=payload or {},
            result=result.value,
            received_at=clock.now(),
        )
    )
    await session.flush()
    details: dict[str, Any] = {"action": action.value, "source": origin.source.value}
    if origin.telegram_user_id is not None:
        details["telegram_user_id"] = origin.telegram_user_id
    await audit.record(
        session,
        clock,
        event_type=_EVENTS[result],
        actor_type=origin.actor_type,
        actor_id=origin.person_id,
        vehicle_id=vehicle_id,
        tour_id=tour_id,
        gap_id=gap_id,
        candidate_id=candidate_id,
        details={**details, **(payload or {})},
    )


async def record_duplicate(
    session: AsyncSession, clock: Clock, origin: Origin, action: AdminAction
) -> None:
    """A key that was used before: only the audit event, the key's row exists already (T4)."""
    await audit.record(
        session,
        clock,
        event_type=AuditEventType.ACTION_DUPLICATE,
        actor_type=ActorType.SYSTEM,
        actor_id=origin.person_id,
        details={"action": action.value, "source": origin.source.value},
    )


async def decide(
    session: AsyncSession,
    clock: Clock,
    origin: Origin,
    decision: Decision,
    candidate_id: uuid.UUID,
    permission: PermissionCheck,
    *,
    target: Callable[[Candidate], Awaitable[bool]] | None = None,
    reason: RejectionReason | None = None,
) -> DecisionResult:
    """Decide on a candidate (take over, reject and answer the questions after it, take into the
    tour, withdraw); `reason` is the answer of „Grund“ (None: skipped). See the module docstring
    for the order of the checks."""
    action = decision.action
    if await is_used(session, origin.key):
        await record_duplicate(session, clock, origin, action)
        return DecisionResult(ActionResult.DUPLICATE)
    if not permission.allowed:
        refused = permission.reason.value if permission.reason is not None else None
        await record(
            session, clock, origin, action, ActionResult.DENIED, payload={"reason": refused}
        )
        return DecisionResult(ActionResult.DENIED, reason=refused)
    await _lock_tours(session, decision, candidate_id)
    candidate = await lock_candidate(session, candidate_id)
    if candidate is None or (target is not None and not await target(candidate)):
        await record(
            session, clock, origin, action, ActionResult.DENIED, payload={"reason": TARGET}
        )
        return DecisionResult(ActionResult.DENIED, reason=TARGET)
    gap = await session.scalar(
        select(Gap)
        .where(Gap.id == candidate.gap_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    tour_id = gap.tour_id if gap is not None else None
    ids: dict[str, Any] = {
        "candidate_id": candidate.id,
        "vehicle_id": candidate.vehicle_id,
        "tour_id": tour_id,
        "gap_id": candidate.gap_id,
    }
    status = CandidateStatus(candidate.status)
    gap_status = gap.status if gap is not None else None
    problem, order, current = await _state_problem(
        session, decision, status, gap_status, tour_id, candidate
    )
    if problem is not None:
        payload: dict[str, Any] = {"status": status.value}
        if problem != STATUS:
            payload["reason"] = problem
        if gap_status != GapStatus.OFFEN.value and decision.before is CandidateStatus.GEMELDET:
            payload["gap_status"] = gap_status
        await record(
            session, clock, origin, action, ActionResult.INVALID_STATE, payload=payload, **ids
        )
        return DecisionResult(
            ActionResult.INVALID_STATE,
            candidate=candidate,
            tour_id=tour_id,
            status=status,
            gap_replaced=gap_status == GapStatus.ERSETZT.value
            and decision.before is CandidateStatus.GEMELDET,
            gap_taken=gap_status == GapStatus.BELEGT.value
            and decision.before is CandidateStatus.GEMELDET
            and status is CandidateStatus.GEMELDET,
            reason=problem if problem != STATUS else None,
            taken_by=taken_by(candidate.reason_codes)
            if status is CandidateStatus.VERGEBEN
            else None,
        )
    if decision.after is not None:
        await change_status(
            session,
            clock,
            candidate,
            decision.after,
            actor_type=origin.deciding_as,
            actor_id=origin.person_id,
            tour_id=tour_id,
            details={"callback_id": origin.key, "source": origin.source.value},
        )
    if decision is Decision.UEBERNEHMEN:
        plate = await session.scalar(
            select(Vehicle.plate).where(Vehicle.id == candidate.vehicle_id)
        )
        await give_away(session, clock, candidate, plate=plate or "")
    await _plan(session, clock, origin, decision, candidate, gap, order)
    answer = await _rejection(
        session, clock, origin, decision, candidate, gap, current, reason=reason
    )
    await record(session, clock, origin, action, ActionResult.APPLIED, payload=answer, **ids)
    return DecisionResult(ActionResult.APPLIED, candidate=candidate, tour_id=tour_id)


STATUS = "STATUS"  # the candidate's or the gap's status forbids the decision


async def _lock_tours(session: AsyncSession, decision: Decision, candidate_id: uuid.UUID) -> None:
    """Lock the tour of the candidate's gap before the candidate itself; for „Alle Fahrzeuge"
    and „Übernehme ich" also the tours of the offer's other open candidates, all in the order of
    their ids."""
    wanted: ColumnElement[bool] = Candidate.id == candidate_id
    closing = {
        Decision.AUSSCHLIESSEN_ALLE: CLOSED_BY_EXCLUSION,
        Decision.UEBERNEHMEN: GIVEN_AWAY,
    }.get(decision)
    if closing is not None:
        offer_id = select(Candidate.offer_id).where(Candidate.id == candidate_id).scalar_subquery()
        wanted = or_(
            wanted,
            and_(
                Candidate.offer_id == offer_id,
                Candidate.status.in_(sorted(status.value for status in closing)),
            ),
        )
    statement = (
        select(Gap.tour_id).join(Candidate, Candidate.gap_id == Gap.id).where(wanted).distinct()
    )
    found = (await session.scalars(statement)).all()
    for tour_id in sorted(tour_id for tour_id in found if tour_id is not None):
        await session.execute(select(Tour.id).where(Tour.id == tour_id).with_for_update())


async def _state_problem(
    session: AsyncSession,
    decision: Decision,
    status: CandidateStatus,
    gap_status: str | None,
    tour_id: uuid.UUID | None,
    candidate: Candidate,
) -> tuple[str | None, OrderPlan | None, RejectionDialog | None]:
    """What stands against the decision in the current state, or None (step 4 above); for
    „In Tour übernehmen“ also the order that becomes the stops, for a question after „Ablehnen“
    the questions as they stand."""
    if status is not decision.before:
        return STATUS, None, None
    if decision.before is CandidateStatus.GEMELDET:
        return (None if gap_status == GapStatus.OFFEN.value else STATUS), None, None
    if decision.is_question:
        if decision is Decision.AUSSCHLIESSEN_TOUR and tour_id is None:
            return NO_TOUR, None, None
        current = await rejections.dialog(session, candidate.id)
        if current is None or not current.allows(decision.action):
            return ANSWERED, None, None
        return None, None, current
    chain = await repository.order_chain(session, tour_id) if tour_id is not None else []
    if decision is Decision.ZURUECKZIEHEN:
        return (None if last_to_withdraw(chain) == candidate.id else NOT_LAST), None, None
    tour = await session.get(Tour, tour_id) if tour_id is not None else None
    if tour is None or not is_planned(TourStatus(tour.status)):
        return TOUR_NOT_PLANNED, None, None
    if next_to_confirm(chain) != candidate.id:
        return NOT_FIRST, None, None
    orders = (await repository.provisional_orders(session, [tour.id]))[tour.id]
    order = next(order for order in orders if order.candidate_id == candidate.id)
    if order.pickup.location is None or order.delivery.location is None:
        return PLACE_UNKNOWN, None, None
    return None, order, None


async def _plan(
    session: AsyncSession,
    clock: Clock,
    origin: Origin,
    decision: Decision,
    candidate: Candidate,
    gap: Gap | None,
    order: OrderPlan | None,
) -> None:
    """The planning after the status change, through the tour service (J29, J44)."""
    if gap is None or gap.tour_id is None:  # pragma: no cover - stage 2 gaps belong to a tour
        return
    if decision is Decision.UEBERNEHMEN:
        await tours.order_taken(session, clock, gap, candidate_id=candidate.id)
    elif decision is Decision.ZURUECKZIEHEN:
        await tours.order_withdrawn(session, clock, gap, candidate_id=candidate.id)
    elif decision is Decision.IN_TOUR_UEBERNEHMEN:
        tour = await session.get(Tour, gap.tour_id)
        if tour is None or order is None:  # pragma: no cover - checked in _state_problem
            raise RuntimeError("order vanished within the transaction")
        await tours.add_order_stops(
            session,
            clock,
            tour,
            order,
            actor_type=origin.deciding_as,
            actor_id=origin.person_id,
        )


async def _rejection(
    session: AsyncSession,
    clock: Clock,
    origin: Origin,
    decision: Decision,
    candidate: Candidate,
    gap: Gap | None,
    current: RejectionDialog | None,
    *,
    reason: RejectionReason | None,
) -> dict[str, Any]:
    """„Ablehnen“ and its questions through the rejection service; returns the payload of the
    `admin_actions` row (J30, J75 to J78)."""
    if decision is not Decision.ABLEHNEN and not decision.is_question:
        return {}
    if gap is None:  # pragma: no cover - a foreign key holds the gap
        raise RuntimeError("candidate without gap")
    gap_type = GapType(gap.gap_type)
    if decision is Decision.ABLEHNEN:
        await rejections.count_rejection(session, clock, candidate, gap_type)
        return {}
    if current is None:  # pragma: no cover - checked in _state_problem
        raise RuntimeError("question without rejection")
    if decision is Decision.GRUND:
        chosen = reason or RejectionReason.OHNE
        if chosen is not RejectionReason.OHNE:
            await rejections.complete_rejection(
                session,
                current=current,
                vehicle_id=candidate.vehicle_id,
                gap_type=gap_type,
                reason=chosen,
            )
        return {rejections.REASON_KEY: chosen.value}
    scope = EXCLUSION_ANSWERS[decision.action]
    excluded = exclusion_scope(scope)
    if excluded is not None:
        if origin.person_id is None:  # pragma: no cover - the right needs a known person
            raise RuntimeError("exclusion without a person")
        await rejections.exclude(
            session,
            clock,
            candidate,
            excluded,
            tour_id=gap.tour_id,
            person_id=origin.person_id,
        )
        await rejections.complete_rejection(
            session,
            current=current,
            vehicle_id=candidate.vehicle_id,
            gap_type=gap_type,
            scope=scope,
        )
    return {"scope": scope.value}
