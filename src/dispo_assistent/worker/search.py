"""Search run of one main tour: every open gap -> Umkreis-Paar profile -> exchange -> offers.

Called with the tour row locked (FOR UPDATE SKIP LOCKED) inside the caller's transaction. Each
gap's run is stored in `search_runs` with the filter sent, the settings version and the counts
per check stage. The offers found are evaluated for the gap (`worker.matching`) and stored as
candidates. An adapter error ends that gap's run with an error and is retried at the next Takt
(ARCHITECTURE 16); offers fetched before it are still evaluated. Routes go through the route
cache; the run summary names the routing calls and cache hits (ARCHITECTURE 17).
"""

from __future__ import annotations

import time
import uuid
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.audit import service as audit
from dispo_assistent.audit.schemas import ActorType, AuditEventType
from dispo_assistent.core.clock import Clock
from dispo_assistent.core.errors import AdapterError, InvalidResponse
from dispo_assistent.core.ids import new_id
from dispo_assistent.exchange.protocols import FreightSearch
from dispo_assistent.exchange.schemas import FreightOfferSearch
from dispo_assistent.matching.schemas import OfferForMatching, RuleSettings
from dispo_assistent.offers.service import ingest_offer
from dispo_assistent.routing.cache import CachedRoutingProvider
from dispo_assistent.routing.protocols import RoutingProvider
from dispo_assistent.search.models import SearchRun
from dispo_assistent.search.profiles import area_pair_profile
from dispo_assistent.search.schemas import ProfileSkipReason, ProfileType, SearchTrigger
from dispo_assistent.settings.service import SettingsService
from dispo_assistent.tours.models import Tour
from dispo_assistent.tours.planning import day_starts
from dispo_assistent.tours.schemas import GapPlan, TourStatus
from dispo_assistent.vehicles.repository import load_vehicle_profile
from dispo_assistent.vehicles.schemas import VehicleProfile
from dispo_assistent.worker import repository
from dispo_assistent.worker.matching import RULE_KEYS, MatchReport, match_gap, rule_settings
from dispo_assistent.worker.repository import is_order
from dispo_assistent.worker.tours import cached_routing, ensure_routes

SEARCH_STOPPED = "SEARCH_STOPPED"  # J43: the admin stopped the search of the gap


@dataclass
class TourSearchReport:
    tour_id: uuid.UUID
    gaps_searched: int = 0
    gaps_skipped: Counter[str] = field(default_factory=Counter)
    pages: int = 0
    offers_found: int = 0
    offers_new: int = 0
    offers_failed: int = 0
    errors: int = 0
    routes_unavailable: int = 0
    candidates_new: int = 0
    counts_by_stage: Counter[str] = field(default_factory=Counter)
    routing_calls: int = 0
    routing_cache_hits: int = 0


async def _search_gap(
    session: AsyncSession,
    clock: Clock,
    gap: GapPlan,
    profile: FreightOfferSearch,
    *,
    freight_search: FreightSearch,
    vehicle: VehicleProfile,
    routing: RoutingProvider,
    rules: RuleSettings,
    settings_version: int,
    rules_version: int,
    day_starts: Mapping[date, datetime],
    trigger: SearchTrigger,
    max_pages: int,
    report: TourSearchReport,
    log: structlog.stdlib.BoundLogger,
) -> None:
    run = SearchRun(
        id=new_id(),
        gap_id=gap.id,
        trigger=trigger.value,
        profile_type=ProfileType.UMKREIS_PAAR.value,
        filter=profile.model_dump(mode="json", exclude_none=True),
        settings_version=settings_version,
        provider=freight_search.provider.value,
        started_at=clock.now(),
        pages=0,
        offers_found=0,
        candidates_new=0,
        notified=0,
        counts_by_stage={},
    )
    truncated = False
    new_offers = 0
    found: list[OfferForMatching] = []
    try:
        for page_number in range(max_pages):
            page = await freight_search.find_offers(profile, page_number)
            run.pages += 1
            for raw in page.offers:
                run.offers_found += 1
                try:
                    async with session.begin_nested():  # one bad offer never blocks the run
                        result = await ingest_offer(
                            session,
                            clock,
                            raw,
                            source=freight_search.provider,
                            deep_link_hosts=freight_search.deep_link_hosts,
                            frozen=is_order,
                        )
                except InvalidResponse:
                    report.offers_failed += 1
                    log.warning("offer skipped", gap_id=str(gap.id), reason="invalid payload")
                    continue
                new_offers += int(result.created)
                found.append(
                    OfferForMatching(
                        offer_id=result.offer_id,
                        offer=result.offer,
                        pickup_point=result.pickup_point,
                        delivery_point=result.delivery_point,
                    )
                )
            if not page.has_more:
                break
        else:
            truncated = True
    except AdapterError as error:
        run.error = f"{type(error).__name__}: {error}"
        report.errors += 1
        await audit.record(
            session,
            clock,
            event_type=AuditEventType.SEARCH_FAILED,
            actor_type=ActorType.SYSTEM,
            vehicle_id=gap.vehicle_id,
            tour_id=gap.tour_id,
            gap_id=gap.id,
            details={"search_run_id": str(run.id), "error": type(error).__name__},
        )
    matched: MatchReport = await match_gap(
        session,
        clock,
        gap=gap,
        gap_has_line=await repository.gap_has_line(session, gap.id),
        vehicle=vehicle,
        items=found,
        routing=routing,
        rules=rules,
        settings_version=settings_version,
        day_starts=day_starts,
        rules_version=rules_version,
    )
    run.candidates_new = matched.candidates_new
    run.counts_by_stage = matched.by_stage()
    run.finished_at = clock.now()
    session.add(run)
    await session.flush()
    await audit.record(
        session,
        clock,
        event_type=AuditEventType.SEARCH_RUN,
        actor_type=ActorType.SYSTEM,
        vehicle_id=gap.vehicle_id,
        tour_id=gap.tour_id,
        gap_id=gap.id,
        details={
            "search_run_id": str(run.id),
            "provider": run.provider,
            "pages": run.pages,
            "offers_found": run.offers_found,
            "offers_new": new_offers,
            "candidates_new": matched.candidates_new,
            "counts_by_stage": matched.by_stage(),
            "truncated": truncated,
            "settings_version": settings_version,
            "error": run.error is not None,
        },
    )
    report.gaps_searched += 1
    report.pages += run.pages
    report.offers_found += run.offers_found
    report.offers_new += new_offers
    report.candidates_new += matched.candidates_new
    report.counts_by_stage.update(matched.counts)


