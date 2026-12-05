"""Internal endpoints `/health` and `/ready` (ARCHITECTURE 3.1 and 16, SECURITY 4.2)."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from dispo_assistent import __version__
from dispo_assistent.core.logging import get_logger
from dispo_assistent.db.readiness import ReadinessProbe, ReadinessReport
from dispo_assistent.worker.loop import WorkerHeartbeat

__all__ = ["ReadinessReport", "router"]

router = APIRouter()
log = get_logger("dispo_assistent.api")


@router.get("/health")
async def health(request: Request) -> dict[str, str]:
    """The process is alive: version and environment, nothing else."""
    return {
        "status": "ok",
        "version": __version__,
        "environment": request.app.state.settings.app_env,
    }


def worker_status(request: Request) -> str:
    """`disabled`, `starting` (no pass finished yet), `ok`, or `stale` (last pass too old)."""
    heartbeat: WorkerHeartbeat | None = getattr(request.app.state, "worker_heartbeat", None)
    if heartbeat is None:
        return "disabled"
    if heartbeat.last_pass_at is None:
        return "starting"
    clock = getattr(request.app.state, "clock", None)
    now = clock.now() if clock is not None else datetime.now(UTC)
    age = (now - heartbeat.last_pass_at).total_seconds()
    return "ok" if age <= request.app.state.settings.worker_stale_seconds else "stale"


@router.get("/ready")
async def ready(request: Request) -> JSONResponse:
    """Database reachable, migrated to head and the worker passing in time (if enabled): 200,
    otherwise 503 with the reasons."""
    probe: ReadinessProbe = request.app.state.readiness_probe
    try:
        report = await probe()
    except Exception:  # any probe failure means "not ready", never a 500
        log.exception("readiness probe failed")
        report = ReadinessReport(database_ok=False, current_revision=None, head_revision=None)
    worker = worker_status(request)
    body: dict[str, str | None] = report.as_dict()
    body["worker"] = worker
    is_ready = report.ready and worker in {"ok", "disabled"}
    body["status"] = "ready" if is_ready else "not_ready"
    return JSONResponse(body, status_code=200 if is_ready else 503)
