"""Settings service against the database: seeding, scope resolution, versions, audit."""

import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.audit.models import AuditEvent
from dispo_assistent.audit.schemas import ActorType
from dispo_assistent.core.clock import FixedClock
from dispo_assistent.persons.models import Person
from dispo_assistent.settings.defaults import load_defaults
from dispo_assistent.settings.definitions import SETTING_DEFINITIONS, SettingValidationError
from dispo_assistent.settings.models import Setting
from dispo_assistent.settings.schemas import SettingScope
from dispo_assistent.settings.service import MissingSettingError, SettingsService

ROOT = Path(__file__).resolve().parents[2]
DEFAULTS = ROOT / "config" / "defaults.yaml"
VEHICLE_ID = uuid.UUID("018f0000-0000-7000-8000-00000000aa01")
TOUR_ID = uuid.UUID("018f0000-0000-7000-8000-00000000bb01")


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(datetime(2026, 12, 1, 15, 0, tzinfo=UTC))


async def test_seed_defaults_once_then_resolve_by_scope_and_version(
    session: AsyncSession, clock: FixedClock
) -> None:
    service = SettingsService(session, clock)
    defaults = load_defaults(DEFAULTS)

    seeded = await service.seed_defaults(defaults)
    assert set(seeded) == set(SETTING_DEFINITIONS)
    assert await service.seed_defaults(defaults) == [], "second run seeds nothing"

    horizon = await service.require("search.horizon_days")
    assert (horizon.value, horizon.scope) == (7, SettingScope.GLOBAL)
    assert horizon.version >= 1

    before = await service.current_version()
    override = await service.set(
        "detour.max_km",
        15,
        scope=SettingScope.VEHICLE,
        scope_id=VEHICLE_ID,
        changed_by=None,
        comment="test override",
    )
    assert override.version == before + 1
    assert (await service.require("detour.max_km", vehicle_id=VEHICLE_ID)).value == 15
    assert (await service.require("detour.max_km")).value == 100, "global unchanged"

    tour = await service.set(
        "detour.max_km",
        5,
        scope=SettingScope.TOUR,
        scope_id=TOUR_ID,
        changed_by=None,
    )
    assert tour.version == override.version + 1
    found = await service.require("detour.max_km", vehicle_id=VEHICLE_ID, tour_id=TOUR_ID)
    assert (found.value, found.scope) == (5, SettingScope.TOUR)

    newer = await service.set(
        "detour.max_km", 20, scope=SettingScope.VEHICLE, scope_id=VEHICLE_ID, changed_by=None
    )
    assert newer.version > override.version
    assert (await service.require("detour.max_km", vehicle_id=VEHICLE_ID)).value == 20

    audited = await session.scalar(
        select(func.count())
        .select_from(AuditEvent)
        .where(AuditEvent.event_type == "SETTING_CHANGED")
    )
    assert audited == len(SETTING_DEFINITIONS) + 3


async def test_set_rejects_invalid_values_and_scope_mismatches(
    session: AsyncSession, clock: FixedClock
) -> None:
    service = SettingsService(session, clock)
    with pytest.raises(SettingValidationError):
        await service.set("search.interval_min", 0, changed_by=None)
    with pytest.raises(ValueError, match="scope_id"):
        await service.set("search.interval_min", 10, scope=SettingScope.VEHICLE, changed_by=None)
    with pytest.raises(ValueError, match="scope_id"):
        await service.set("search.interval_min", 10, scope_id=VEHICLE_ID, changed_by=None)
    with pytest.raises(MissingSettingError):
        await service.require("rank.weights")


# --- WP 2.8: scopes per key, removing a vehicle or tour value, origin of a change ---------------

PERSON_ID = uuid.UUID("018f0000-0000-7000-8000-00000000cc01")


async def _person(session: AsyncSession) -> uuid.UUID:
    session.add(
        Person(
            id=PERSON_ID,
            telegram_user_id=None,
            display_name="TEST Admin",
            role="ADMIN",
            is_active=True,
            created_at=datetime(2026, 12, 1, tzinfo=UTC),
        )
    )
    await session.flush()
    return PERSON_ID


