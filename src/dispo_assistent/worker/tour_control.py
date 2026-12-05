"""Control of a main tour: „Weiter suchen“, „Voll“, „Wieder im Takt suchen“, „Mehr anzeigen“ and
stopping or resuming the search of a gap (WP 2.7; J22, J32, J43, J45, J79, J81; ARCHITECTURE 9,
10, 11.2; DATA_MODEL 3.12, 5.1, 5.2). One use case for Telegram (the head message's buttons of
stage 1, J45) and the web app.

The order of checks is the one of the decisions (`worker.decisions`):

1. The one-time key was used before: duplicate, nothing changes, only ACTION_DUPLICATE (T4).
2. The right of the person from the permission table (T3); without it `admin_actions` DENIED and
   ACTION_DENIED, the target is not even looked at.
3. The tour under a row lock, for a gap control then the gap (the same order as a search run).
   It must exist and pass the caller's own check of the target (Telegram: the pressed message is
   the tour's head message, T5); otherwise DENIED with reason TARGET.
4. The state (`tours.control`), otherwise INVALID_STATE and ACTION_INVALID_STATE with the reason.
5. The effect, `admin_actions` APPLIED and ACTION_APPLIED in the same transaction (rule 8):
   - „Weiter suchen“: a search request for the worker (`worker.search_requests`), also at VOLL;
   - „Voll“ / „Wieder im Takt suchen“: the status through the tour service, with its audit;
   - „Mehr anzeigen“: the next N held-back hits of the tour's open gaps (N =
     `notify.results_per_run`, J79), each ZURUECKGESTELLT -> GEMELDET through the candidate
     service, the person deciding (DATA_MODEL 5.2);
   - stop and resume: the gap's `search_stopped_at` through the tour service (J43, J45).
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dispo_assistent.core.clock import Clock
from dispo_assistent.matching.models import Candidate
from dispo_assistent.matching.schemas import CandidateOutcome, CandidateStatus
from dispo_assistent.matching.selection import ReadyCandidate, next_to_show
from dispo_assistent.persons.permissions import PermissionCheck, check_person_permission
from dispo_assistent.settings.service import SettingsService
from dispo_assistent.telegram.schemas import ActionResult, ActionSource
from dispo_assistent.tours.control import TourControl, gap_problem, tour_problem
from dispo_assistent.tours.models import Gap, Tour
from dispo_assistent.tours.schemas import GapStatus, TourStatus
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.worker import search_requests, tours
from dispo_assistent.worker.candidates import change_status
from dispo_assistent.worker.decisions import TARGET, Origin, is_used, record, record_duplicate

INVALID_TOKEN = "INVALID_TOKEN"  # noqa: S105 - a reason code, no secret
Target = Callable[[Tour, Gap | None], Awaitable[bool]]


@dataclass(frozen=True)
class ControlResult:
    result: ActionResult
    tour_id: uuid.UUID | None = None
    reason: str | None = None  # why it was denied or is not possible now
    shown: int = 0  # „Mehr anzeigen“: hits shown now
    held: int = 0  # „Mehr anzeigen“: hits still held back afterwards


async def _lock_tour(session: AsyncSession, tour_id: uuid.UUID | None) -> Tour | None:
    if tour_id is None:
        return None
    return await session.scalar(
        select(Tour)
        .where(Tour.id == tour_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def _held_back(session: AsyncSession, tour_id: uuid.UUID) -> list[Candidate]:
    """The tour's held-back hits in its open gaps, locked in the order of their ids."""
    rows = await session.scalars(
        select(Candidate)
        .join(Gap, Gap.id == Candidate.gap_id)
        .where(
            Gap.tour_id == tour_id,
            Gap.status == GapStatus.OFFEN.value,
            Candidate.status == CandidateStatus.ZURUECKGESTELLT.value,
            Candidate.outcome == CandidateOutcome.TREFFER.value,  # only hits are held back
        )
        .order_by(Candidate.id)
        .with_for_update(of=Candidate)
        .execution_options(populate_existing=True)
    )
    return list(rows.all())


