"""Migration 0011 (WP 2.8): admin actions KONTO_ANLEGEN, KONTO_DEAKTIVIEREN and
PASSWORT_ZURUECKSETZEN. Additions only; the downgrade refuses while an admin action uses one of
them and never deletes or rewrites such a row (J69)."""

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
BEFORE = "0010_tour_control"
NEW_ACTIONS = ("KONTO_ANLEGEN", "KONTO_DEAKTIVIEREN", "PASSWORT_ZURUECKSETZEN")
PERSON = uuid.UUID("00000000-0000-7000-8000-000000000111")
DELETE_ORDER = ("admin_actions", "permissions", "persons")
PERSON_ROW = """INSERT INTO persons
     (id, telegram_user_id, display_name, role, is_active, created_at)
   VALUES (:person, 100000111, 'TEST Admin', 'ADMIN', true, '2026-12-04T08:00:00Z')"""
ACTION = """INSERT INTO admin_actions
     (id, callback_id, source, person_id, action, payload, result, received_at)
   VALUES (gen_random_uuid(), :key, 'WEB', :person, :action, '{}'::jsonb, 'APPLIED',
           '2026-12-04T08:00:00Z')"""
RIGHT = """INSERT INTO permissions (role, action, allowed, changed_by, changed_at)
   VALUES ('ADMIN', :action, true, NULL, '2026-12-04T08:00:00Z')"""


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
        connection.execute(text(PERSON_ROW), {"person": PERSON})
    try:
        yield
    finally:
        command.upgrade(alembic_config, "head")
        _delete(engine)


def _revision(engine: sa.Engine) -> str | None:
    with engine.connect() as connection:
        return MigrationContext.configure(connection).get_current_revision()


def _count(engine: sa.Engine, query: str) -> int:
    with engine.connect() as connection:
        return int(connection.scalar(text(query)) or 0)


def test_the_new_actions_are_allowed_and_unknown_ones_are_not(
    engine: sa.Engine, at_head: None
) -> None:
    with engine.begin() as connection:
        for number, action in enumerate(NEW_ACTIONS):
            connection.execute(text(RIGHT), {"action": action})
            connection.execute(
                text(ACTION), {"key": f"web:k{number}", "person": PERSON, "action": action}
            )
        for statement, values in (
            (RIGHT, {"action": "KONTO_LOESCHEN"}),
            (ACTION, {"key": "web:k9", "person": PERSON, "action": "KONTO_LOESCHEN"}),
        ):
            with pytest.raises(sa.exc.IntegrityError), connection.begin_nested():
                connection.execute(text(statement), values)

    assert _count(engine, "SELECT count(*) FROM admin_actions") == len(NEW_ACTIONS)


@pytest.mark.parametrize("action", NEW_ACTIONS)
def test_downgrade_refuses_while_a_new_action_was_used(
    alembic_config: Config, engine: sa.Engine, at_head: None, action: str
) -> None:
    with engine.begin() as connection:
        connection.execute(text(ACTION), {"key": "web:k1", "person": PERSON, "action": action})

    with pytest.raises(RuntimeError, match="1 admin actions on accounts"):
        command.downgrade(alembic_config, BEFORE)

    assert _revision(engine) == HEAD
    query = f"SELECT count(*) FROM admin_actions WHERE action = '{action}'"  # noqa: S608
    assert _count(engine, query) == 1


def test_up_and_down_removes_only_the_permission_rows(
    alembic_config: Config, engine: sa.Engine, at_head: None
) -> None:
    with engine.begin() as connection:
        for action in (*NEW_ACTIONS, "EINSTELLUNG_AENDERN"):
            connection.execute(text(RIGHT), {"action": action})
        connection.execute(
            text(ACTION), {"key": "web:k2", "person": PERSON, "action": "EINSTELLUNG_AENDERN"}
        )

    command.downgrade(alembic_config, BEFORE)

    assert _revision(engine) == BEFORE
    assert _count(engine, "SELECT count(*) FROM permissions") == 1  # EINSTELLUNG_AENDERN stays
    assert _count(engine, "SELECT count(*) FROM admin_actions") == 1
    with engine.begin() as connection, pytest.raises(sa.exc.IntegrityError):
        connection.execute(text(RIGHT), {"action": "KONTO_ANLEGEN"})
    command.upgrade(alembic_config, "head")
    assert _revision(engine) == HEAD
