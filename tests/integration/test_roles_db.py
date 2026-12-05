"""Database roles (DATA_MODEL 8): app cannot change audit_events, ro only reads."""

import os
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import create_async_engine

APP_PASSWORD = os.environ.get("DISPO_ASSISTENT_APP_PASSWORD")
RO_PASSWORD = os.environ.get("DISPO_ASSISTENT_RO_PASSWORD")

needs_role_passwords = pytest.mark.skipif(
    not (APP_PASSWORD and RO_PASSWORD), reason="role passwords not set"
)


def role_url(database_url: str, role: str, password: str) -> str:
    return make_url(database_url).set(username=role, password=password).render_as_string(False)


@needs_role_passwords
async def test_app_role_can_insert_but_not_update_or_delete_audit_events(
    database_url: str, migrated: None
) -> None:
    assert APP_PASSWORD is not None
    engine = create_async_engine(role_url(database_url, "dispo_assistent_app", APP_PASSWORD))
    event_id = uuid.uuid4()
    try:
        async with engine.connect() as connection:
            await connection.execute(
                text(
                    "INSERT INTO audit_events (id, occurred_at, event_type, actor_type, details) "
                    "VALUES (:id, now(), 'SETTING_CHANGED', 'SYSTEM', '{}'::jsonb)"
                ),
                {"id": event_id},
            )
            found = await connection.scalar(
                text("SELECT count(*) FROM audit_events WHERE id = :id"), {"id": event_id}
            )
            assert found == 1

            with pytest.raises(ProgrammingError, match="permission denied"):
                async with connection.begin_nested():
                    await connection.execute(
                        text(
                            "UPDATE audit_events SET details = '{\"x\": 1}'::jsonb WHERE id = :id"
                        ),
                        {"id": event_id},
                    )
            with pytest.raises(ProgrammingError, match="permission denied"):
                async with connection.begin_nested():
                    await connection.execute(
                        text("DELETE FROM audit_events WHERE id = :id"), {"id": event_id}
                    )
            await connection.rollback()
    finally:
        await engine.dispose()


@needs_role_passwords
async def test_app_role_has_dml_on_ordinary_tables(database_url: str, migrated: None) -> None:
    assert APP_PASSWORD is not None
    engine = create_async_engine(role_url(database_url, "dispo_assistent_app", APP_PASSWORD))
    try:
        async with engine.connect() as connection:
            await connection.execute(
                text(
                    "INSERT INTO jobs (id, job_type, due_at, payload, status, attempts) "
                    "VALUES (:id, 'CACHE', now(), '{}'::jsonb, 'OFFEN', 0)"
                ),
                {"id": uuid.uuid4()},
            )
            await connection.execute(text("DELETE FROM jobs WHERE job_type = 'CACHE'"))
            await connection.rollback()
    finally:
        await engine.dispose()


@needs_role_passwords
async def test_ro_role_can_only_read(database_url: str, migrated: None) -> None:
    assert RO_PASSWORD is not None
    engine = create_async_engine(role_url(database_url, "dispo_assistent_ro", RO_PASSWORD))
    try:
        async with engine.connect() as connection:
            assert await connection.scalar(text("SELECT count(*) FROM vehicles")) is not None
            with pytest.raises(ProgrammingError, match="permission denied"):
                async with connection.begin_nested():
                    await connection.execute(
                        text(
                            "INSERT INTO jobs (id, job_type, due_at, payload, status, attempts) "
                            "VALUES (:id, 'CACHE', now(), '{}'::jsonb, 'OFFEN', 0)"
                        ),
                        {"id": uuid.uuid4()},
                    )
            await connection.rollback()
    finally:
        await engine.dispose()
