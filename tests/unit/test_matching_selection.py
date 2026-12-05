"""Which ready candidates are reported (ARCHITECTURE 9, J32, J33): the best N hits per plate,
review cases in addition, the remaining hits held back."""

import uuid
from decimal import Decimal

import pytest

from dispo_assistent.matching.schemas import CandidateOutcome
from dispo_assistent.matching.selection import ReadyCandidate, next_to_show, select_for_report

T = CandidateOutcome.TREFFER
P = CandidateOutcome.PRUEFFALL


def ready(
    n: int, outcome: CandidateOutcome, rank: str | None, detour_m: int | None
) -> ReadyCandidate:
    return ReadyCandidate(
        candidate_id=uuid.UUID(int=n),
        outcome=outcome,
        rank_score=Decimal(rank) if rank is not None else None,
        detour_m=detour_m,
    )


def ids(candidates: tuple[ReadyCandidate, ...]) -> list[int]:
    return [candidate.candidate_id.int for candidate in candidates]


def test_the_best_hits_are_reported_and_the_rest_held_back() -> None:
    hits = [
        ready(1, T, "0.1000", 9_000),
        ready(2, T, "0.5000", 1_000),
        ready(3, T, "0.2500", 3_000),
    ]
    selection = select_for_report(hits, limit=2)
    assert ids(selection.report) == [2, 3]
    assert ids(selection.hold_back) == [1]


def test_review_cases_are_always_reported_after_the_hits() -> None:
    candidates = [ready(1, P, None, None), ready(2, T, "0.5000", 1_000), ready(3, P, None, 5)]
    selection = select_for_report(candidates, limit=1)
    assert ids(selection.report) == [2, 1, 3]
    assert selection.hold_back == ()


def test_equal_ranks_keep_a_stable_order_by_detour_then_id() -> None:
    candidates = [
        ready(3, T, "0.5000", 2_000),
        ready(1, T, "0.5000", 2_000),
        ready(2, T, "0.5000", 1_000),
    ]
    assert ids(select_for_report(candidates, limit=3).report) == [2, 1, 3]


def test_nothing_ready_nothing_to_do() -> None:
    selection = select_for_report([], limit=3)
    assert (selection.report, selection.hold_back) == ((), ())


@pytest.mark.parametrize("limit", [0, -1])
def test_the_limit_must_be_positive(limit: int) -> None:
    with pytest.raises(ValueError, match="limit"):
        select_for_report([], limit=limit)


def test_discarded_candidates_are_not_selectable() -> None:
    with pytest.raises(ValueError, match="VERWORFEN"):
        select_for_report([ready(1, CandidateOutcome.VERWORFEN, None, None)], limit=1)


def test_a_hit_without_rank_goes_last_among_the_hits() -> None:
    candidates = [ready(1, T, None, None), ready(2, T, "0.0100", 90_000)]
    assert ids(select_for_report(candidates, limit=1).report) == [2]


# --- "Mehr anzeigen" (J79, WP 2.7): the next N held-back hits of a tour, best first ------------


def test_mehr_anzeigen_shows_the_next_best_held_back_hits() -> None:
    held = [
        ready(1, T, "0.1000", 9_000),
        ready(2, T, "0.5000", 1_000),
        ready(3, T, "0.2500", 3_000),
        ready(4, T, None, None),
    ]
    assert ids(next_to_show(held, limit=2)) == [2, 3]
    assert ids(next_to_show(held, limit=9)) == [2, 3, 1, 4]


def test_mehr_anzeigen_with_nothing_held_back_shows_nothing() -> None:
    assert next_to_show([], limit=3) == ()


@pytest.mark.parametrize("limit", [0, -1])
def test_mehr_anzeigen_needs_a_positive_limit(limit: int) -> None:
    with pytest.raises(ValueError, match="limit"):
        next_to_show([ready(1, T, "0.5000", 1)], limit=limit)


@pytest.mark.parametrize("outcome", [P, CandidateOutcome.VERWORFEN])
def test_only_hits_are_ever_held_back(outcome: CandidateOutcome) -> None:
    """Review cases are always shown (ARCHITECTURE 9), discarded ones never."""
    with pytest.raises(ValueError, match=outcome.value):
        next_to_show([ready(1, outcome, None, None)], limit=1)
