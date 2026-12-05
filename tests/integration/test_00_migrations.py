"""The first migration: upgrade and downgrade run, PostGIS exists, schema equals the models."""

from pprint import pformat

import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import inspect, text

from dispo_assistent.registry import metadata

EXPECTED_TABLES = {
    "postal_codes",
    "persons",
    "web_users",
    "web_sessions",
    "vehicles",
    "permissions",
    "settings",
    "tours",
    "tour_stops",
    "gaps",
    "search_runs",
    "offers",
    "offer_raw_payloads",
    "candidates",
    "notifications",
    "admin_actions",
    "route_cache",
    "jobs",
    "audit_events",
}


def table_names(database_url: str) -> set[str]:
    engine = sa.create_engine(database_url)
    try:
        return set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_upgrade_downgrade_upgrade_round_trip(alembic_config: Config, database_url: str) -> None:
    command.upgrade(alembic_config, "head")
    assert table_names(database_url) >= EXPECTED_TABLES

    command.downgrade(alembic_config, "base")
    remaining = table_names(database_url)
    assert not (EXPECTED_TABLES & remaining), remaining

    command.upgrade(alembic_config, "head")
    assert table_names(database_url) >= EXPECTED_TABLES


def test_postgis_and_sequence_exist(
    alembic_config: Config, database_url: str, migrated: None
) -> None:
    engine = sa.create_engine(database_url)
    try:
        with engine.connect() as connection:
            extensions = set(connection.scalars(text("SELECT extname FROM pg_extension")).all())
            sequences = set(
                connection.scalars(
                    text("SELECT sequencename FROM pg_sequences WHERE schemaname = 'public'")
                ).all()
            )
    finally:
        engine.dispose()
    assert "postgis" in extensions
    assert "settings_version_seq" in sequences


def _include_object(
    obj: object, name: str | None, type_: str, reflected: bool, compare_to: object
) -> bool:
    # Tables and indexes that exist only in the database (PostGIS, alembic_version) are not ours.
    if reflected and compare_to is None:
        return False
    # Expression indexes are compared textually by Alembic and render differently per server.
    return name != "ix_postal_codes_region"


def test_migrated_schema_matches_the_models(database_url: str, migrated: None) -> None:
    engine = sa.create_engine(database_url)
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(
                connection,
                opts={"compare_type": True, "include_object": _include_object},
            )
            differences = compare_metadata(context, metadata)
    finally:
        engine.dispose()
    assert differences == [], pformat(differences)
