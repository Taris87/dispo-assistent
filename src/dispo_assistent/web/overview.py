"""The start page "Übersicht" as the dashboard (WP 2.4; mockup "Uebersicht"; E1, J65,
J68; ARCHITECTURE 9, 24.2).

    GET /     tiles "Offene Angebote" and "Abdeckung", "Fahrzeuge heute", "Warten auf
              Entscheidung" with "Übernehme ich" and "Ablehnen", "Abdeckung je Fahrzeug";
              `?nachfrage=<id>` shows the question that waits after "Ablehnen" (J30, WP 2.6);
              below "Warten auf Entscheidung" a hint per tour with held-back hits and a link
              to "Mehr anzeigen" on the tour page (J79, WP 2.7)

"Annahmequote" (stage 3) and "Überschuss" (stage 5) stay hidden until their data exist. The
decisions use the form and endpoint of the offers page (`web.offers`), so a decision here acts
exactly like one there. The page needs one of the decision rights, a refusal is audited. Every
part loads on its own: if one fails, the page shows a note with a reload symbol there (J70).
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.settings.service import SettingsService
from dispo_assistent.web.common import SignedIn, clock, page
from dispo_assistent.web.offer_view import (
    OfferLine,
    coverage_ring,
    coverage_tile,
    offer_line,
    question,
    search_line,
    spark,
    vehicle_line,
)
from dispo_assistent.web.offers import (
    DENIED_TEXT,
    DENIED_TITLE,
    TOASTS,
    message,
    open_page,
    parse_id,
    part,
    tokens,
)
from dispo_assistent.worker import offer_views
from dispo_assistent.worker.offer_views import OfferRow, VehicleCoverage

WAITING_SHOWN = 6  # cards in "Warten auf Entscheidung"; the rest on the offers page

router = APIRouter()


@dataclass(frozen=True)
class Waiting:
    rows: tuple[OfferRow, ...]
    total: int
    new_today: int
    per_hour: tuple[int, ...]


@dataclass(frozen=True)
class Followup:
    """The rejected offer whose next question waits (J30)."""

    line: OfferLine
    question: str


@dataclass(frozen=True)
class CoverageData:
    target_days: int
    vehicles: list[VehicleCoverage]


@router.get("/", response_class=HTMLResponse)
async def overview(request: Request, principal: SignedIn) -> Response:
    rights = await open_page(request, principal)
    if rights is None:
        return message(request, principal, DENIED_TITLE, DENIED_TEXT, 403, back=False)
    now = clock(request).now()

    async def waiting(session: AsyncSession) -> Waiting:
        rows, total = await offer_views.waiting(session, limit=WAITING_SHOWN)
        return Waiting(
            rows=rows,
            total=total,
            new_today=await offer_views.new_today(session, clock(request)),
            per_hour=await offer_views.hits_per_hour(session, clock(request)),
        )

    async def covered(session: AsyncSession) -> CoverageData:
        target = (
            await SettingsService(session, clock(request)).require("planning.target_days")
        ).value
        return CoverageData(
            target_days=target,
            vehicles=await offer_views.coverage_by_vehicle(session, clock(request)),
        )

    async def today(session: AsyncSession) -> list[offer_views.VehicleToday]:
        return await offer_views.vehicles_today(session, clock(request))

    waiting_section = await part(request, "waiting", "Die offenen Angebote", waiting)
    coverage_section = await part(request, "coverage", "Die Abdeckung", covered)
    vehicles_section = await part(request, "vehicles", "Die Fahrzeuge", today)
    state = await part(request, "search", "Der Suchstand", offer_views.search_state)
    asked = parse_id(request.query_params.get("nachfrage"))

    async def rejected(session: AsyncSession) -> OfferRow | None:
        return await offer_views.offer_detail(session, asked) if asked else None

    followup_section = await part(request, "followup", "Die Nachfrage zur Ablehnung", rejected)
    held_section = await part(
        request, "held", "Die zurückgestellten Treffer", offer_views.held_back
    )
    followup_row = followup_section.value
    waiting_question = question(followup_row) if followup_row is not None else None
    open_rows = waiting_section.value.rows if waiting_section.value is not None else ()
    asked_rows = (followup_row,) if followup_row is not None and waiting_question else ()
    coverage = coverage_section.value
    return page(
        request,
        "uebersicht.html",
        principal,
        rights=rights,
        waiting_section=waiting_section,
        waiting=waiting_section.value,
        open_offers=waiting_section.value.total if waiting_section.value is not None else None,
        cards=[offer_line(row) for row in open_rows],
        tokens=tokens(principal, (*open_rows, *asked_rows)),
        followup_section=followup_section,
        followup=(
            Followup(offer_line(followup_row), waiting_question)
            if followup_row is not None and waiting_question
            else None
        ),
        spark=spark(waiting_section.value.per_hour) if waiting_section.value is not None else [],
        coverage_section=coverage_section,
        tile=coverage_tile(coverage.vehicles, coverage.target_days) if coverage else None,
        rings=[coverage_ring(item) for item in coverage.vehicles] if coverage else [],
        vehicles_section=vehicles_section,
        vehicles=[vehicle_line(item, now) for item in vehicles_section.value or []],
        search_line=search_line(state.value, now) if state.value is not None else None,
        held_section=held_section,
        held=held_section.value or [],
        toast=TOASTS.get(request.query_params.get("art") or ""),
    )
