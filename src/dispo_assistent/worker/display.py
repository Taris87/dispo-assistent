"""The dashboard shows what Telegram reported in stage 1 (ARCHITECTURE 9, 11.4; J65; WP 2.4).

With the bot switched off (`BOT_ENABLED=false`) the worker sends nothing. Instead, after every
search pass it makes the same choice per vehicle as the Telegram notifier (`worker.notify`): the
best N hits (`notify.results_per_run`) and every review case become GEMELDET, which the web app
shows under "Warten auf Entscheidung" (DATA_MODEL 5.2: "im Dashboard angezeigt"); the other hits
are held back (ZURUECKGESTELLT, "Mehr anzeigen" follows with WP 2.7). It takes the same advisory
lock per vehicle as the notifier, so two workers never choose twice, and works in one transaction
per vehicle: there is nothing to send that could fail halfway.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dispo_assistent.audit.schemas import ActorType
from dispo_assistent.core.clock import Clock
from dispo_assistent.matching.schemas import CandidateStatus
from dispo_assistent.settings.service import SettingsService
from dispo_assistent.worker import repository
from dispo_assistent.worker.candidates import change_status, lock_candidate
from dispo_assistent.worker.notify import (
    choose,
    lock_key,
    ready_candidates,
    vehicles_with_planned_tours,
)

SHOWN = {"shown": "DASHBOARD"}


@dataclass
class DisplayReport:
    shown: int = 0
    held_back: int = 0


async def display_pending(
    sessions: async_sessionmaker[AsyncSession],
    clock: Clock,
    *,
    log: structlog.stdlib.BoundLogger,
) -> DisplayReport:
    """Show the choice of every vehicle that is not locked by another worker."""
    report = DisplayReport()
    async with sessions() as session:
        vehicle_ids = await vehicles_with_planned_tours(session)
    for vehicle_id in vehicle_ids:
        async with sessions() as session, session.begin():
            if not await session.scalar(
                select(func.pg_try_advisory_xact_lock(lock_key(vehicle_id)))
            ):
                continue
            await _display_vehicle(session, clock, vehicle_id, report)
    if report.shown or report.held_back:
        log.info("dashboard", shown=report.shown, held_back=report.held_back)
    return report


async def _display_vehicle(
    session: AsyncSession, clock: Clock, vehicle_id: uuid.UUID, report: DisplayReport
) -> None:
    tours = await repository.planned_tours_of(session, vehicle_id)
    ready = await ready_candidates(session, vehicle_id, [tour.id for tour in tours])
    if not ready:
        return
    limit = (
        await SettingsService(session, clock).require(
            "notify.results_per_run", vehicle_id=vehicle_id
        )
    ).value
    tour_of = {candidate.id: tour_id for candidate, tour_id in ready}
    selection = choose(ready, limit=limit)
    moves = [(held.candidate_id, CandidateStatus.ZURUECKGESTELLT) for held in selection.hold_back]
    moves += [(chosen.candidate_id, CandidateStatus.GEMELDET) for chosen in selection.report]
    for candidate_id, after in moves:
        candidate = await lock_candidate(session, candidate_id)
        if candidate is None or candidate.status != CandidateStatus.BEREIT.value:
            continue  # pragma: no cover - changed by a search between reading and locking
        await change_status(
            session,
            clock,
            candidate,
            after,
            actor_type=ActorType.SYSTEM,
            tour_id=tour_of[candidate_id],
            details=(
                dict(SHOWN)
                if after is CandidateStatus.GEMELDET
                else {"reason": "beyond notify.results_per_run"}
            ),
        )
        if after is CandidateStatus.GEMELDET:
            report.shown += 1
        else:
            report.held_back += 1
