"""First-start data: setting start values and the permission table (ARCHITECTURE 15, DATA_MODEL 3).

Runs after `alembic upgrade head` (compose service `migrate`):
`python -m dispo_assistent.bootstrap`.
Idempotent: keys and role x action pairs that already exist are left untouched, so the file
`config/defaults.yaml` is never read into a database that already has values.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent import registry  # noqa: F401 - loads every model, so all FK targets resolve
from dispo_assistent.core.clock import Clock, SystemClock
from dispo_assistent.core.config import Settings
from dispo_assistent.core.logging import configure_logging, get_logger
from dispo_assistent.core.runtime import run_async
from dispo_assistent.db.engine import create_engine
from dispo_assistent.db.session import session_factory
from dispo_assistent.persons.permissions import seed_permissions
from dispo_assistent.settings.defaults import DEFAULT_DEFAULTS_PATH, load_defaults
from dispo_assistent.settings.service import SettingsService


@dataclass(frozen=True)
class BootstrapReport:
    settings_seeded: list[str]
    permissions_seeded: int


async def bootstrap(
    session: AsyncSession, *, clock: Clock, defaults_path: Path = DEFAULT_DEFAULTS_PATH
) -> BootstrapReport:
    """Seed missing start values and permission rows inside the given session (no commit)."""
    defaults = load_defaults(defaults_path)
    settings_seeded = await SettingsService(session, clock).seed_defaults(defaults)
    permissions_seeded = await seed_permissions(session, clock)
    return BootstrapReport(settings_seeded=settings_seeded, permissions_seeded=permissions_seeded)


async def run() -> BootstrapReport:
    settings = Settings()
    configure_logging(settings.log_level)
    log = get_logger("dispo_assistent.bootstrap")
    engine = create_engine(settings)
    try:
        async with session_factory(engine)() as session:
            report = await bootstrap(session, clock=SystemClock())
            await session.commit()
    finally:
        await engine.dispose()
    log.info(
        "bootstrap finished",
        settings_seeded=report.settings_seeded,
        permissions_seeded=report.permissions_seeded,
    )
    return report


def main() -> None:
    run_async(run())


if __name__ == "__main__":
    main()
