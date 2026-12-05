"""Seed data for dev and test only: invented vehicles, the first admin and the reference tours.

    python -m dispo_assistent.seed [--fixtures fixtures/vehicles] [--tours fixtures/tours]

Refuses to run with APP_ENV=prod. The admin comes from SEED_ADMIN_TELEGRAM_ID; the tours need
that admin (as creator) and the settings start values (python -m dispo_assistent.bootstrap). Points
resolve through `postal_codes`, so load the postal codes first (see data/postal_codes/README.md).
Tour times are shifted like the mock offers, so that the reference week starts today.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent import registry  # noqa: F401 - loads every model, so all FK targets resolve
from dispo_assistent.audit import service as audit
from dispo_assistent.audit.schemas import ActorType, AuditEventType
from dispo_assistent.core.clock import Clock, SystemClock
from dispo_assistent.core.config import Settings
from dispo_assistent.core.ids import new_id
from dispo_assistent.core.localtime import local_date
from dispo_assistent.core.logging import configure_logging, get_logger
from dispo_assistent.core.runtime import run_async
from dispo_assistent.db.engine import create_engine
from dispo_assistent.db.session import session_factory
from dispo_assistent.exchange.mock import shift_days_for
from dispo_assistent.persons.models import Person
from dispo_assistent.persons.schemas import Role
from dispo_assistent.routing.factory import build_routing_provider, close_routing_provider
from dispo_assistent.routing.mock import NoRoutingProvider
from dispo_assistent.routing.protocols import RoutingProvider
from dispo_assistent.tours.models import Tour
from dispo_assistent.vehicles.fixtures import DEFAULT_FIXTURES_DIR, load_vehicle_fixtures
from dispo_assistent.vehicles.repository import SeedResult, upsert_seed_vehicle
from dispo_assistent.worker.tours import (
    DEFAULT_TOUR_FIXTURES_DIR,
    GapRefresh,
    TourSeedResult,
    cached_routing,
    ensure_routes,
    load_tour_fixtures,
    refresh_gaps,
    seed_tour,
)

SEED_ADMIN_DISPLAY_NAME = "Admin (Seed)"


@dataclass(frozen=True)
class SeedReport:
    vehicles: list[SeedResult] = field(default_factory=list)
    admin_created: bool = False
    tours: list[TourSeedResult] = field(default_factory=list)
    gaps: list[GapRefresh] = field(default_factory=list)


async def seed_admin(session: AsyncSession, telegram_user_id: int, clock: Clock) -> bool:
    """Create the first admin if the Telegram id is unknown; returns True when created."""
    existing = await session.scalar(
        select(Person).where(Person.telegram_user_id == telegram_user_id)
    )
    if existing is not None:
        return False
    user = Person(
        id=new_id(),
        telegram_user_id=telegram_user_id,
        display_name=SEED_ADMIN_DISPLAY_NAME,
        role=Role.ADMIN.value,
        is_active=True,
        created_at=clock.now(),
    )
    session.add(user)
    await session.flush()
    await audit.record(
        session,
        clock,
        event_type=AuditEventType.USER_ADDED,
        actor_type=ActorType.SYSTEM,
        actor_id=user.id,
        details={"role": Role.ADMIN.value, "source": "seed"},
    )
    return True


async def seed_tours(
    session: AsyncSession,
    *,
    clock: Clock,
    tours_dir: Path,
    admin_telegram_id: int,
    routing: RoutingProvider,
) -> tuple[list[TourSeedResult], list[GapRefresh]]:
    """Create the reference tours once, derive their gaps and try their routes."""
    admin_id = await session.scalar(
        select(Person.id).where(Person.telegram_user_id == admin_telegram_id)
    )
    if admin_id is None:
        raise LookupError("seed tours need the admin from SEED_ADMIN_TELEGRAM_ID")
    shift_days = shift_days_for(local_date(clock.now()))
    results = [
        await seed_tour(session, clock, tour, created_by=admin_id, shift_days=shift_days)
        for tour in load_tour_fixtures(tours_dir)
    ]
    refreshes: list[GapRefresh] = []
    for vehicle_id in dict.fromkeys(result.vehicle_id for result in results):
        refreshes.extend(await refresh_gaps(session, clock, vehicle_id))
    cached = await cached_routing(session, clock, routing)
    for result in results:
        tour = await session.get(Tour, result.tour_id)
        if tour is not None:
            await ensure_routes(session, clock, tour, routing=cached)
    return results, refreshes


async def seed(
    session: AsyncSession,
    *,
    clock: Clock,
    fixtures_dir: Path = DEFAULT_FIXTURES_DIR,
    admin_telegram_id: int | None,
    tours_dir: Path | None = None,
    routing: RoutingProvider | None = None,
) -> SeedReport:
    """Upsert the fixture vehicles, the admin and (with `tours_dir`) the tours; no commit."""
    results = [
        await upsert_seed_vehicle(session, vehicle, clock)
        for vehicle in load_vehicle_fixtures(fixtures_dir)
    ]
    admin_created = False
    tours: list[TourSeedResult] = []
    gaps: list[GapRefresh] = []
    if admin_telegram_id is not None:
        admin_created = await seed_admin(session, admin_telegram_id, clock)
        if tours_dir is not None:
            tours, gaps = await seed_tours(
                session,
                clock=clock,
                tours_dir=tours_dir,
                admin_telegram_id=admin_telegram_id,
                routing=routing if routing is not None else NoRoutingProvider(),
            )
    return SeedReport(vehicles=results, admin_created=admin_created, tours=tours, gaps=gaps)


async def run(fixtures_dir: Path, tours_dir: Path) -> SeedReport:
    settings = Settings()
    configure_logging(settings.log_level)
    log = get_logger("dispo_assistent.seed")
    if settings.app_env == "prod":
        raise SystemExit("seed data is for dev and test only (RULES.md rule 12)")
    if settings.seed_admin_telegram_id is None:
        log.warning("SEED_ADMIN_TELEGRAM_ID is not set: no admin and no tours are seeded")
    engine = create_engine(settings)
    routing = build_routing_provider(settings)
    try:
        async with session_factory(engine)() as session:
            report = await seed(
                session,
                clock=SystemClock(),
                fixtures_dir=fixtures_dir,
                admin_telegram_id=settings.seed_admin_telegram_id,
                tours_dir=tours_dir,
                routing=routing,
            )
            await session.commit()
    finally:
        await close_routing_provider(routing)
        await engine.dispose()
    log.info(
        "seed finished",
        vehicles=[
            {"plate": r.plate, "created": r.created, "home_point": r.home_point_resolved}
            for r in report.vehicles
        ],
        admin_created=report.admin_created,
        tours=[{"label": t.label, "created": t.created} for t in report.tours],
        gaps=[{"created": g.created, "replaced": g.replaced, "kept": g.kept} for g in report.gaps],
    )
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Seed invented vehicles, the first admin and the reference tours."
    )
    parser.add_argument("--fixtures", type=Path, default=DEFAULT_FIXTURES_DIR)
    parser.add_argument("--tours", type=Path, default=DEFAULT_TOUR_FIXTURES_DIR)
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    run_async(run(args.fixtures, args.tours))


if __name__ == "__main__":
    main()
