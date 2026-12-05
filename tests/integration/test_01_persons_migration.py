"""Migrations 0006 (telegram_users -> persons, J61) and 0007 (web accounts) with existing data.

A stage-1 stock is written at revision 0005, lifted to head, checked row by row, taken back to
0005 and compared with the stock before: content, columns, constraints and grants must be equal.
The downgrade refuses to run when data exists that the old schema cannot hold; it never deletes
or rewrites that data (approved by the project lead on 03.12.2026).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import text

BEFORE_PERSONS = "0005_candidate_approach_time"
HEAD = "0011_account_actions"

ADMIN_ID = uuid.UUID("00000000-0000-7000-8000-000000000001")
MEMBER_ID = uuid.UUID("00000000-0000-7000-8000-000000000002")
VEHICLE_ID = uuid.UUID("00000000-0000-7000-8000-000000000010")
TOUR_ID = uuid.UUID("00000000-0000-7000-8000-000000000020")
GAP_ID = uuid.UUID("00000000-0000-7000-8000-000000000030")
SETTING_ID = uuid.UUID("00000000-0000-7000-8000-000000000040")
ACTION_ADMIN_ID = uuid.UUID("00000000-0000-7000-8000-000000000050")
ACTION_STRANGER_ID = uuid.UUID("00000000-0000-7000-8000-000000000051")
AUDIT_ID = uuid.UUID("00000000-0000-7000-8000-000000000060")
ADMIN_TELEGRAM_ID = 700000001
MEMBER_TELEGRAM_ID = 700000002
STRANGER_TELEGRAM_ID = 799999999

# Tables the stock touches; `telegram_users` is `persons` between the two revisions.
STOCK_TABLES = (
    "telegram_users",
    "vehicles",
    "permissions",
    "settings",
    "tours",
    "gaps",
    "admin_actions",
    "audit_events",
)
ORDER_BY = {"permissions": "role, action"}
DELETE_ORDER = (
    "web_sessions",
    "web_users",
    "audit_events",
    "admin_actions",
    "gaps",
    "tours",
    "settings",
    "permissions",
    "vehicles",
    "persons",
)

STOCK = [
    """INSERT INTO telegram_users
         (id, telegram_user_id, display_name, role, is_active, created_at, deactivated_at)
       VALUES
         (:admin, :admin_tg, 'Admin TEST', 'ADMIN', true, '2026-12-01T08:00:00Z', NULL),
         (:member, :member_tg, 'Mitglied TEST', 'MITGLIED', false, '2026-12-01T08:05:00Z',
          '2026-12-02T10:00:00Z')""",
    """INSERT INTO vehicles
         (id, plate, label, vehicle_class, equipment, countries, is_active, data_sources,
          created_at, updated_at)
       VALUES (:vehicle, 'XX-TS 901', 'TEST-91', 'VAN', '{}', '{DE}', true, '{}'::jsonb,
               '2026-12-01T08:00:00Z', '2026-12-01T08:00:00Z')""",
    """INSERT INTO permissions (role, action, allowed, changed_by, changed_at)
       VALUES ('ADMIN', 'UEBERNEHMEN', true, NULL, '2026-12-01T08:00:00Z'),
              ('MITGLIED', 'UEBERNEHMEN', false, :admin, '2026-12-01T09:00:00Z')""",
    """INSERT INTO settings (id, key, scope, scope_id, value, valid_from, changed_by, comment)
       VALUES (:setting, 'search.horizon_days', 'GLOBAL', NULL, '7'::jsonb,
               '2026-12-01T09:00:00Z', :admin, 'Test')""",
    """INSERT INTO tours
         (id, vehicle_id, status, source, created_by, confirmed_by, created_at, confirmed_at,
          updated_at)
       VALUES (:tour, :vehicle, 'AKTIV', 'DIALOG', :admin, :admin, '2026-12-01T09:00:00Z',
               '2026-12-01T09:01:00Z', '2026-12-01T09:01:00Z')""",
    """INSERT INTO gaps
         (id, tour_id, vehicle_id, gap_type, status, start_location, end_location, start_point,
          end_point, requested_by, created_at, search_stopped_at, search_stopped_by)
       VALUES (:gap, :tour, :vehicle, 'RUECKFAHRT', 'OFFEN',
               '{"country": "DE", "postal_code": "50667", "city": "Köln"}'::jsonb,
               '{"country": "DE", "postal_code": "20095", "city": "Hamburg"}'::jsonb,
               ST_SetSRID(ST_MakePoint(6.95, 50.94), 4326),
               ST_SetSRID(ST_MakePoint(9.99, 53.55), 4326),
               :admin, '2026-12-01T09:02:00Z', '2026-12-01T12:00:00Z', :admin)""",
    """INSERT INTO admin_actions
         (id, callback_id, telegram_user_id, action, candidate_id, tour_id, vehicle_id, payload,
          result, received_at)
       VALUES
         (:action_admin, 'cb-1', :admin_tg, 'SUCHE_ABBRECHEN', NULL, :tour, :vehicle,
          '{"gap": "x"}'::jsonb, 'APPLIED', '2026-12-01T12:00:00Z'),
         (:action_stranger, 'cb-2', :stranger_tg, 'UEBERNEHMEN', NULL, NULL, NULL,
          '{}'::jsonb, 'DENIED', '2026-12-01T12:05:00Z')""",
    """INSERT INTO audit_events
         (id, occurred_at, event_type, actor_type, actor_id, tour_id, gap_id, details)
       VALUES (:audit, '2026-12-01T12:00:00Z', 'ACTION_APPLIED', 'ADMIN', :admin, :tour, :gap,
               '{"action": "SUCHE_ABBRECHEN"}'::jsonb)""",
]
STOCK_PARAMS = {
    "admin": ADMIN_ID,
    "member": MEMBER_ID,
    "vehicle": VEHICLE_ID,
    "tour": TOUR_ID,
    "gap": GAP_ID,
    "setting": SETTING_ID,
    "action_admin": ACTION_ADMIN_ID,
    "action_stranger": ACTION_STRANGER_ID,
    "audit": AUDIT_ID,
    "admin_tg": ADMIN_TELEGRAM_ID,
    "member_tg": MEMBER_TELEGRAM_ID,
    "stranger_tg": STRANGER_TELEGRAM_ID,
}


@pytest.fixture
def engine(database_url: str) -> Iterator[sa.Engine]:
    engine = sa.create_engine(database_url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def at_head(alembic_config: Config, engine: sa.Engine, migrated: None) -> Iterator[None]:
    """Start at head with empty stock tables and leave the database that way, whatever happens."""
    command.upgrade(alembic_config, "head")
    _delete_stock(engine)
    try:
        yield
    finally:
        command.upgrade(alembic_config, "head")
        _delete_stock(engine)


def _delete_stock(engine: sa.Engine) -> None:
    with engine.begin() as connection:
        for table in DELETE_ORDER:
            connection.execute(text(f"DELETE FROM {table}"))  # noqa: S608 - constants


def _revision(engine: sa.Engine) -> str | None:
    with engine.connect() as connection:
        return MigrationContext.configure(connection).get_current_revision()


def _rows(engine: sa.Engine, table: str) -> list[dict[str, Any]]:
    order = ORDER_BY.get(table, "id")
    with engine.connect() as connection:
        return list(
            connection.scalars(
                text(f"SELECT to_jsonb(t) FROM {table} t ORDER BY {order}")  # noqa: S608
            ).all()
        )


def _schema(engine: sa.Engine, tables: tuple[str, ...]) -> dict[str, list[tuple[Any, ...]]]:
    """Columns, constraints and grants of `tables`, comparable across a round trip."""
    with engine.connect() as connection:
        columns = connection.execute(
            text(
                "SELECT table_name, column_name, data_type, is_nullable, column_default "
                "FROM information_schema.columns WHERE table_schema = 'public' "
                "AND table_name = ANY(:tables) ORDER BY table_name, column_name"
            ),
            {"tables": list(tables)},
        ).all()
        constraints = connection.execute(
            text(
                "SELECT conrelid::regclass::text AS tbl, conname, pg_get_constraintdef(oid) "
                "FROM pg_constraint WHERE conrelid::regclass::text = ANY(:tables) "
                "ORDER BY tbl, conname"
            ),
            {"tables": list(tables)},
        ).all()
        grants = connection.execute(
            text(
                "SELECT table_name, grantee, privilege_type "
                "FROM information_schema.role_table_grants WHERE table_schema = 'public' "
                "AND table_name = ANY(:tables) ORDER BY table_name, grantee, privilege_type"
            ),
            {"tables": list(tables)},
        ).all()
    return {
        "columns": [tuple(row) for row in columns],
        "constraints": [tuple(row) for row in constraints],
        "grants": [tuple(row) for row in grants],
    }


def _write_stock(engine: sa.Engine) -> None:
    with engine.begin() as connection:
        for statement in STOCK:
            connection.execute(text(statement), STOCK_PARAMS)


def _tables(engine: sa.Engine) -> set[str]:
    return set(sa.inspect(engine).get_table_names())


def test_stage_one_stock_survives_upgrade_and_downgrade(
    alembic_config: Config, engine: sa.Engine, at_head: None
) -> None:
    command.downgrade(alembic_config, BEFORE_PERSONS)
    _write_stock(engine)
    rows_before = {table: _rows(engine, table) for table in STOCK_TABLES}
    schema_before = _schema(engine, STOCK_TABLES)

    command.upgrade(alembic_config, "head")

    tables = _tables(engine)
    assert "persons" in tables
    assert "telegram_users" not in tables
    # Same rows, same ids: every reference and every audit actor_id stays valid.
    assert _rows(engine, "persons") == rows_before["telegram_users"]
    with engine.connect() as connection:
        foreign_keys = connection.execute(
            text(
                "SELECT conrelid::regclass::text, conname FROM pg_constraint "
                "WHERE confrelid = 'persons'::regclass AND contype = 'f' ORDER BY 1, 2"
            )
        ).all()
        actions = {
            row.id: (row.source, row.person_id, row.telegram_user_id)
            for row in connection.execute(
                text("SELECT id, source, person_id, telegram_user_id FROM admin_actions")
            )
        }
        actor_ids = connection.scalars(
            text(
                "SELECT a.actor_id FROM audit_events a JOIN persons p ON p.id = a.actor_id "
                "WHERE a.id = :audit"
            ),
            {"audit": AUDIT_ID},
        ).all()
        tour = connection.execute(
            text("SELECT created_by, confirmed_by FROM tours WHERE id = :tour"), {"tour": TOUR_ID}
        ).one()
        gap = connection.execute(
            text("SELECT requested_by, search_stopped_by FROM gaps WHERE id = :gap"),
            {"gap": GAP_ID},
        ).one()
    assert [tuple(row) for row in foreign_keys] == [
        ("exclusions", "fk_exclusions_created_by_persons"),  # since 0009 (WP 2.6)
        ("gaps", "fk_gaps_requested_by_persons"),
        ("gaps", "fk_gaps_search_stopped_by_persons"),
        ("permissions", "fk_permissions_changed_by_persons"),
        ("settings", "fk_settings_changed_by_persons"),
        ("tours", "fk_tours_confirmed_by_persons"),
        ("tours", "fk_tours_created_by_persons"),
        ("web_users", "fk_web_users_created_by_persons"),
        ("web_users", "fk_web_users_person_id_persons"),
    ]
    assert actions == {
        ACTION_ADMIN_ID: ("TELEGRAM", ADMIN_ID, ADMIN_TELEGRAM_ID),
        ACTION_STRANGER_ID: ("TELEGRAM", None, STRANGER_TELEGRAM_ID),  # unknown sender
    }
    assert actor_ids == [ADMIN_ID]
    assert tuple(tour) == (ADMIN_ID, ADMIN_ID)
    assert tuple(gap) == (ADMIN_ID, ADMIN_ID)

    command.downgrade(alembic_config, BEFORE_PERSONS)

    assert "persons" not in _tables(engine)
    assert {table: _rows(engine, table) for table in STOCK_TABLES} == rows_before
    assert _schema(engine, STOCK_TABLES) == schema_before

    command.upgrade(alembic_config, "head")
    assert _rows(engine, "persons") == rows_before["telegram_users"]


def test_downgrade_drops_seeded_driver_permissions_that_allow_nothing(
    alembic_config: Config, engine: sa.Engine, at_head: None
) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO permissions (role, action, allowed, changed_by, changed_at) "
                "VALUES ('FAHRER', 'UEBERNEHMEN', false, NULL, now()), "
                "('ADMIN', 'UEBERNEHMEN', true, NULL, now())"
            )
        )

    command.downgrade(alembic_config, BEFORE_PERSONS)

    with engine.connect() as connection:
        roles = connection.scalars(text("SELECT role FROM permissions ORDER BY role")).all()
    assert roles == ["ADMIN"]  # a missing row means "not allowed", like the deleted one


BLOCKING_DATA = {
    "person without Telegram id": (
        (
            "INSERT INTO persons (id, telegram_user_id, display_name, role, is_active, created_at) "
            "VALUES (:id, NULL, 'Buchhaltung TEST', 'MITGLIED', true, now())"
        ),
        "without a Telegram user id",
    ),
    "person with role FAHRER": (
        (
            "INSERT INTO persons (id, telegram_user_id, display_name, role, is_active, created_at) "
            "VALUES (:id, 700000009, 'Fahrer TEST', 'FAHRER', true, now())"
        ),
        "role FAHRER",
    ),
    "permission granted to FAHRER": (
        (
            "INSERT INTO permissions (role, action, allowed, changed_by, changed_at) "
            "VALUES ('FAHRER', 'STATUS_ABRUFEN', true, NULL, now())"
        ),
        "role FAHRER",
    ),
    "admin action from the web": (
        (
            "INSERT INTO admin_actions (id, callback_id, source, telegram_user_id, person_id, "
            "action, payload, result, received_at) "
            "VALUES (:id, 'web-token-1', 'WEB', NULL, NULL, 'UEBERNEHMEN', '{}'::jsonb, "
            "'APPLIED', now())"
        ),
        "source WEB",
    ),
    "audit event of a web login": (
        (
            "INSERT INTO audit_events (id, occurred_at, event_type, actor_type, actor_id, details) "
            "VALUES (:id, now(), 'WEB_LOGIN', 'WEB', NULL, '{}'::jsonb)"
        ),
        "web audit events",
    ),
}


@pytest.mark.parametrize("case", sorted(BLOCKING_DATA))
def test_downgrade_refuses_data_the_old_schema_cannot_hold(
    alembic_config: Config, engine: sa.Engine, at_head: None, case: str
) -> None:
    statement, message = BLOCKING_DATA[case]
    with engine.begin() as connection:
        connection.execute(text(statement), {"id": uuid.uuid4()})
    schema_before = _schema(engine, ("persons", "permissions", "admin_actions", "audit_events"))

    with pytest.raises(RuntimeError, match=message):
        command.downgrade(alembic_config, BEFORE_PERSONS)

    # One transaction: nothing changed, the blocking row is still there.
    assert _revision(engine) == HEAD
    assert _schema(engine, ("persons", "permissions", "admin_actions", "audit_events")) == (
        schema_before
    )
    with engine.connect() as connection:
        remaining = sum(
            connection.scalar(text(f"SELECT count(*) FROM {table}"))  # noqa: S608
            for table in ("persons", "permissions", "admin_actions", "audit_events")
        )
    assert remaining == 1


def test_web_tables_are_hidden_from_the_read_only_role(engine: sa.Engine, at_head: None) -> None:
    with engine.connect() as connection:
        grants = connection.execute(
            text(
                "SELECT table_name, privilege_type FROM information_schema.role_table_grants "
                "WHERE grantee = 'dispo_assistent_ro' "
                "AND table_name IN ('web_users', 'web_sessions')"
            )
        ).all()
        app_grants = connection.scalars(
            text(
                "SELECT DISTINCT table_name FROM information_schema.role_table_grants "
                "WHERE grantee = 'dispo_assistent_app' AND privilege_type = 'DELETE' "
                "AND table_name IN ('web_users', 'web_sessions') ORDER BY 1"
            )
        ).all()
    assert grants == []  # password hashes and sessions are not for read-only access
    assert app_grants == ["web_sessions", "web_users"]