async def test_set_refuses_a_scope_the_key_cannot_have(
    session: AsyncSession, clock: FixedClock
) -> None:
    service = SettingsService(session, clock)
    with pytest.raises(ValueError, match="scope TOUR"):
        await service.set(
            "search.interval_min", 10, scope=SettingScope.TOUR, scope_id=TOUR_ID, changed_by=None
        )
    with pytest.raises(ValueError, match="scope VEHICLE"):
        await service.set(
            "rank.weights",
            {"detour": 1.0, "revenue_per_km": 0.0},
            scope=SettingScope.VEHICLE,
            scope_id=VEHICLE_ID,
            changed_by=None,
        )


async def test_a_web_change_names_the_person_and_its_origin(
    session: AsyncSession, clock: FixedClock
) -> None:
    person = await _person(session)
    service = SettingsService(session, clock)
    await service.seed_defaults(load_defaults(DEFAULTS))
    clock.advance(minutes=5)

    changed = await service.set(
        "corridor.max_distance_km", 40, changed_by=person, actor_type=ActorType.WEB
    )

    found = await service.require("corridor.max_distance_km")
    assert (found.value, found.version, found.changed_by) == (40, changed.version, person)
    assert found.valid_from == clock.now()
    event = await session.scalar(
        select(AuditEvent)
        .where(AuditEvent.event_type == "SETTING_CHANGED")
        .order_by(AuditEvent.occurred_at.desc(), AuditEvent.id.desc())
        .limit(1)
    )
    assert event is not None
    assert (event.actor_type, event.actor_id) == ("WEB", person)
    assert event.details["value"] == 40
    assert event.details["version"] == changed.version


async def test_removing_a_tour_value_is_a_new_version_and_falls_back(
    session: AsyncSession, clock: FixedClock
) -> None:
    person = await _person(session)
    service = SettingsService(session, clock)
    await service.seed_defaults(load_defaults(DEFAULTS))
    await service.set(
        "detour.max_km", 60, scope=SettingScope.VEHICLE, scope_id=VEHICLE_ID, changed_by=person
    )
    tour = await service.set(
        "detour.max_km", 40, scope=SettingScope.TOUR, scope_id=TOUR_ID, changed_by=person
    )

    removed = await service.remove(
        "detour.max_km",
        scope=SettingScope.TOUR,
        scope_id=TOUR_ID,
        changed_by=person,
        actor_type=ActorType.WEB,
    )

    assert removed.version == tour.version + 1
    assert removed.removed
    found = await service.require("detour.max_km", vehicle_id=VEHICLE_ID, tour_id=TOUR_ID)
    assert (found.value, found.scope) == (60, SettingScope.VEHICLE)
    stored = await session.scalar(select(Setting).where(Setting.version == removed.version))
    assert stored is not None
    assert stored.value is None, "kept as JSON null, the row stays as evidence"
    event = await session.scalar(
        select(AuditEvent)
        .where(AuditEvent.event_type == "SETTING_CHANGED")
        .order_by(AuditEvent.occurred_at.desc(), AuditEvent.id.desc())
        .limit(1)
    )
    assert event is not None
    assert event.details["value"] is None
    assert event.details["removed"] is True
    assert event.tour_id == TOUR_ID


async def test_a_global_value_cannot_be_removed(session: AsyncSession, clock: FixedClock) -> None:
    service = SettingsService(session, clock)
    with pytest.raises(ValueError, match="GLOBAL"):
        await service.remove("detour.max_km", scope=SettingScope.GLOBAL, changed_by=None)


async def test_newest_version_of_the_keys_that_apply(
    session: AsyncSession, clock: FixedClock
) -> None:
    service = SettingsService(session, clock)
    assert await service.newest_version(["detour.max_km"]) == 0
    await service.seed_defaults(load_defaults(DEFAULTS))
    seeded = await service.current_version()
    detour = await service.set(
        "detour.max_km", 60, scope=SettingScope.VEHICLE, scope_id=VEHICLE_ID, changed_by=None
    )
    other = await service.set(
        "detour.max_km", 70, scope=SettingScope.TOUR, scope_id=TOUR_ID, changed_by=None
    )
    await service.set("search.horizon_days", 5, changed_by=None)

    keys = ["detour.max_km", "corridor.max_distance_km"]
    assert await service.newest_version(keys, vehicle_id=VEHICLE_ID) == detour.version
    assert await service.newest_version(keys, vehicle_id=VEHICLE_ID, tour_id=TOUR_ID) == (
        other.version
    )
    other_vehicle = uuid.UUID("018f0000-0000-7000-8000-00000000aa02")
    assert await service.newest_version(keys, vehicle_id=other_vehicle) <= seeded
    assert await service.newest_version([]) == 0
