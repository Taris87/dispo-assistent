"""Alembic environment: synchronous psycopg engine, URL from the environment or a caller override.

The migrate role connects with MIGRATE_DATABASE_URL (falls back to DATABASE_URL). Logging goes
through the application's JSON pipeline so migration output has the same shape and secret
filter as every other log line.
"""

from __future__ import annotations

from alembic import context
from sqlalchemy import create_engine, pool

from dispo_assistent.core.config import Settings
from dispo_assistent.core.logging import configure_logging
from dispo_assistent.registry import metadata

config = context.config
target_metadata = metadata


def database_url() -> str:
    """`sqlalchemy.url` when a caller set it (tests, tooling), else the migrate URL."""
    configured = config.get_main_option("sqlalchemy.url")
    if configured:
        return configured
    settings = Settings()
    secret = settings.migrate_database_url or settings.database_url
    return secret.get_secret_value()


def run_migrations_offline() -> None:
    """Emit SQL to stdout without a database connection (`alembic upgrade head --sql`)."""
    context.configure(
        url=database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(database_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


configure_logging("INFO")

if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
