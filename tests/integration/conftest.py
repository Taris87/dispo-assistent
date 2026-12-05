"""Integration fixtures: a migrated PostgreSQL from TEST_DATABASE_URL (CI service container)."""

import os
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from dispo_assistent.bootstrap import bootstrap
from dispo_assistent.core.clock import FixedClock
from dispo_assistent.core.ids import new_id
from dispo_assistent.core.logging import get_logger
from dispo_assistent.core.schemas import GeoPoint
from dispo_assistent.db.session import session_factory
from dispo_assistent.exchange.mock import MockFreightSearch
from dispo_assistent.geo.geonames import parse_geonames
from dispo_assistent.geo.repository import upsert_postal_codes
from dispo_assistent.persons.models import Person
from dispo_assistent.routing.mock import MockRoutingProvider
from dispo_assistent.routing.schemas import Route, RouteLeg
from dispo_assistent.seed import seed
from dispo_assistent.telegram.fake import FakeTelegram
from dispo_assistent.tours.models import Tour
from dispo_assistent.worker.notify import Notifier
from dispo_assistent.worker.search import search_tour

ROOT = Path(__file__).resolve().parents[2]
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")


@pytest.fixture(scope="session")
def database_url() -> str:
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL not set")
    return TEST_DATABASE_URL


@pytest.fixture(scope="session")
def alembic_config(database_url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


@pytest.fixture(scope="session")
def migrated(alembic_config: Config) -> None:
    command.upgrade(alembic_config, "head")


@pytest.fixture
async def session(database_url: str, migrated: None) -> AsyncIterator[AsyncSession]:
    """A session whose transaction is rolled back after the test, so the database stays clean."""
    engine = create_async_engine(database_url)
    try:
        async with session_factory(engine)() as db_session:
            yield db_session
            await db_session.rollback()
    finally:
        await engine.dispose()


# Tables the committing worker tests write to; emptied before and after each such test so the
# rollback-only tests keep seeing an empty database.
COMMITTED_TABLES = (
    "jobs",
    "admin_actions",
    "notifications",
    "audit_events",
    "settings",
    "exclusions",
    "rejection_stats",
    "candidates",
    "route_cache",
    "search_runs",
    "offer_raw_payloads",
    "offers",
    "gaps",
    "tour_stops",
    "tours",
    "vehicles",
    "web_sessions",
    "web_users",
    "persons",
    "permissions",
    "postal_codes",
)


@pytest.fixture
async def committed_engine(database_url: str, migrated: None) -> AsyncIterator[AsyncEngine]:
    """An engine whose transactions really commit (several connections, worker tests)."""
    engine = create_async_engine(database_url)

    async def empty() -> None:
        async with engine.begin() as connection:
            await connection.execute(text(f"TRUNCATE TABLE {', '.join(COMMITTED_TABLES)} CASCADE"))

    await empty()
    try:
        yield engine
    finally:
        await empty()
        await engine.dispose()


# --- Telegram: a committed world with the seed, a searched T-01 and a fake Telegram ---

TELEGRAM_CHAT_ID = -1001234567890
ADMIN_TELEGRAM_ID = 123456789
MEMBER_TELEGRAM_ID = 555000111


@dataclass
class TelegramWorld:
    sessions: async_sessionmaker[AsyncSession]
    clock: FixedClock
    telegram: FakeTelegram
    notifier: Notifier
    routing: MockRoutingProvider


def _point(longitude: float, latitude: float) -> GeoPoint:
    return GeoPoint(longitude=longitude, latitude=latitude)


def a1_routing() -> MockRoutingProvider:
    """Gap Köln -> Hamburg along the A1 (postal-code centres of the sample); every other route
    100 km and 1 h per leg."""
    koeln, hamburg = _point(6.9542, 50.9381), _point(9.9931, 53.5503)
    line = (
        koeln,
        _point(7.1508, 51.2562),
        _point(7.4653, 51.5136),
        _point(7.6256, 51.9625),
        _point(8.0472, 52.2799),
        _point(8.8072, 53.0758),
        hamburg,
    )
    route = Route(
        provider="mock",
        distance_m=430_000,
        duration_s=16_000,
        legs=(RouteLeg(distance_m=430_000, duration_s=16_000),),
        line=line,
    )
    return MockRoutingProvider(routes={(koeln, hamburg): route})


@pytest.fixture
async def telegram_world(committed_engine: AsyncEngine) -> TelegramWorld:
    """Seed with admin and a member, T-01 searched on D0 10:00 Berlin; nothing reported yet."""
    clock = FixedClock(datetime(2026, 12, 7, 9, 0, tzinfo=UTC))
    sessions = session_factory(committed_engine)
    routing = a1_routing()
    async with sessions() as session, session.begin():
        await upsert_postal_codes(
            session,
            parse_geonames(
                (ROOT / "tests/fixtures/postal_codes/DE_sample.txt").read_text("utf-8").splitlines()
            ),
            source="test",
            source_date=date(2026, 12, 1),
        )
        await bootstrap(session, clock=clock, defaults_path=ROOT / "config" / "defaults.yaml")
        await seed(
            session,
            clock=clock,
            fixtures_dir=ROOT / "fixtures" / "vehicles",
            admin_telegram_id=ADMIN_TELEGRAM_ID,
            tours_dir=ROOT / "fixtures" / "tours",
            routing=routing,
        )
        session.add(
            Person(
                id=new_id(),
                telegram_user_id=MEMBER_TELEGRAM_ID,
                display_name="TEST-Mitglied",
                role="MITGLIED",
                is_active=True,
                created_at=clock.now(),
            )
        )
    async with sessions() as session, session.begin():
        tour = await session.scalar(select(Tour).where(Tour.source_ref == "SEED:T-01"))
        assert tour is not None
        await search_tour(
            session,
            clock,
            tour,
            freight_search=MockFreightSearch(
                clock, ROOT / "fixtures" / "exchange" / "freight-offers"
            ),
            routing=routing,
            max_pages=5,
            log=get_logger("dispo_assistent.worker"),
        )
    telegram = FakeTelegram()
    return TelegramWorld(
        sessions=sessions,
        clock=clock,
        telegram=telegram,
        notifier=Notifier(transport=telegram, chat_id=TELEGRAM_CHAT_ID),
        routing=routing,
    )
