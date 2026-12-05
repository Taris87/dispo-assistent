"""/ready against a real PostgreSQL (TEST_DATABASE_URL, e.g. the CI service container)."""

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from dispo_assistent.db.migrations import head_revision
from dispo_assistent.main import create_app

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
needs_database = pytest.mark.skipif(not TEST_DATABASE_URL, reason="TEST_DATABASE_URL not set")


@needs_database
def test_ready_is_200_against_a_migrated_database(settings_factory: Callable[..., Any]) -> None:
    assert TEST_DATABASE_URL is not None
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", TEST_DATABASE_URL)
    command.upgrade(config, "head")

    app = create_app(settings=settings_factory(database_url=TEST_DATABASE_URL))
    with TestClient(app) as client:
        response = client.get("/ready")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["database"] == "ok"
    assert body["migration"] == "current"
    assert body["head_revision"] == head_revision(ROOT / "alembic.ini")


def test_ready_is_503_when_nothing_listens_on_the_database_port(
    settings_factory: Callable[..., Any],
) -> None:
    unreachable = "postgresql+psycopg://u:p@127.0.0.1:1/dispo_assistent"
    app = create_app(settings=settings_factory(database_url=unreachable))
    with TestClient(app) as client:
        response = client.get("/ready")
    assert response.status_code == 503
    assert response.json()["database"] == "unreachable"
