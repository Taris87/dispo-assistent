"""Internal API: /health and /ready (ARCHITECTURE 3.1, 16; SECURITY 4.2)."""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import dispo_assistent
from dispo_assistent.api.health import ReadinessReport
from dispo_assistent.core.clock import FixedClock
from dispo_assistent.main import create_app
from dispo_assistent.worker.loop import WorkerHeartbeat


def app_with_report(
    settings_factory: Callable[..., Any], report: ReadinessReport | Exception
) -> FastAPI:
    app = create_app(settings=settings_factory())

    async def probe() -> ReadinessReport:
        if isinstance(report, Exception):
            raise report
        return report

    app.state.readiness_probe = probe
    return app


def test_health_reports_version_and_environment(settings_factory: Callable[..., Any]) -> None:
    client = TestClient(create_app(settings=settings_factory()))
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "version": dispo_assistent.__version__,
        "environment": "test",
    }


def test_ready_is_200_when_database_ok_and_migration_current(
    settings_factory: Callable[..., Any],
) -> None:
    report = ReadinessReport(database_ok=True, current_revision="abc1", head_revision="abc1")
    response = TestClient(app_with_report(settings_factory, report)).get("/ready")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "database": "ok",
        "migration": "current",
        "current_revision": "abc1",
        "head_revision": "abc1",
        "worker": "disabled",
    }


def test_ready_without_any_migration_counts_as_current(
    settings_factory: Callable[..., Any],
) -> None:
    report = ReadinessReport(database_ok=True, current_revision=None, head_revision=None)
    response = TestClient(app_with_report(settings_factory, report)).get("/ready")
    assert response.status_code == 200
    assert response.json()["migration"] == "current"


def test_ready_is_503_when_database_unreachable(settings_factory: Callable[..., Any]) -> None:
    report = ReadinessReport(database_ok=False, current_revision=None, head_revision="abc1")
    response = TestClient(app_with_report(settings_factory, report)).get("/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "not_ready"
    assert body["database"] == "unreachable"


def test_ready_is_503_when_migration_is_behind(settings_factory: Callable[..., Any]) -> None:
    for current in (None, "old1"):
        report = ReadinessReport(database_ok=True, current_revision=current, head_revision="new1")
        response = TestClient(app_with_report(settings_factory, report)).get("/ready")
        assert response.status_code == 503, current
        body = response.json()
        assert body["status"] == "not_ready"
        assert body["migration"] == "behind"
        assert body["head_revision"] == "new1"


def test_ready_is_503_when_the_probe_itself_fails(settings_factory: Callable[..., Any]) -> None:
    response = TestClient(app_with_report(settings_factory, RuntimeError("boom"))).get("/ready")
    assert response.status_code == 503
    assert response.json()["database"] == "unreachable"


def test_no_api_docs_are_exposed(settings_factory: Callable[..., Any]) -> None:
    client = TestClient(create_app(settings=settings_factory()))
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404, path


@pytest.mark.parametrize(
    ("last_pass", "expected", "status_code"),
    [
        (None, "starting", 503),
        (datetime(2026, 12, 7, 8, 55, tzinfo=UTC), "ok", 200),
        (datetime(2026, 12, 7, 8, 49, 59, tzinfo=UTC), "stale", 503),
    ],
)
def test_ready_reports_the_worker(
    settings_factory: Callable[..., Any],
    last_pass: datetime | None,
    expected: str,
    status_code: int,
) -> None:
    report = ReadinessReport(database_ok=True, current_revision="abc1", head_revision="abc1")
    app = app_with_report(settings_factory, report)
    app.state.clock = FixedClock(datetime(2026, 12, 7, 9, 0, tzinfo=UTC))
    heartbeat = WorkerHeartbeat()
    if last_pass is not None:
        heartbeat.beat(last_pass)
    app.state.worker_heartbeat = heartbeat
    response = TestClient(app).get("/ready")
    assert response.status_code == status_code
    assert response.json()["worker"] == expected
    assert response.json()["status"] == ("ready" if status_code == 200 else "not_ready")


def test_ready_without_a_clock_uses_the_system_time(settings_factory: Callable[..., Any]) -> None:
    report = ReadinessReport(database_ok=True, current_revision="abc1", head_revision="abc1")
    app = app_with_report(settings_factory, report)
    heartbeat = WorkerHeartbeat()
    heartbeat.beat(datetime.now(UTC))
    app.state.worker_heartbeat = heartbeat
    assert TestClient(app).get("/ready").json()["worker"] == "ok"
