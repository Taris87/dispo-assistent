"""Worker loop against PostgreSQL with real commits (WP 1.5, "Fertig wenn"):

- a due tour is searched exactly once, also with two worker instances;
- `next_search_at` moves on by the Takt;
- after a crash, a cancelled pass or a restart nothing is lost: the tour is still due.
"""

import asyncio
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from dispo_assistent.bootstrap import bootstrap
from dispo_assistent.core.clock import FixedClock
from dispo_assistent.core.logging import get_logger
from dispo_assistent.db.session import session_factory
from dispo_assistent.exchange.mock import MockFreightSearch
from dispo_assistent.exchange.protocols import FreightSearch
from dispo_assistent.exchange.schemas import FreightOfferSearch, OfferPage, Provider, RawOffer
from dispo_assistent.geo.geonames import parse_geonames
from dispo_assistent.geo.repository import upsert_postal_codes
from dispo_assistent.routing.mock import MockRoutingProvider
from dispo_assistent.search.models import SearchRun
from dispo_assistent.seed import seed
from dispo_assistent.tours.models import Tour
from dispo_assistent.worker.loop import WorkerHeartbeat, process_due_tours, run_worker

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "tests" / "fixtures" / "postal_codes" / "DE_sample.txt"
OFFERS = ROOT / "fixtures" / "exchange" / "freight-offers"
D0 = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
LOG = get_logger("dispo_assistent.worker")


async def prepare(engine: AsyncEngine, clock: FixedClock) -> None:
    """Commit postal codes, settings, vehicles and the reference tours; only T-01 is due."""
    async with session_factory(engine)() as session, session.begin():
        await upsert_postal_codes(
            session,
            parse_geonames(SAMPLE.read_text(encoding="utf-8").splitlines()),
            source="test",
            source_date=date(2026, 12, 1),
        )
        await bootstrap(session, clock=clock, defaults_path=ROOT / "config" / "defaults.yaml")
        await seed(
            session,
            clock=clock,
            fixtures_dir=ROOT / "fixtures" / "vehicles",
            admin_telegram_id=123456789,
            tours_dir=ROOT / "fixtures" / "tours",
            routing=MockRoutingProvider(),
        )
        await session.execute(
            update(Tour)
            .where(Tour.source_ref == "SEED:T-02")
            .values(next_search_at=D0 + timedelta(days=1))
        )


async def state(engine: AsyncEngine) -> tuple[datetime | None, int]:
    """`next_search_at` of T-01 and the number of search runs, read in a fresh transaction."""
    async with session_factory(engine)() as session:
        due = await session.scalar(
            select(Tour.next_search_at).where(Tour.source_ref == "SEED:T-01")
        )
        runs = await session.scalar(select(func.count()).select_from(SearchRun))
    return due, int(runs or 0)


async def process(
    sessions: async_sessionmaker[AsyncSession], clock: FixedClock, search: FreightSearch
) -> int:
    return await process_due_tours(
        sessions,
        clock,
        freight_search=search,
        routing=MockRoutingProvider(),
        max_pages=5,
        log=LOG,
    )


class BlockingSearch:
    """Holds the first search open until released, so a second worker meets a locked tour."""

    def __init__(self, inner: MockFreightSearch) -> None:
        self.inner = inner
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    @property
    def provider(self) -> Provider:
        return self.inner.provider

    @property
    def deep_link_hosts(self) -> frozenset[str]:
        return self.inner.deep_link_hosts

    async def find_offers(self, profile: FreightOfferSearch, page: int) -> OfferPage:
        self.entered.set()
        await self.release.wait()
        return await self.inner.find_offers(profile, page)

    async def lookup_offer(self, public_id: str) -> RawOffer | None:
        return await self.inner.lookup_offer(public_id)


class CrashingSearch(BlockingSearch):
    """A programming error in the middle of a search (not an adapter error)."""

    async def find_offers(self, profile: FreightOfferSearch, page: int) -> OfferPage:
        raise RuntimeError("crash in the middle of a search")


async def test_a_due_tour_is_searched_exactly_once_by_two_workers(
    committed_engine: AsyncEngine,
) -> None:
    clock = FixedClock(D0)
    await prepare(committed_engine, clock)
    sessions = session_factory(committed_engine)
    blocking = BlockingSearch(MockFreightSearch(clock, OFFERS))

    first = asyncio.create_task(process(sessions, clock, blocking))
    await asyncio.wait_for(blocking.entered.wait(), timeout=10)  # worker 1 holds T-01 locked
    assert await process(sessions, clock, MockFreightSearch(clock, OFFERS)) == 0  # worker 2

    blocking.release.set()
    assert await asyncio.wait_for(first, timeout=10) == 1
    assert await process(sessions, clock, MockFreightSearch(clock, OFFERS)) == 0  # not due now

    due, runs = await state(committed_engine)
    assert due == D0 + timedelta(minutes=30)  # moved on by the Takt (C11)
    assert runs == 1  # one open gap, searched once


async def test_a_crashed_search_leaves_the_tour_due_after_a_restart(
    committed_engine: AsyncEngine, database_url: str
) -> None:
    clock = FixedClock(D0)
    await prepare(committed_engine, clock)
    crashing = CrashingSearch(MockFreightSearch(clock, OFFERS))
    assert await process(session_factory(committed_engine), clock, crashing) == 0
    assert await state(committed_engine) == (D0, 0)  # rolled back: still due, no run stored

    restarted = create_async_engine(database_url)  # a new process after the crash
    try:
        later = FixedClock(D0 + timedelta(minutes=5))
        assert (
            await process(session_factory(restarted), later, MockFreightSearch(later, OFFERS)) == 1
        )
    finally:
        await restarted.dispose()
    assert await state(committed_engine) == (D0 + timedelta(minutes=35), 1)


async def test_stopping_the_worker_mid_search_keeps_the_tour_due(
    committed_engine: AsyncEngine,
) -> None:
    clock = FixedClock(D0)
    await prepare(committed_engine, clock)
    blocking = BlockingSearch(MockFreightSearch(clock, OFFERS))
    stop = asyncio.Event()
    heartbeat = WorkerHeartbeat()
    worker = asyncio.create_task(
        run_worker(
            stop,
            sessions=session_factory(committed_engine),
            clock=clock,
            freight_search=blocking,
            routing=MockRoutingProvider(),
            tick_seconds=0.05,
            max_pages=5,
            log=LOG,
            heartbeat=heartbeat,
        )
    )
    await asyncio.wait_for(blocking.entered.wait(), timeout=10)
    stop.set()  # e.g. SIGTERM during a deployment
    await asyncio.wait_for(worker, timeout=10)
    assert heartbeat.last_pass_at is None
    assert await state(committed_engine) == (D0, 0)


async def test_the_worker_loop_searches_due_tours_and_beats(committed_engine: AsyncEngine) -> None:
    clock = FixedClock(D0)
    await prepare(committed_engine, clock)
    stop = asyncio.Event()
    heartbeat = WorkerHeartbeat()
    worker = asyncio.create_task(
        run_worker(
            stop,
            sessions=session_factory(committed_engine),
            clock=clock,
            freight_search=MockFreightSearch(clock, OFFERS),
            routing=MockRoutingProvider(),
            tick_seconds=0.05,
            max_pages=5,
            log=LOG,
            heartbeat=heartbeat,
        )
    )
    for _ in range(200):
        if heartbeat.passes >= 2:
            break
        await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(worker, timeout=10)
    assert heartbeat.last_pass_at == D0
    assert await state(committed_engine) == (D0 + timedelta(minutes=30), 1)
