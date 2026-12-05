"""Preview of a rule change (WP 2.8; work package: "Vorschau für Puffer, Umweg und
Korridor").

Pure: one candidate's offer is evaluated for its gap twice, with the rules as they are and with
the rules as they would be, through the same stages as the search (`assess`, `conclude`). The
buffer after unloading and the buffer before the next loading move the gap itself (J87); the
preview shifts the gap's start and deadline by the difference instead of deriving it again,
which is the same once the gaps follow the current values.

Routes come only from the table the caller found in the route cache: no provider is asked and
nothing is estimated (RULES.md rule 4, OPEN_QUESTIONS I114). An evaluation that needs a route
the cache does not have stays open (`PreviewChange.OPEN`).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from dispo_assistent.core.schemas import GeoPoint
from dispo_assistent.matching.evaluate import assess, conclude
from dispo_assistent.matching.reasons import Reason
from dispo_assistent.matching.schemas import (
    CandidateOutcome,
    CorridorPosition,
    Evaluation,
    OfferForMatching,
    RouteRequest,
    RuleSettings,
)
from dispo_assistent.routing.schemas import RouteResult
from dispo_assistent.tours.schemas import GapPlan
from dispo_assistent.vehicles.schemas import VehicleProfile

RouteTable = Mapping[tuple[GeoPoint, ...], RouteResult]


class GapShift(BaseModel):
    """How the gap would move: `start` later by more buffer after unloading, `end` (the
    deadline before the next loading) earlier by more buffer before loading."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    start: timedelta = timedelta(0)
    end: timedelta = timedelta(0)


class Scenario(BaseModel):
    """The rules and the gap shift of one side of the comparison."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rules: RuleSettings
    shift: GapShift = GapShift()


@dataclass(frozen=True)
class PreviewCase:
    """What the evaluation of one candidate needs, loaded by the caller."""

    item: OfferForMatching
    gap: GapPlan
    vehicle: VehicleProfile
    position: CorridorPosition | None
    day_starts: Mapping[date, datetime] = field(default_factory=dict)


class PreviewChange(StrEnum):
    UNCHANGED = "UNCHANGED"
    NEW = "NEW"  # discarded now, a hit or review case with the new value
    DROPPED = "DROPPED"  # a hit or review case now, discarded with the new value
    TO_HIT = "TO_HIT"  # a review case now, a hit with the new value
    TO_REVIEW = "TO_REVIEW"  # a hit now, a review case with the new value
    OPEN = "OPEN"  # a route the cache does not have: the next search run will tell

    @classmethod
    def of(cls, before: CandidateOutcome | None, after: CandidateOutcome | None) -> PreviewChange:
        if before is None or after is None:
            return cls.OPEN
        if before is after:
            return cls.UNCHANGED
        if after is CandidateOutcome.VERWORFEN:
            return cls.DROPPED
        if before is CandidateOutcome.VERWORFEN:
            return cls.NEW
        return cls.TO_HIT if after is CandidateOutcome.TREFFER else cls.TO_REVIEW


@dataclass(frozen=True)
class CaseResult:
    change: PreviewChange
    before: Evaluation | None
    after: Evaluation | None

    @property
    def gained(self) -> tuple[Reason, ...]:
        """Reasons the new value adds, e.g. the exceeded limit of a dropped hit."""
        if self.before is None or self.after is None:
            return ()
        known = {found.code for found in self.before.reasons}
        return tuple(found for found in self.after.reasons if found.code not in known)


def shift_gap(gap: GapPlan, shift: GapShift) -> GapPlan:
    """The gap as the new buffers would derive it; unknown times stay unknown."""
    return gap.model_copy(
        update={
            "earliest_start": (
                gap.earliest_start + shift.start if gap.earliest_start is not None else None
            ),
            "latest_end": gap.latest_end - shift.end if gap.latest_end is not None else None,
        }
    )


def route_request(case: PreviewCase, scenario: Scenario, *, now: datetime) -> RouteRequest | None:
    """The two routes the evaluation would need, so the caller can look them up in the cache."""
    return assess(
        case.item,
        gap=shift_gap(case.gap, scenario.shift),
        vehicle=case.vehicle,
        rules=scenario.rules,
        position=case.position,
        now=now,
    ).route_request


def evaluate_case(
    case: PreviewCase, scenario: Scenario, *, now: datetime, routes: RouteTable
) -> Evaluation | None:
    """The evaluation under `scenario`, or None when a needed route is not in `routes`."""
    moved = shift_gap(case.gap, scenario.shift)
    assessment = assess(
        case.item,
        gap=moved,
        vehicle=case.vehicle,
        rules=scenario.rules,
        position=case.position,
        now=now,
    )
    request = assessment.route_request
    found: tuple[RouteResult, RouteResult] | None = None
    if request is not None:
        base, via = routes.get(request.base), routes.get(request.via)
        if base is None or via is None:
            return None
        found = (base, via)
    return conclude(
        assessment,
        item=case.item,
        gap=moved,
        rules=scenario.rules,
        now=now,
        routes=found,
        day_starts=case.day_starts,
    )


def compare(
    case: PreviewCase,
    *,
    before: Scenario,
    after: Scenario,
    now: datetime,
    routes: RouteTable,
) -> CaseResult:
    """What the new value would change for this candidate."""
    old = evaluate_case(case, before, now=now, routes=routes)
    new = evaluate_case(case, after, now=now, routes=routes)
    return CaseResult(
        change=PreviewChange.of(
            old.outcome if old is not None else None, new.outcome if new is not None else None
        ),
        before=old,
        after=new,
    )
