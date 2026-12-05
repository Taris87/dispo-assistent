"""Seed (vehicles, admin) and bootstrap (settings, permissions) against the database."""

from datetime import UTC, date, datetime
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.bootstrap import bootstrap
from dispo_assistent.core.clock import FixedClock
from dispo_assistent.geo.geonames import parse_geonames
from dispo_assistent.geo.repository import upsert_postal_codes
from dispo_assistent.persons.models import Permission, Person
from dispo_assistent.persons.schemas import AdminAction, Role
from dispo_assistent.seed import seed
from dispo_assistent.settings.definitions import SETTING_DEFINITIONS
from dispo_assistent.vehicles.models import Vehicle

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "tests" / "fixtures" / "postal_codes" / "DE_sample.txt"
ADMIN_TELEGRAM_ID = 123456789


async def test_seed_and_bootstrap_are_idempotent(session: AsyncSession) -> None:
    clock = FixedClock(datetime(2026, 12, 1, 15, 0, tzinfo=UTC))
    await upsert_postal_codes(
        session,
        parse_geonames(SAMPLE.read_text(encoding="utf-8").splitlines()),
        source="test",
        source_date=date(2026, 12, 1),
    )

    first = await seed(
        session,
        clock=clock,
        fixtures_dir=ROOT / "fixtures" / "vehicles",
        admin_telegram_id=ADMIN_TELEGRAM_ID,
    )
    assert [r.created for r in first.vehicles] == [True, True]
    assert all(r.home_point_resolved for r in first.vehicles)
    assert first.admin_created is True

    second = await seed(
        session,
        clock=clock,
        fixtures_dir=ROOT / "fixtures" / "vehicles",
        admin_telegram_id=ADMIN_TELEGRAM_ID,
    )
    assert [r.created for r in second.vehicles] == [False, False]
    assert second.admin_created is False

    vehicles = {v.label: v for v in (await session.scalars(select(Vehicle))).all()}
    assert set(vehicles) >= {"TEST-01", "TEST-02"}
    assert vehicles["TEST-02"].payload_kg is None
    assert vehicles["TEST-01"].home_point is not None
    assert vehicles["TEST-01"].data_sources["payload_kg"]["source"] == "seed"

    admin = await session.scalar(select(Person).where(Person.telegram_user_id == ADMIN_TELEGRAM_ID))
    assert admin is not None
    assert admin.role == Role.ADMIN.value

    report = await bootstrap(session, clock=clock, defaults_path=ROOT / "config" / "defaults.yaml")
    assert set(report.settings_seeded) == set(SETTING_DEFINITIONS)
    assert report.permissions_seeded == len(Role) * len(AdminAction)
    again = await bootstrap(session, clock=clock, defaults_path=ROOT / "config" / "defaults.yaml")
    assert again.settings_seeded == []
    assert again.permissions_seeded == 0

    allowed = await session.scalar(
        select(func.count()).select_from(Permission).where(Permission.allowed.is_(True))
    )
    assert allowed == len(AdminAction)
