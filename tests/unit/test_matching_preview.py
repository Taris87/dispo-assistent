"""Preview of a rule change (WP 2.8): one offer for its gap with the rules as they are and as they
would be. Pure; routes only from the cache table the caller passes (RULES.md rule 4, I114)."""

from datetime import timedelta

import pytest

from dispo_assistent.core.schemas import GeoPoint
from dispo_assistent.matching.preview import (
    GapShift,
    PreviewCase,
    PreviewChange,
    Scenario,
    compare,
    evaluate_case,
    route_request,
    shift_gap,
)
from dispo_assistent.matching.reasons import ReasonCode
from dispo_assistent.matching.schemas import CandidateOutcome, CorridorPosition
from dispo_assistent.routing.schemas import (
    Route,
    RouteLeg,
    RouteResult,
    RouteUnavailable,
    UnavailableReason,
)
from tests.unit.test_matching_rules import (
    BREMEN,
    DORTMUND,
    HAMBURG,
    INSIDE,
    KOELN,
    NOW,
    RULES,
    gap,
    item,
    vehicle,
)

C = ReasonCode
BASE = Route(
    provider="mock",
    distance_m=430_000,
    duration_s=16_000,
    legs=(RouteLeg(distance_m=430_000, duration_s=16_000),),
    line=(KOELN, HAMBURG),
)
# 80 km detour: via 510 km instead of 430 km.
VIA = Route(
    provider="mock",
    distance_m=510_000,
    duration_s=19_000,
    legs=(
        RouteLeg(distance_m=150_000, duration_s=5_600),
        RouteLeg(distance_m=230_000, duration_s=8_600),
        RouteLeg(distance_m=130_000, duration_s=4_800),
    ),
    line=(KOELN, DORTMUND, BREMEN, HAMBURG),
)
ROUTES: dict[tuple[GeoPoint, ...], RouteResult] = {
    (KOELN, HAMBURG): BASE,
    (KOELN, DORTMUND, BREMEN, HAMBURG): VIA,
}
NOW_RULES = Scenario(rules=RULES)
OUTSIDE = CorridorPosition(
    pickup_distance_m=40_000,
    delivery_distance_m=8_000,
    pickup_fraction=0.2,
    delivery_fraction=0.7,
)


def case(**changes: object) -> PreviewCase:
    values: dict[str, object] = {
        "item": item(),
        "gap": gap(),
        "vehicle": vehicle(),
        "position": INSIDE,
        "day_starts": {},
    }
    values.update(changes)
    return PreviewCase(**values)  # type: ignore[arg-type]


def scenario(shift: GapShift | None = None, **rules: object) -> Scenario:
    return Scenario(rules=RULES.model_copy(update=rules), shift=shift or GapShift())


def test_shifting_a_gap_moves_its_start_later_and_its_deadline_earlier() -> None:
    plain = gap(latest_end=NOW + timedelta(days=2))
    moved = shift_gap(plain, GapShift(start=timedelta(minutes=90), end=timedelta(minutes=30)))
    assert plain.earliest_start is not None and plain.latest_end is not None
    assert moved.earliest_start == plain.earliest_start + timedelta(minutes=90)
    assert moved.latest_end == plain.latest_end - timedelta(minutes=30)
    assert moved.id == plain.id


def test_unknown_gap_times_stay_unknown_when_shifted() -> None:
    moved = shift_gap(gap(earliest_start=None, latest_end=None), GapShift(start=timedelta(hours=1)))
    assert (moved.earliest_start, moved.latest_end) == (None, None)


def test_without_a_change_nothing_changes() -> None:
    result = compare(case(), before=NOW_RULES, after=NOW_RULES, now=NOW, routes=ROUTES)
    assert result.change is PreviewChange.UNCHANGED
    assert result.before is not None and result.before.outcome is CandidateOutcome.TREFFER
    assert result.gained == ()


def test_a_tighter_detour_drops_a_hit_and_names_the_reason() -> None:
    result = compare(
        case(), before=NOW_RULES, after=scenario(detour_max_km=50), now=NOW, routes=ROUTES
    )
    assert result.change is PreviewChange.DROPPED
    assert result.after is not None and result.after.outcome is CandidateOutcome.VERWORFEN
    assert [found.code for found in result.gained] == [C.DETOUR_EXCEEDED]


def test_a_looser_detour_makes_a_discarded_offer_a_hit() -> None:
    result = compare(
        case(), before=scenario(detour_max_km=50), after=NOW_RULES, now=NOW, routes=ROUTES
    )
    assert result.change is PreviewChange.NEW
    assert result.gained == ()


