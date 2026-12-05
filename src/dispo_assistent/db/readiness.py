"""Readiness of the database for `/ready`: reachable and migrated to head (ARCHITECTURE 16)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncEngine

from dispo_assistent.db.engine import database_reachable
from dispo_assistent.db.migrations import DEFAULT_ALEMBIC_INI, current_revision, head_revision


@dataclass(frozen=True)
class ReadinessReport:
    database_ok: bool
    current_revision: str | None
    head_revision: str | None

    @property
    def migration_current(self) -> bool:
        return self.current_revision == self.head_revision

    @property
    def ready(self) -> bool:
        return self.database_ok and self.migration_current

    def as_dict(self) -> dict[str, str | None]:
        if not self.database_ok:
            migration = "unknown"
        elif self.migration_current:
            migration = "current"
        else:
            migration = "behind"
        return {
            "status": "ready" if self.ready else "not_ready",
            "database": "ok" if self.database_ok else "unreachable",
            "migration": migration,
            "current_revision": self.current_revision,
            "head_revision": self.head_revision,
        }


ReadinessProbe = Callable[[], Awaitable[ReadinessReport]]


class DatabaseReadinessProbe:
    """Checks the real database; used by the app, replaced by a fake in unit tests."""

    def __init__(self, engine: AsyncEngine, alembic_ini: Path = DEFAULT_ALEMBIC_INI) -> None:
        self._engine = engine
        self._alembic_ini = alembic_ini

    async def __call__(self) -> ReadinessReport:
        head = head_revision(self._alembic_ini)
        if not await database_reachable(self._engine):
            return ReadinessReport(database_ok=False, current_revision=None, head_revision=head)
        current = await current_revision(self._engine)
        return ReadinessReport(database_ok=True, current_revision=current, head_revision=head)