async def search_tour(
    session: AsyncSession,
    clock: Clock,
    tour: Tour,
    *,
    freight_search: FreightSearch,
    routing: RoutingProvider,
    max_pages: int,
    log: structlog.stdlib.BoundLogger,
    trigger: SearchTrigger = SearchTrigger.TAKT,
) -> TourSearchReport:
    """Search every open gap of the locked `tour`, then move `next_search_at` on by the Takt.

    A full tour (VOLL) is searched only once on request ("Weiter suchen", DATA_MODEL 5.1): its
    `next_search_at` stays empty, so no Takt starts again (WP 2.7)."""
    started = time.perf_counter()
    report = TourSearchReport(tour_id=tour.id)
    settings = SettingsService(session, clock)
    scope = {"vehicle_id": tour.vehicle_id, "tour_id": tour.id}

    cached: CachedRoutingProvider = await cached_routing(session, clock, routing, **scope)
    routes = await ensure_routes(session, clock, tour, routing=cached)
    report.routes_unavailable = routes.unavailable
    vehicle: VehicleProfile = await load_vehicle_profile(session, tour.vehicle_id)
    rules = await rule_settings(settings, **scope)
    radius = (await settings.require("search.area_radius_km", **scope)).value
    horizon = (await settings.require("search.horizon_days", **scope)).value
    interval = (await settings.require("search.interval_min", **scope)).value
    version = await settings.current_version()
    # J86: a rule value newer than an evaluation makes the next run evaluate it again.
    rules_version = await settings.newest_version(RULE_KEYS, **scope)
    # J48, J49, J73: the vehicle's working days, from its whole planning state.
    starts = day_starts(await repository.planned_tours(session, tour.vehicle_id))

    for row, gap in await repository.open_gaps(session, tour.id):
        if row.search_stopped_at is not None:  # J43: stopped by the admin until its end point
            report.gaps_skipped[SEARCH_STOPPED] += 1
            continue
        profile = area_pair_profile(
            gap, vehicle, area_radius_km=radius, horizon_days=horizon, now=clock.now()
        )
        if isinstance(profile, ProfileSkipReason):
            report.gaps_skipped[profile.value] += 1
            continue
        await _search_gap(
            session,
            clock,
            gap,
            profile,
            freight_search=freight_search,
            vehicle=vehicle,
            routing=cached,
            rules=rules,
            settings_version=version,
            rules_version=rules_version,
            day_starts=starts,
            trigger=trigger,
            max_pages=max_pages,
            report=report,
            log=log,
        )

    report.routing_calls = cached.provider_calls
    report.routing_cache_hits = cached.cache_hits
    takt = tour.search_interval_min if tour.search_interval_min is not None else interval
    if tour.status == TourStatus.AKTIV.value:
        tour.next_search_at = clock.now() + timedelta(minutes=takt)
    await session.flush()
    log.info(
        "search run",
        tour_id=str(tour.id),
        gaps_searched=report.gaps_searched,
        gaps_skipped=dict(report.gaps_skipped),
        pages=report.pages,
        offers_found=report.offers_found,
        offers_new=report.offers_new,
        offers_failed=report.offers_failed,
        errors=report.errors,
        routes_unavailable=report.routes_unavailable,
        candidates_new=report.candidates_new,
        counts_by_stage=dict(report.counts_by_stage),
        routing_provider=cached.name,
        routing_calls=report.routing_calls,
        routing_cache_hits=report.routing_cache_hits,
        provider=freight_search.provider.value,
        next_search_at=tour.next_search_at.isoformat() if tour.next_search_at else None,
        trigger=trigger.value,
        duration_ms=round((time.perf_counter() - started) * 1000),
    )
    return report
