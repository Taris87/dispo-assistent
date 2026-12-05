"""Migration 0008 (WP 2.5): return choice, status ZURUECKGEZOGEN, actions ZURUECKZIEHEN and
RUECKFAHRT_WAEHLEN. Additions only; the downgrade refuses while data exists that the old schema
cannot hold and never deletes or rewrites it (J69)."""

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
BEFORE = "0007_web_accounts"
PERSON = uuid.UUID("00000000-0000-7000-8000-000000000081")
VEHICLE = uuid.UUID("00000000-0000-7000-8000-000000000082")
TOUR = uuid.UUID("00000000-0000-7000-8000-000000000083")
GAP = uuid.UUID("00000000-0000-7000-8000-000000000084")
OFFER = uuid.UUID("00000000-0000-7000-8000-000000000085")
DELETE_ORDER = (
    "admin_actions",
    "candidates",
    "offers",
    "gaps",
    "tours",
    "permissions",
    "vehicles",
    "persons",
)
BASE = [
    """INSERT INTO persons (id, telegram_user_id, display_name, role, is_active, created_at)
       VALUES (:person, 100000081, 'TEST Admin', 'ADMIN', true, '2026-12-04T08:00:00Z')""",
    """INSERT INTO vehicles
         (id, plate, label, vehicle_class, equipment, countries, is_active, data_sources,
          created_at, updated_at)
       VALUES (:vehicle, 'XX-TS 981', 'TEST-81', 'VAN', '{}', '{DE}', true, '{}'::jsonb,
               '2026-12-04T08:00:00Z', '2026-12-04T08:00:00Z')""",
    """INSERT INTO tours
         (id, vehicle_id, status, source, created_by, confirmed_by, created_at, confirmed_at,
          updated_at)
       VALUES (:tour, :vehicle, 'AKTIV', 'DIALOG', :person, :person, '2026-12-04T08:00:00Z',
               '2026-12-04T08:00:00Z', '2026-12-04T08:00:00Z')""",
    """INSERT INTO gaps
         (id, tour_id, vehicle_id, gap_type, status, start_location, end_location, start_point,
          end_point, created_at)
       VALUES (:gap, :tour, :vehicle, 'RUECKFAHRT', 'ERSETZT',
               '{"country": "DE", "postal_code": "50667", "city": "Köln"}'::jsonb,
               '{"country": "DE", "postal_code": "20095", "city": "Hamburg"}'::jsonb,
               ST_SetSRID(ST_MakePoint(6.95, 50.94), 4326),
               ST_SetSRID(ST_MakePoint(9.99, 53.55), 4326), '2026-12-04T08:00:00Z')""",
    """INSERT INTO offers
         (id, source, public_id_hash, content_hash, required_body_types, required_equipment,
          data_quality, first_seen_at, last_seen_at, retention_until, normalizer_version)
       VALUES (:offer, 'mock', 'h81', 'c81', '{}', '{}', '[]'::jsonb, '2026-12-04T08:00:00Z',
               '2026-12-04T08:00:00Z', '2026-12-05T23:00:00Z', 'test')""",
]
BLOCKING = {
    "tours with a return choice": "UPDATE tours SET return_choice = 'KEIN_AUFTRAG'",
    "withdrawn candidates": """INSERT INTO candidates
         (id, offer_id, gap_id, vehicle_id, status, outcome, reason_codes, settings_version,
          offer_content_hash, evaluated_at, engine_version)
       VALUES (gen_random_uuid(), :offer, :gap, :vehicle, 'ZURUECKGEZOGEN', 'TREFFER',
               '[]'::jsonb, 1, 'c81', '2026-12-04T08:00:00Z', 'test')""",
    "admin actions ZURUECKZIEHEN or RUECKFAHRT_WAEHLEN": """INSERT INTO admin_actions
         (id, callback_id, source, person_id, action, payload, result, received_at)
       VALUES (gen_random_uuid(), 'web:x81', 'WEB', :person, 'RUECKFAHRT_WAEHLEN', '{}'::jsonb,
               'APPLIED', '2026-12-04T08:00:00Z')""",
}
PARAMS = {"person": PERSON, "vehicle": VEHICLE, "tour": TOUR, "gap": GAP, "offer": OFFER}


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
    try:
        yield
    finally:
        command.upgrade(alembic_config, "head")
        _delete(engine)


def _revision(engine: sa.Engine) -> str | None:
    with engine.connect() as connection:
        return MigrationContext.configure(connection).get_current_revision()


def _write(engine: sa.Engine, statements: list[str]) -> None:
    with engine.begin() as connection:
        for statement in statements:
            connection.execute(text(statement), PARAMS)


@pytest.mark.parametrize("case", sorted(BLOCKING))
def test_downgrade_refuses_what_the_old_schema_cannot_hold(
    alembic_config: Config, engine: sa.Engine, at_head: None, case: str
) -> None:
    _write(engine, [*BASE, BLOCKING[case]])

    with pytest.raises(RuntimeError, match=case):
        command.downgrade(alembic_config, BEFORE)

    assert _revision(engine) == HEAD
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM tours")) == 1


def test_up_and_down_with_stage_two_data(
    alembic_config: Config, engine: sa.Engine, at_head: None
) -> None:
    _write(engine, BASE)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO permissions (role, action, allowed, changed_by, changed_at) VALUES "
                "('ADMIN', 'ZURUECKZIEHEN', true, NULL, '2026-12-04T08:00:00Z')"
            )
        )

    command.downgrade(alembic_config, BEFORE)

    assert _revision(engine) == BEFORE
    with engine.connect() as connection:
        columns = connection.scalars(
            text("SELECT column_name FROM information_schema.columns WHERE table_name = 'tours'")
        ).all()
        assert "return_choice" not in columns
        assert connection.scalar(text("SELECT count(*) FROM tours")) == 1
        assert connection.scalar(text("SELECT count(*) FROM permissions")) == 0
    command.upgrade(alembic_config, "head")
    with engine.begin() as connection:
        connection.execute(text("UPDATE tours SET return_choice = 'EIN_AUFTRAG'"))
        with pytest.raises(sa.exc.IntegrityError), connection.begin_nested():
            connection.execute(text("UPDATE tours SET return_choice = 'ALLES'"))
