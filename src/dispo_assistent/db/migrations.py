"""Migration state: the head revision in `migrations/` and the revision applied to a database."""

from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection
from sqlalchemy.ext.asyncio import AsyncEngine

DEFAULT_ALEMBIC_INI = Path("alembic.ini")


def head_revision(alembic_ini: Path = DEFAULT_ALEMBIC_INI) -> str | None:
    """Newest revision in the migration scripts; None while no revision exists."""
    script = ScriptDirectory.from_config(Config(str(alembic_ini)))
    return script.get_current_head()


def _current_revision_sync(connection: Connection) -> str | None:
    return MigrationContext.configure(connection).get_current_revision()


async def current_revision(engine: AsyncEngine) -> str | None:
    """Revision recorded in `alembic_version`; None if the table is missing or empty."""
    async with engine.connect() as connection:
        return await connection.run_sync(_current_revision_sync)
