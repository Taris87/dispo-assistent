""" "Weiter suchen": one search run of a main tour on request (WP 2.7; J22; DATA_MODEL 3.16, 5.1;
ARCHITECTURE 10).

The web app does not search itself: a search run asks the exchange and the routing provider and can
take long, and the worker owns them. The request is a `jobs` row of type SUCHLAUF with the tour
in its payload, due at once; the worker takes it at its next pass (`WORKER_TICK_SECONDS`), also
for a full tour (VOLL), and searches the tour with the trigger WEITER_SUCHEN. "Weiter suchen"
changes no status: an active tour then goes on in its Takt, a full one stays without Takt.

Per tour at most one request waits (`is_requested`). The worker takes the job and the tour with
FOR UPDATE SKIP LOCKED: a second worker, or a Takt search of the same tour, is not waited for;
the job stays due for the next pass. A done job is deleted, the search run is its record
(`search_runs.trigger`). A job whose run fails with an unexpected error is marked FEHLER with
the error's name and not tried again: the admin can ask once more. A tour no longer planned or
of an inactive vehicle is not searched (I73); its job is deleted.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection

import structlog
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.elements import ColumnElement

from dispo_assistent.core.clock import Clock
from dispo_assistent.core.ids import new_id
from dispo_assistent.exchange.protocols import FreightSearch
from dispo_assistent.routing.protocols import RoutingProvider
from dispo_assistent.search.schemas import SearchTrigger
from dispo_assistent.tours.models import Tour
from dispo_assistent.tours.schemas import TourStatus
from dispo_assistent.tours.status import is_planned
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.worker.models import Job
from dispo_assistent.worker.schemas import JobStatus, JobType
from dispo_assistent.worker.search import search_tour

TOUR_KEY = "tour_id"


def _of_tour(tour_id: uuid.UUID) -> ColumnElement[bool]:
    found: ColumnElement[bool] = Job.payload[TOUR_KEY].astext == str(tour_id)
    return found


async def is_requested(session: AsyncSession, tour_id: uuid.UUID) -> bool:
    """Whether a "Weiter suchen" of the tour waits for the worker."""
    found = await session.scalar(
        select(func.count())
        .select_from(Job)
        .where(
            Job.job_type == JobType.SUCHLAUF.value,
            Job.status == JobStatus.OFFEN.value,
            _of_tour(tour_id),
        )
    )
    return bool(found)


async def request_search(session: AsyncSession, clock: Clock, tour_id: uuid.UUID) -> uuid.UUID:
    """Ask the worker for one search run of the tour now; returns the job's id."""
    job_id = new_id()
    session.add(
        Job(
            id=job_id,
            job_type=JobType.SUCHLAUF.value,
            due_at=clock.now(),
            payload={TOUR_KEY: str(tour_id), "trigger": SearchTrigger.WEITER_SUCHEN.value},
            status=JobStatus.OFFEN.value,
            attempts=0,
        )
    )
    await session.flush()
    return job_id


async def _claim(session: AsyncSession, clock: Clock, skipped: Collection[uuid.UUID]) -> Job | None:
    statement = (
        select(Job)
        .where(
            Job.job_type == JobType.SUCHLAUF.value,
            Job.status == JobStatus.OFFEN.value,
            Job.due_at <= clock.now(),
        )
        .order_by(Job.due_at, Job.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if skipped:
        statement = statement.where(Job.id.not_in(list(skipped)))
    return await session.scalar(statement)


def _tour_id(job: Job) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(job.payload.get(TOUR_KEY)))
    except ValueError:
        return None


async def process_search_requests(
    sessions: async_sessionmaker[AsyncSession],
    clock: Clock,
    *,
    freight_search: FreightSearch,
    routing: RoutingProvider,
    max_pages: int,
    log: structlog.stdlib.BoundLogger,
) -> int:
    """Run every requested search that is due; returns how many tours were searched."""
    searched = 0
    skipped: set[uuid.UUID] = set()
    while True:
        job_id: uuid.UUID | None = None
        try:
            async with sessions() as session, session.begin():
                job = await _claim(session, clock, skipped)
                if job is None:
                    return searched
                job_id = job.id
                outcome = await _run(
                    session,
                    clock,
                    job,
                    freight_search=freight_search,
                    routing=routing,
                    max_pages=max_pages,
                    log=log,
                )
                if outcome == "busy":  # the tour is searched by another worker right now
                    skipped.add(job.id)
                    continue
                await session.execute(delete(Job).where(Job.id == job.id))
                searched += int(outcome == "searched")
        except Exception as error:
            if job_id is None:
                raise
            skipped.add(job_id)
            log.exception("requested search failed", job_id=str(job_id))
            async with sessions() as session, session.begin():
                await session.execute(
                    update(Job)
                    .where(Job.id == job_id)
                    .values(
                        status=JobStatus.FEHLER.value,
                        attempts=Job.attempts + 1,
                        last_error=type(error).__name__,
                    )
                )


async def _run(
    session: AsyncSession,
    clock: Clock,
    job: Job,
    *,
    freight_search: FreightSearch,
    routing: RoutingProvider,
    max_pages: int,
    log: structlog.stdlib.BoundLogger,
) -> str:
    """Search the job's tour: "searched", "dropped" (nothing to search) or "busy" (locked)."""
    tour_id = _tour_id(job)
    if tour_id is None:
        log.warning("search request without a tour dropped", job_id=str(job.id))
        return "dropped"
    tour = await session.scalar(
        select(Tour)
        .where(Tour.id == tour_id)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )
    if tour is None:
        known = await session.scalar(
            select(func.count()).select_from(Tour).where(Tour.id == tour_id)
        )
        return "busy" if known else "dropped"
    active = await session.scalar(select(Vehicle.is_active).where(Vehicle.id == tour.vehicle_id))
    if not is_planned(TourStatus(tour.status)) or not active:
        log.info("search request dropped", tour_id=str(tour.id), status=tour.status)
        return "dropped"
    await search_tour(
        session,
        clock,
        tour,
        freight_search=freight_search,
        routing=routing,
        max_pages=max_pages,
        log=log,
        trigger=SearchTrigger.WEITER_SUCHEN,
    )
    return "searched"
