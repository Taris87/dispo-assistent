"""Migration 0009 (WP 2.6): `exclusions` and `rejection_stats`. Additions only; the downgrade
refuses while either table holds rows and never deletes them (J69)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import text

pytestmark = pytest.mark.integration

HEAD = "0011_account_actions"
BEFORE = "0008_planning"
PERSON = uuid.UUID("00000000-0000-7000-8000-000000000091")
VEHICLE = uuid.UUID("00000000-0000-7000-8000-000000000092")
TOUR = uuid.UUID("00000000-0000-7000-8000-000000000093")
DELETE_ORDER = ("exclusions", "rejection_stats", "tours", "vehicles", "persons")
BASE = [
    """INSERT INTO persons (id, telegram_user_id, display_name, role, is_active, created_at)
       VALUES (:person, 100000091, 'TEST Admin', 'ADMIN', true, '2026-12-04T08:00:00Z')""",
    """INSERT INTO vehicles
         (id, plate, label, vehicle_class, equipment, countries, is_active, data_sources,
          created_at, updated_at)
       VALUES (:vehicle, 'XX-TS 991', 'TEST-91', 'VAN', '{}', '{DE}', true, '{}'::jsonb,
               '2026-12-04T08:00:00Z', '2026-12-04T08:00:00Z')""",
    """INSERT INTO tours
         (id, vehicle_id, status, source, created_by, confirmed_by, created_at, confirmed_at,
          updated_at)
       VALUES (:tour, :vehicle, 'AKTIV', 'DIALOG', :person, :person, '2026-12-04T08:00:00Z',
               '2026-12-04T08:00:00Z', '2026-12-04T08:00:00Z')""",
]
EXCLUSION = """INSERT INTO exclusions
     (id, offer_public_id_hash, scope, tour_id, created_by, created_at, expires_at)
   VALUES (gen_random_uuid(), 'h91', :scope, :tour_id, :person, '2026-12-04T08:00:00Z',
           '2026-12-04T23:00:00Z')"""
STAT = """INSERT INTO rejection_stats (id, day, vehicle_id, gap_type, reason, scope)
   VALUES (gen_random_uuid(), '2026-12-04', :vehicle, 'RUECKFAHRT', :reason, :scope)"""
PARAMS = {"person": PERSON, "vehicle": VEHICLE, "tour": TOUR}


@pytest.fixture
def engine(database_url: str) -> Iterator[sa.Engine]:
    engine = sa.create_engine(database_url)
    try:
        yield engine
    finally:
        engine.dispose()


def _delete(engine: sa.Engine) -> None:
    with engine.begin() as connection:
        for table in DELETE_ORDER:
            connection.execute(text(f"DELETE FROM {table}"))  # noqa: S608 - constants


@pytest.fixture
def at_head(alembic_config: Config, engine: sa.Engine, migrated: None) -> Iterator[None]:
    command.upgrade(alembic_config, "head")
    _delete(engine)
    with engine.begin() as connection:
        for statement in BASE:
            connection.execute(text(statement), PARAMS)
    try:
        yield
    finally:
        command.upgrade(alembic_config, "head")
        _delete(engine)


def _revision(engine: sa.Engine) -> str | None:
    with engine.connect() as connection:
        return MigrationContext.configure(connection).get_current_revision()


def _tables(engine: sa.Engine) -> set[str]:
    with engine.connect() as connection:
        return set(sa.inspect(connection).get_table_names())


def test_both_tables_exist_with_their_rules(engine: sa.Engine, at_head: None) -> None:
    assert {"exclusions", "rejection_stats"} <= _tables(engine)
    with engine.begin() as connection:
        connection.execute(text(EXCLUSION), {**PARAMS, "scope": "TOUR", "tour_id": TOUR})
        connection.execute(text(EXCLUSION), {**PARAMS, "scope": "ALLE", "tour_id": None})
        connection.execute(text(STAT), {**PARAMS, "reason": "PREIS", "scope": "KEIN_AUSSCHLUSS"})
        for statement, values in (
            (EXCLUSION, {"scope": "TOUR", "tour_id": None}),  # a tour exclusion names its tour
            (EXCLUSION, {"scope": "ALLE", "tour_id": TOUR}),  # one for all names none
            (EXCLUSION, {"scope": "FAHRZEUG", "tour_id": None}),
            (STAT, {"reason": "LAUNE", "scope": "TOUR"}),
            (STAT, {"reason": "OHNE", "scope": "NEIN"}),
        ):
            with pytest.raises(sa.exc.IntegrityError), connection.begin_nested():
                connection.execute(text(statement), {**PARAMS, **values})


def test_the_statistics_have_no_offer_column(engine: sa.Engine, at_head: None) -> None:
    """DATA_MODEL 3.17: no offer content and no offer id, kept without limit."""
    with engine.connect() as connection:
        columns = {
            column["name"] for column in sa.inspect(connection).get_columns("rejection_stats")
        }
    assert columns == {"id", "day", "vehicle_id", "gap_type", "reason", "scope"}


@pytest.mark.parametrize(
    ("label", "statement", "values"),
    [
        ("exclusions", EXCLUSION, {"scope": "ALLE", "tour_id": None}),
        ("rejection statistics", STAT, {"reason": "OHNE", "scope": "KEIN_AUSSCHLUSS"}),
    ],
)
def test_downgrade_refuses_while_rows_exist(
    alembic_config: Config,
    engine: sa.Engine,
    at_head: None,
    label: str,
    statement: str,
    values: dict[str, object],
) -> None:
    with engine.begin() as connection:
        connection.execute(text(statement), {**PARAMS, **values})

    with pytest.raises(RuntimeError, match=f"1 {label}"):
        command.downgrade(alembic_config, BEFORE)

    assert _revision(engine) == HEAD
    assert {"exclusions", "rejection_stats"} <= _tables(engine)


def test_up_and_down_without_rows(alembic_config: Config, engine: sa.Engine, at_head: None) -> None:
    command.downgrade(alembic_config, BEFORE)

    assert _revision(engine) == BEFORE
    assert not {"exclusions", "rejection_stats"} & _tables(engine)
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM tours")) == 1
    command.upgrade(alembic_config, "head")
    assert _revision(engine) == HEAD