def test_a_wider_corridor_lets_an_offer_into_routing_when_the_route_is_cached() -> None:
    wide = scenario(corridor_max_distance_km=50)
    outside = case(position=OUTSIDE)
    assert evaluate_case(outside, NOW_RULES, now=NOW, routes={}) is not None, "no route needed"
    assert route_request(outside, NOW_RULES, now=NOW) is None
    assert route_request(outside, wide, now=NOW) is not None

    result = compare(outside, before=NOW_RULES, after=wide, now=NOW, routes=ROUTES)
    assert result.change is PreviewChange.NEW


def test_a_route_missing_from_the_cache_leaves_the_result_open() -> None:
    outside = case(position=OUTSIDE)
    wide = scenario(corridor_max_distance_km=50)
    result = compare(outside, before=NOW_RULES, after=wide, now=NOW, routes={})
    assert result.change is PreviewChange.OPEN
    assert result.after is None
    assert result.gained == ()
    only_base: dict[tuple[GeoPoint, ...], RouteResult] = {(KOELN, HAMBURG): BASE}
    assert evaluate_case(case(), NOW_RULES, now=NOW, routes=only_base) is None


def test_a_bigger_delivery_buffer_makes_a_hit_a_review_case_and_back() -> None:
    tight = scenario(delivery_buffer=timedelta(hours=12))
    to_review = compare(case(), before=NOW_RULES, after=tight, now=NOW, routes=ROUTES)
    assert to_review.change is PreviewChange.TO_REVIEW
    assert [found.code for found in to_review.gained] == [C.TIME_TIGHT]
    to_hit = compare(case(), before=tight, after=NOW_RULES, now=NOW, routes=ROUTES)
    assert to_hit.change is PreviewChange.TO_HIT


def test_a_later_gap_start_can_make_the_loading_window_unreachable() -> None:
    later = scenario(GapShift(start=timedelta(hours=26)))
    result = compare(case(), before=NOW_RULES, after=later, now=NOW, routes=ROUTES)
    assert result.change is PreviewChange.DROPPED
    assert C.TIME_PICKUP_UNREACHABLE in {found.code for found in result.gained}


def test_an_offer_without_points_is_evaluated_without_routes() -> None:
    lost = case(item=item(pickup=None))
    result = compare(lost, before=NOW_RULES, after=scenario(detour_max_km=10), now=NOW, routes={})
    assert result.change is PreviewChange.UNCHANGED
    assert result.before is not None and result.before.outcome is CandidateOutcome.PRUEFFALL


def test_a_cached_no_route_answer_is_a_review_case_as_in_the_search() -> None:
    no_route = RouteUnavailable(provider="mock", reason=UnavailableReason.NO_ROUTE)
    routes: dict[tuple[GeoPoint, ...], RouteResult] = {
        (KOELN, HAMBURG): BASE,
        (KOELN, DORTMUND, BREMEN, HAMBURG): no_route,
    }
    result = evaluate_case(case(), NOW_RULES, now=NOW, routes=routes)
    assert result is not None
    assert result.outcome is CandidateOutcome.PRUEFFALL
    assert C.ROUTE_UNAVAILABLE in {found.code for found in result.reasons}


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        (CandidateOutcome.PRUEFFALL, CandidateOutcome.VERWORFEN, PreviewChange.DROPPED),
        (CandidateOutcome.VERWORFEN, CandidateOutcome.PRUEFFALL, PreviewChange.NEW),
        (CandidateOutcome.VERWORFEN, CandidateOutcome.VERWORFEN, PreviewChange.UNCHANGED),
        (CandidateOutcome.PRUEFFALL, CandidateOutcome.PRUEFFALL, PreviewChange.UNCHANGED),
        (CandidateOutcome.PRUEFFALL, CandidateOutcome.TREFFER, PreviewChange.TO_HIT),
        (CandidateOutcome.TREFFER, CandidateOutcome.PRUEFFALL, PreviewChange.TO_REVIEW),
    ],
)
def test_every_pair_of_outcomes_has_its_change(
    before: CandidateOutcome, after: CandidateOutcome, expected: PreviewChange
) -> None:
    assert PreviewChange.of(before, after) is expected
    assert PreviewChange.of(None, after) is PreviewChange.OPEN
    assert PreviewChange.of(before, None) is PreviewChange.OPEN