async def control(
    session: AsyncSession,
    clock: Clock,
    origin: Origin,
    wanted: TourControl,
    target_id: uuid.UUID,
    permission: PermissionCheck,
    *,
    target: Target | None = None,
) -> ControlResult:
    """Control the tour `target_id`, or for a gap control the gap `target_id`; see the module
    docstring for the order of the checks."""
    action = wanted.action
    if await is_used(session, origin.key):
        await record_duplicate(session, clock, origin, action)
        return ControlResult(ActionResult.DUPLICATE)
    if not permission.allowed:
        refused = permission.reason.value if permission.reason is not None else None
        await record(
            session, clock, origin, action, ActionResult.DENIED, payload={"reason": refused}
        )
        return ControlResult(ActionResult.DENIED, reason=refused)
    tour_id = (
        await session.scalar(select(Gap.tour_id).where(Gap.id == target_id))
        if wanted.on_gap
        else target_id
    )
    tour = await _lock_tour(session, tour_id)
    gap = (
        await session.scalar(
            select(Gap)
            .where(Gap.id == target_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if wanted.on_gap and tour is not None
        else None
    )
    if (
        tour is None
        or (wanted.on_gap and gap is None)
        or (target is not None and not await target(tour, gap))
    ):
        await record(
            session, clock, origin, action, ActionResult.DENIED, payload={"reason": TARGET}
        )
        return ControlResult(ActionResult.DENIED, reason=TARGET)
    ids: dict[str, Any] = {
        "tour_id": tour.id,
        "vehicle_id": tour.vehicle_id,
        "gap_id": gap.id if gap is not None else None,
    }
    held = await _held_back(session, tour.id) if wanted is TourControl.MEHR_ANZEIGEN else []
    problem = await _problem(session, wanted, tour, gap, held)
    if problem is not None:
        payload: dict[str, Any] = {"status": tour.status, "reason": problem}
        if gap is not None:
            payload["gap_status"] = gap.status
        await record(
            session, clock, origin, action, ActionResult.INVALID_STATE, payload=payload, **ids
        )
        return ControlResult(ActionResult.INVALID_STATE, tour_id=tour.id, reason=problem)
    applied, shown = await _apply(session, clock, origin, wanted, tour, gap, held)
    await record(session, clock, origin, action, ActionResult.APPLIED, payload=applied, **ids)
    return ControlResult(ActionResult.APPLIED, tour_id=tour.id, shown=shown, held=len(held) - shown)


async def _problem(
    session: AsyncSession,
    wanted: TourControl,
    tour: Tour,
    gap: Gap | None,
    held: list[Candidate],
) -> str | None:
    if gap is not None:
        return gap_problem(wanted, GapStatus(gap.status), stopped=gap.search_stopped_at is not None)
    active = await session.scalar(select(Vehicle.is_active).where(Vehicle.id == tour.vehicle_id))
    return tour_problem(
        wanted,
        TourStatus(tour.status),
        vehicle_active=bool(active),
        search_pending=(
            wanted is TourControl.WEITER_SUCHEN
            and await search_requests.is_requested(session, tour.id)
        ),
        held=len(held),
    )


async def _apply(
    session: AsyncSession,
    clock: Clock,
    origin: Origin,
    wanted: TourControl,
    tour: Tour,
    gap: Gap | None,
    held: list[Candidate],
) -> tuple[dict[str, Any], int]:
    """The effect; returns the payload of `admin_actions` and how many hits were shown."""
    if gap is not None:
        stopping = wanted is TourControl.SUCHE_ABBRECHEN
        await tours.set_gap_search(
            session, clock, gap, stopped=stopping, person_id=origin.person_id
        )
        return {"search": "stopped" if stopping else "resumed"}, 0
    if wanted is TourControl.WEITER_SUCHEN:
        await search_requests.request_search(session, clock, tour.id)
        return {"search": "requested"}, 0
    after = wanted.after
    if after is not None:
        before = tour.status
        await tours.change_tour_status(
            session,
            clock,
            tour,
            after,
            actor_type=origin.deciding_as,
            actor_id=origin.person_id,
        )
        return {"status": [before, after.value]}, 0
    limit = (
        await SettingsService(session, clock).require(
            "notify.results_per_run", vehicle_id=tour.vehicle_id, tour_id=tour.id
        )
    ).value
    by_id = {candidate.id: candidate for candidate in held}
    chosen = next_to_show(
        [
            ReadyCandidate(
                candidate_id=candidate.id,
                outcome=CandidateOutcome(candidate.outcome),
                rank_score=candidate.rank_score,
                detour_m=candidate.detour_m,
            )
            for candidate in held
        ],
        limit=limit,
    )
    for picked in chosen:
        await change_status(
            session,
            clock,
            by_id[picked.candidate_id],
            CandidateStatus.GEMELDET,
            actor_type=origin.deciding_as,
            actor_id=origin.person_id,
            tour_id=tour.id,
            details={
                "shown": "MEHR_ANZEIGEN",
                "callback_id": origin.key,
                "source": origin.source.value,
            },
        )
    return {"shown": len(chosen), "held_back": len(held) - len(chosen)}, len(chosen)


async def from_web(
    sessions: async_sessionmaker[AsyncSession],
    clock: Clock,
    person_id: uuid.UUID,
    wanted: TourControl,
    target_id: uuid.UUID,
    key: str | None,
) -> ControlResult:
    """A control from the web app in its own transaction. `key` is the one-time key of the form's
    action token; None (a token this session did not make for this target) is refused with
    `admin_actions` (WEB, DENIED, INVALID_TOKEN) and ACTION_DENIED (SECURITY T5)."""
    origin = Origin(ActionSource.WEB, key, person_id)
    try:
        async with sessions() as session, session.begin():
            if key is None:
                await record(
                    session,
                    clock,
                    origin,
                    wanted.action,
                    ActionResult.DENIED,
                    payload={"reason": INVALID_TOKEN},
                )
                return ControlResult(ActionResult.DENIED, reason=INVALID_TOKEN)
            permission = await check_person_permission(session, person_id, wanted.action)
            return await control(session, clock, origin, wanted, target_id, permission)
    except IntegrityError:  # the same token arrived twice at the same time (T4)
        async with sessions() as session, session.begin():
            await record_duplicate(session, clock, origin, wanted.action)
        return ControlResult(ActionResult.DUPLICATE)
