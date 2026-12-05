"""Evaluation of one offer for one gap through the check stages (ARCHITECTURE 8).

Pure and in two steps, because routing is I/O that the worker does in between:

1. `assess` runs stages 1 to 3. A corridor violation stops before the hard rules; a hard-rule
   violation stops before routing (no routing call for an offer that is discarded anyway).
   Without points or without the vehicle's F.1 there is no routing: review case.
2. `conclude` adds stage 4 from the two routes (gap alone, gap through pickup and delivery) and
   sets outcome, figures and rank. A provider failure returns None: nothing is stored and the
   offer is evaluated again at the next Takt (decided 01.12.2026, OPEN_QUESTIONS I48).

Stage 0 (already evaluated and unchanged, excluded by the admin) is the worker's, because it
needs the stored candidates and exclusions; `excluded_by_admin` is its evaluation (WP 2.6).
Rank in stage 1: detour ascending (WP 1.6); `rank.weights` follows with the
revenue per km in a later stage.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

from dispo_assistent.matching.reasons import CheckStage, Reason, ReasonCode, ReasonSeverity, reason
from dispo_assistent.matching.rules import completeness, corridor, detour, hard_rules, time_windows
from dispo_assistent.matching.schemas import (
    Assessment,
    CandidateOutcome,
    CorridorPosition,
    Evaluation,
    ExclusionScope,
    OfferForMatching,
    RouteRequest,
    RuleSettings,
)
from dispo_assistent.routing.schemas import Route, RouteResult, RouteUnavailable, UnavailableReason
from dispo_assistent.tours.schemas import GapPlan
from dispo_assistent.vehicles.schemas import VehicleProfile

ENGINE_VERSION = "matching/1"
EURO = "EUR"
_THOUSAND = Decimal(1000)
_REVENUE_STEP = Decimal("0.001")
_REVENUE_LIMIT = Decimal("100000")  # candidates.revenue_per_km_eur is numeric(8, 3)
_RANK_STEP = Decimal("0.0001")


def _excluded(reasons: tuple[Reason, ...] | list[Reason]) -> bool:
    return any(found.severity is ReasonSeverity.EXCLUSION for found in reasons)


def _outcome(reasons: tuple[Reason, ...]) -> CandidateOutcome:
    if _excluded(reasons):
        return CandidateOutcome.VERWORFEN
    if any(found.severity is ReasonSeverity.REVIEW for found in reasons):
        return CandidateOutcome.PRUEFFALL
    return CandidateOutcome.TREFFER


def assess(
    item: OfferForMatching,
    *,
    gap: GapPlan,
    vehicle: VehicleProfile,
    rules: RuleSettings,
    position: CorridorPosition | None,
    now: datetime,
) -> Assessment:
    """Stages 1 to 3 and what stage 4 needs; `position` is None when a point is unknown."""
    reasons = completeness(item)
    distance = (
        round(max(position.pickup_distance_m, position.delivery_distance_m))
        if position is not None
        else None
    )
    outside = corridor(position, rules)
    if outside:
        return Assessment(
            reasons=(*reasons, *outside),
            discarded_at=CheckStage.CORRIDOR,
            corridor_distance_m=distance,
            route_request=None,
        )
    hard = hard_rules(item, gap=gap, vehicle=vehicle, rules=rules, now=now)
    reasons.extend(hard)
    if _excluded(hard):
        return Assessment(
            reasons=tuple(reasons),
            discarded_at=CheckStage.HARD_RULES,
            corridor_distance_m=distance,
            route_request=None,
        )
    request = None
    if item.pickup_point is None or item.delivery_point is None:
        reasons.append(reason(ReasonCode.ROUTE_UNAVAILABLE, cause="location_unknown"))
    if vehicle.tzgm_kg is None:
        reasons.append(reason(ReasonCode.DATA_MISSING_VEHICLE_TZGM))
    if item.pickup_point is not None and item.delivery_point is not None and vehicle.tzgm_kg:
        request = RouteRequest(
            base=(gap.start_point, gap.end_point),
            via=(gap.start_point, item.pickup_point, item.delivery_point, gap.end_point),
        )
    return Assessment(
        reasons=tuple(reasons),
        discarded_at=None,
        corridor_distance_m=distance,
        route_request=request,
    )


def revenue_per_km(item: OfferForMatching, loaded_m: int) -> Decimal | None:
    """Offer price / loaded distance (ARCHITECTURE 14); only for a known euro price."""
    offer = item.offer
    if offer.price_amount is None or offer.price_currency != EURO or loaded_m <= 0:
        return None
    value = (offer.price_amount * _THOUSAND / loaded_m).quantize(_REVENUE_STEP, ROUND_HALF_UP)
    return value if value < _REVENUE_LIMIT else None


def rank_score(detour_m: int) -> Decimal:
    """Higher is better: 1 / (1 + detour in km); a detour below zero counts as zero."""
    km = Decimal(max(detour_m, 0)) / _THOUSAND
    return (Decimal(1) / (Decimal(1) + km)).quantize(_RANK_STEP, ROUND_HALF_UP)


def excluded_by_admin(scope: ExclusionScope) -> Evaluation:
    """Stage 0 (ARCHITECTURE 8): the admin excluded the offer for this tour or for all vehicles
    (J75); it is discarded without routing and without a message."""
    return Evaluation(
        outcome=CandidateOutcome.VERWORFEN,
        reasons=(reason(ReasonCode.EXCLUDED_BY_ADMIN, scope=scope.value),),
        discarded_at=CheckStage.EXCLUSION,
    )


def conclude(
    assessment: Assessment,
    *,
    item: OfferForMatching,
    gap: GapPlan,
    rules: RuleSettings,
    now: datetime,
    routes: tuple[RouteResult, RouteResult] | None,
    day_starts: Mapping[date, datetime],
) -> Evaluation | None:
    """The evaluation; `routes` = (base, via) exactly when the assessment requested them.

    `day_starts` are the starts of the vehicle's working days (`tours.planning.day_starts`).
    """
    if assessment.route_request is None:
        if routes is not None:
            raise ValueError("routes given although the assessment requested none")
        return Evaluation(
            outcome=_outcome(assessment.reasons),
            reasons=assessment.reasons,
            discarded_at=assessment.discarded_at,
            corridor_distance_m=assessment.corridor_distance_m,
        )
    if routes is None:
        raise ValueError("the assessment requested routes, but none were given")
    base, via = routes
    for result in routes:
        if isinstance(result, RouteUnavailable) and result.reason is not UnavailableReason.NO_ROUTE:
            return None
    if not isinstance(base, Route) or not isinstance(via, Route):
        provider = base.provider if isinstance(base, RouteUnavailable) else via.provider
        reasons = (*assessment.reasons, reason(ReasonCode.ROUTE_UNAVAILABLE, cause="no_route"))
        return Evaluation(
            outcome=_outcome(reasons),
            reasons=reasons,
            discarded_at=None,
            corridor_distance_m=assessment.corridor_distance_m,
            routing_provider=provider,
        )
    if len(via.legs) != len(assessment.route_request.via) - 1:
        raise ValueError("a route through pickup and delivery needs three legs")
    detour_found, detour_m, detour_s = detour(base, via, rules)
    time_found, slack_s = time_windows(
        item,
        gap=gap,
        legs=[(leg.distance_m, leg.duration_s) for leg in via.legs],
        rules=rules,
        now=now,
        day_starts=day_starts,
    )
    routing_found = (*detour_found, *time_found)
    reasons = (*assessment.reasons, *routing_found)
    outcome = _outcome(reasons)
    loaded_m = via.legs[1].distance_m
    return Evaluation(
        outcome=outcome,
        reasons=reasons,
        discarded_at=CheckStage.ROUTING if _excluded(routing_found) else None,
        corridor_distance_m=assessment.corridor_distance_m,
        detour_m=detour_m,
        detour_s=detour_s,
        approach_m=via.legs[0].distance_m,
        approach_s=via.legs[0].duration_s,
        loaded_m=loaded_m,
        revenue_per_km_eur=revenue_per_km(item, loaded_m),
        time_slack_s=slack_s,
        rank_score=rank_score(detour_m) if outcome is CandidateOutcome.TREFFER else None,
        routing_provider=via.provider,
    )
