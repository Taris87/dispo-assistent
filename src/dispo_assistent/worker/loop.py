"""The worker loop (ARCHITECTURE 3.1, 10): pull due tours with FOR UPDATE SKIP LOCKED.

Every pass first runs the deletion job when it is due (`worker.retention`, WP 1.8), so expired
offer content is gone before new hits are searched and reported. After the due tours it runs the
searches the admin asked for with "Weiter suchen" (`worker.search_requests`, WP 2.7), also of full
tours. What is ready is then reported
to Telegram when the bot is on (stage 1), otherwise only shown in the dashboard of the web app
(`worker.display`, J65): with `BOT_ENABLED=false` the worker sends nothing.

Each due tour is searched in its own transaction while its row stays locked, so a second worker
skips it. `next_search_at` moves on only when the transaction commits: after a crash or restart
the tour is still due and nothing is lost. All due dates live in the database.
"""

from __future__ import annotations

import asyncio
import uuid
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dispo_assistent.core.clock import Clock
from dispo_assistent.exchange.protocols import FreightSearch
from dispo_assistent.routing.protocols import RoutingProvider
from dispo_assistent.worker import repository
from dispo_assistent.worker.display import display_pending
from dispo_assistent.worker.notify import Notifier, notify_pending
from dispo_assistent.worker.retention import run_deletion_job
from dispo_assistent.worker.search import search_tour
from dispo_assistent.worker.search_requests import process_search_requests


@dataclass
class WorkerHeartbeat:
    """When the loop last finished a pass; `/ready` reports a stale worker (I11)."""

    last_pass_at: datetime | None = None
    passes: int = field(default=0)

    def beat(self, at: datetime) -> None:
        self.last_pass_at = at
        self.passes += 1


async def process_due_tours(
    sessions: async_sessionmaker[AsyncSession],
    clock: Clock,
    *,
    freight_search: FreightSearch,
    routing: RoutingProvider,
    max_pages: int,
    log: structlog.stdlib.BoundLogger,
) -> int:
    """Search every tour that is due now; returns how many were searched successfully.

    A tour whose search fails with an unexpected error is rolled back (still due) and skipped
    for the rest of this pass, so one broken tour cannot stall the others.
    """
    processed = 0
    failed: set[uuid.UUID] = set()
    while True:
        tour_id: uuid.UUID | None = None
        try:
            async with sessions() as session, session.begin():
                tour = await repository.claim_due_tour(session, clock.now(), exclude=failed)
                if tour is None:
                    return processed
                tour_id = tour.id
                await search_tour(
                    session,
                    clock,
                    tour,
                    freight_search=freight_search,
                    routing=routing,
                    max_pages=max_pages,
                    log=log,
                )
        except Exception:
            if tour_id is None:
                raise
            failed.add(tour_id)
            log.exception("search run failed, tour stays due", tour_id=str(tour_id))
            continue
        processed += 1


async def worker_pass(
    sessions: async_sessionmaker[AsyncSession],
    clock: Clock,
    *,
    freight_search: FreightSearch,
    routing: RoutingProvider,
    max_pages: int,
    log: structlog.stdlib.BoundLogger,
    notifier: Notifier | None,
) -> int:
    """One pass: delete expired offer content, search the due tours and the requested searches,
    then report what is ready to Telegram (bot on) or show it in the dashboard (bot off, nothing
    is sent)."""
    await run_deletion_job(sessions, clock, log=log)
    processed = await process_due_tours(
        sessions,
        clock,
        freight_search=freight_search,
        routing=routing,
        max_pages=max_pages,
        log=log,
    )
    processed += await process_search_requests(
        sessions,
        clock,
        freight_search=freight_search,
        routing=routing,
        max_pages=max_pages,
        log=log,
    )
    if notifier is not None:
        await notify_pending(sessions, clock, notifier, log=log)
    else:
        await display_pending(sessions, clock, log=log)
    return processed


async def run_worker(
    stop: asyncio.Event,
    *,
    sessions: async_sessionmaker[AsyncSession],
    clock: Clock,
    freight_search: FreightSearch,
    routing: RoutingProvider,
    tick_seconds: float,
    max_pages: int,
    log: structlog.stdlib.BoundLogger,
    heartbeat: WorkerHeartbeat | None = None,
    notifier: Notifier | None = None,
) -> None:
    """Pass over the due tours every `tick_seconds` until `stop` is set.

    A pass still running when `stop` is set is cancelled: its transaction rolls back and the tour
    it was searching stays due for the next start.
    """
    log.info("worker started", tick_seconds=tick_seconds, provider=freight_search.provider.value)
    stopping = asyncio.create_task(stop.wait())
    try:
        while not stop.is_set():
            current = asyncio.create_task(
                worker_pass(
                    sessions,
                    clock,
                    freight_search=freight_search,
                    routing=routing,
                    max_pages=max_pages,
                    log=log,
                    notifier=notifier,
                )
            )
            await asyncio.wait({current, stopping}, return_when=asyncio.FIRST_COMPLETED)
            if not current.done():
                current.cancel()
                with suppress(asyncio.CancelledError):
                    await current
                break
            if current.exception() is not None:  # e.g. database unreachable: try again next tick
                log.error("worker pass failed", exc_info=current.exception())
            elif heartbeat is not None:
                heartbeat.beat(clock.now())
            with suppress(TimeoutError):
                await asyncio.wait_for(asyncio.shield(stopping), timeout=tick_seconds)
    finally:
        stopping.cancel()
        with suppress(asyncio.CancelledError):
            await stopping
    log.info("worker stopped")
