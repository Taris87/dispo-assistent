"""Matching of one search run: every offer found for a gap through the check stages
(ARCHITECTURE 5, 8) and the candidate service (DATA_MODEL 3.8, 5.2, RULES.md rule 8).

Stage 0 (ARCHITECTURE 8):

- Already evaluated and unchanged: a candidate for the same offer and gap with the same content
  hash is left alone, so a repeated run creates no new candidates.
- Excluded by the admin (WP 2.6, J75): an offer excluded for the gap's tour or for all vehicles
  is discarded with EXCLUDED_BY_ADMIN, without routing, also in gaps derived later. A rejected
  candidate stays rejected.
- A changed offer is evaluated again while its candidate is still the system's own (VERWORFEN,
  BEREIT; decided 01.12.2026, OPEN_QUESTIONS I48) or rejected without exclusion: it returns to
  BEREIT if it meets the rules (DATA_MODEL 5.2), otherwise it stays ABGELEHNT with the new
  evaluation (I99). "Nein" is remembered only by the candidate of its gap: a new gap evaluates
  the offer as usual (J76). Statuses the admin or the notification set otherwise stay.
- Given away (VERGEBEN) while the offer was an order at another vehicle: once that order is
  withdrawn, the next run that finds the offer evaluates it again, changed or not (J80, WP 2.7).
  While the offer is an order, it is not evaluated at all (`match_gap`).
- A rule changed since the evaluation (J86, WP 2.8): a candidate that is still open (VERWORFEN,
  BEREIT, GEMELDET, ZURUECKGESTELLT) and was evaluated with an older version than the newest
  rule value for its vehicle and tour is evaluated again, changed or not. A shown or held-back
  offer that still fits keeps its place; one that breaks a rule now leaves as VERWORFEN.

Each new or changed candidate gets its audit event in the same transaction.

Nothing is stored for an offer that cannot be evaluated now (no gap line yet, routing provider
failed): it is evaluated again at the next Takt and never discarded because of a provider.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.audit import service as audit
from dispo_assistent.audit.schemas import ActorType, AuditEventType
from dispo_assistent.core.clock import Clock
from dispo_assistent.core.ids import new_id
from dispo_assistent.matching.evaluate import ENGINE_VERSION, assess, conclude, excluded_by_admin
from dispo_assistent.matching.models import Candidate
from dispo_assistent.matching.reasons import CheckStage
from dispo_assistent.matching.rejection import applicable_exclusion
from dispo_assistent.matching.schemas import (
    CandidateOutcome,
    CandidateStatus,
    Evaluation,
    OfferForMatching,
    RuleSettings,
)
from dispo_assistent.matching.status import check_transition, evaluated_status
from dispo_assistent.routing.profiles import profile_for
from dispo_assistent.routing.protocols import RoutingProvider
from dispo_assistent.routing.schemas import RouteResult
from dispo_assistent.settings.service import SettingsService
from dispo_assistent.tours.schemas import GapPlan
from dispo_assistent.vehicles.schemas import VehicleProfile
from dispo_assistent.worker import repository

# Statuses the system may still change when the offer changes (I48).
REEVALUATED_STATUSES = frozenset({CandidateStatus.VERWORFEN.value, CandidateStatus.BEREIT.value})
# ... and a rejection without exclusion, which returns when the offer changes (DATA_MODEL 5.2).
REJECTED = CandidateStatus.ABGELEHNT.value
# J80: given away to an order that was withdrawn since (an order's offer never gets this far).
GIVEN_AWAY = CandidateStatus.VERGEBEN.value
# J86: open candidates that a changed rule evaluates again; decisions and orders stay.
OPEN_STATUSES = REEVALUATED_STATUSES | {
    CandidateStatus.GEMELDET.value,
    CandidateStatus.ZURUECKGESTELLT.value,
}
# The setting keys behind RuleSettings: a newer value of one of them makes an evaluation stale.
RULE_KEYS = (
    "corridor.max_distance_km",
    "detour.max_km",
    "detour.max_percent",
    "time.pickup_buffer_min",
    "time.delivery_buffer_min",
    "rules.exclude_dangerous_goods",
    "rules.height_check_cm",
    "planning.workday_min",
    "planning.min_remaining_min",
)


async def rule_settings(settings: SettingsService, **scope: uuid.UUID) -> RuleSettings:
    """The setting values of the rules for the vehicle and tour of a gap."""

    values = {key: (await settings.require(key, **scope)).value for key in RULE_KEYS}
    return rules_from(values)


def rules_from(values: Mapping[str, Any]) -> RuleSettings:
    """RuleSettings from the values of RULE_KEYS (also the preview's changed values, WP 2.8)."""
    return RuleSettings(
        corridor_max_distance_km=values["corridor.max_distance_km"],
        detour_max_km=values["detour.max_km"],
        detour_max_percent=values["detour.max_percent"],
        pickup_buffer=timedelta(minutes=values["time.pickup_buffer_min"]),
        delivery_buffer=timedelta(minutes=values["time.delivery_buffer_min"]),
        exclude_dangerous_goods=values["rules.exclude_dangerous_goods"],
        height_check_cm=values["rules.height_check_cm"],
        workday=timedelta(minutes=values["planning.workday_min"]),
        min_remaining=timedelta(minutes=values["planning.min_remaining_min"]),
    )


@dataclass
class MatchReport:
    """Counts of one gap's matching, stored as `search_runs.counts_by_stage` (DATA_MODEL 3.5)."""

    counts: Counter[str] = field(default_factory=Counter)
    candidates_new: int = 0

    def by_stage(self) -> dict[str, int]:
        return dict(sorted(self.counts.items()))


_STAGE_KEYS = {
    CheckStage.CORRIDOR: "corridor",
    CheckStage.HARD_RULES: "hard_rules",
    CheckStage.ROUTING: "routing",
}


def _count(report: MatchReport, evaluation: Evaluation) -> None:
    if evaluation.outcome is CandidateOutcome.VERWORFEN:
        stage = evaluation.discarded_at
        report.counts[_STAGE_KEYS[stage] if stage is not None else "routing"] += 1
    elif evaluation.outcome is CandidateOutcome.PRUEFFALL:
        report.counts["reviews"] += 1
    else:
        report.counts["hits"] += 1


def _columns(evaluation: Evaluation, before: CandidateStatus | None) -> dict[str, Any]:
    return {
        "status": evaluated_status(before, evaluation.outcome).value,
        "outcome": evaluation.outcome.value,
        "reason_codes": [found.model_dump(mode="json") for found in evaluation.reasons],
        "corridor_distance_m": evaluation.corridor_distance_m,
        "detour_m": evaluation.detour_m,
        "detour_s": evaluation.detour_s,
        "approach_m": evaluation.approach_m,
        "approach_s": evaluation.approach_s,
        "loaded_m": evaluation.loaded_m,
        "revenue_per_km_eur": evaluation.revenue_per_km_eur,
        "time_slack_s": evaluation.time_slack_s,
        "rank_score": evaluation.rank_score,
        "routing_provider": evaluation.routing_provider,
    }


async def record_evaluation(
    session: AsyncSession,
    clock: Clock,
    *,
    item: OfferForMatching,
    gap: GapPlan,
    evaluation: Evaluation,
    existing: Candidate | None,
    settings_version: int,
) -> Candidate:
    """Create the candidate or apply its new evaluation, with the audit event (rule 8)."""
    before = existing.status if existing is not None else None
    columns = _columns(evaluation, CandidateStatus(before) if before is not None else None)
    columns.update(
        settings_version=settings_version,
        offer_content_hash=item.offer.content_hash,
        evaluated_at=clock.now(),
        engine_version=ENGINE_VERSION,
    )
    check_transition(
        CandidateStatus(before) if before is not None else None,
        CandidateStatus(columns["status"]),
        ActorType.SYSTEM,
    )
    if existing is None:
        candidate = Candidate(
            id=new_id(),
            offer_id=item.offer_id,
            gap_id=gap.id,
            vehicle_id=gap.vehicle_id,
            **columns,
        )
        session.add(candidate)
    else:
        candidate = existing
        for name, value in columns.items():
            setattr(candidate, name, value)
    await session.flush()
    await audit.record(
        session,
        clock,
        event_type=AuditEventType.CANDIDATE_STATUS_CHANGED,
        actor_type=ActorType.SYSTEM,
        vehicle_id=gap.vehicle_id,
        tour_id=gap.tour_id,
        gap_id=gap.id,
        candidate_id=candidate.id,
        offer_id=item.offer_id,
        status_before=before,
        status_after=candidate.status,
        reason_codes=[found.code.value for found in evaluation.reasons],
        details={
            "outcome": evaluation.outcome.value,
            "discarded_at": (
                evaluation.discarded_at.name if evaluation.discarded_at is not None else None
            ),
            "reevaluated": existing is not None,
            "settings_version": settings_version,
            "engine_version": ENGINE_VERSION,
        },
    )
    return candidate


async def match_gap(
    session: AsyncSession,
    clock: Clock,
    *,
    gap: GapPlan,
    gap_has_line: bool,
    vehicle: VehicleProfile,
    items: Sequence[OfferForMatching],
    routing: RoutingProvider,
    rules: RuleSettings,
    settings_version: int,
    day_starts: Mapping[date, datetime],
    rules_version: int = 0,
) -> MatchReport:
    """Evaluate the offers of one search run for `gap` and store the candidates.

    An offer that is an order already (UEBERNOMMEN or IN_TOUR anywhere) is not evaluated again:
    its content is frozen (J72) and it must not come back as a hit of the gap that starts at it.
    `day_starts` are the starts of the vehicle's working days (J48, J49, J73). An open
    candidate evaluated with a version older than `rules_version`, the newest rule value for the
    gap's vehicle and tour, is evaluated again (J86).
    """
    report = MatchReport()
    unique = {item.offer_id: item for item in items}  # an offer seen on two pages counts once
    for offer_id in await repository.orders_among(session, list(unique)):
        del unique[offer_id]
        report.counts["order"] += 1
    existing = await repository.candidates_for(session, gap.id, list(unique))
    rules_of = await repository.exclusion_rules(session, list(unique))
    pending: list[OfferForMatching] = []
    for item in unique.values():
        candidate = existing.get(item.offer_id)
        excluded = applicable_exclusion(rules_of.get(item.offer_id, ()), gap.tour_id)
        released = candidate is not None and candidate.status == GIVEN_AWAY
        stale = (
            candidate is not None
            and candidate.status in OPEN_STATUSES
            and candidate.settings_version < rules_version
        )
        if (
            candidate is not None
            and candidate.offer_content_hash == item.offer.content_hash
            and not released
            and not stale
        ):
            report.counts["exclusion"] += 1  # ALREADY_NOTIFIED_UNCHANGED: nothing to do
        elif excluded is not None and (
            candidate is None or candidate.status in REEVALUATED_STATUSES or released
        ):
            report.counts["exclusion"] += 1  # EXCLUDED_BY_ADMIN, no routing
            report.candidates_new += int(candidate is None)
            await record_evaluation(
                session,
                clock,
                item=item,
                gap=gap,
                evaluation=excluded_by_admin(excluded),
                existing=candidate,
                settings_version=settings_version,
            )
        elif candidate is None or (
            excluded is None
            and (
                candidate.status in REEVALUATED_STATUSES
                or candidate.status == REJECTED
                or released
                or stale
            )
        ):
            pending.append(item)
        else:
            report.counts["kept"] += 1
    if not pending:
        return report
    if not gap_has_line:  # no route for the gap yet: the corridor cannot be checked
        report.counts["deferred"] += len(pending)
        return report

    positions = await repository.corridor_positions(
        session,
        gap.id,
        [item.offer_id for item in pending if item.pickup_point and item.delivery_point],
    )
    profile = profile_for(vehicle)
    base: RouteResult | None = None
    now = clock.now()
    for item in pending:
        assessment = assess(
            item,
            gap=gap,
            vehicle=vehicle,
            rules=rules,
            position=positions.get(item.offer_id),
            now=now,
        )
        routes: tuple[RouteResult, RouteResult] | None = None
        request = assessment.route_request
        if request is not None:
            if profile is None:  # pragma: no cover - assess routes only with a known F.1
                raise RuntimeError("route requested without a routing profile")
            if base is None:
                base = await routing.route(request.base, profile)
            routes = (base, await routing.route(request.via, profile))
        evaluation = conclude(
            assessment,
            item=item,
            gap=gap,
            rules=rules,
            now=now,
            routes=routes,
            day_starts=day_starts,
        )
        if evaluation is None:
            report.counts["deferred"] += 1
            continue
        _count(report, evaluation)
        report.candidates_new += int(item.offer_id not in existing)
        await record_evaluation(
            session,
            clock,
            item=item,
            gap=gap,
            evaluation=evaluation,
            existing=existing.get(item.offer_id),
            settings_version=settings_version,
        )
    return report
