"""Which ready candidates of a plate are reported (ARCHITECTURE 9, J32, J33). Pure.

Hits in rank order (rank score descending, then the smaller detour, then the id for a stable
order); the best `limit` are reported, the others held back (ZURUECKGESTELLT). Review cases are
always reported, after the hits. "Mehr anzeigen" at a tour shows the next `limit` held-back hits
in the same order (J79, WP 2.7).
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from dispo_assistent.matching.schemas import CandidateOutcome


@dataclass(frozen=True)
class ReadyCandidate:
    candidate_id: uuid.UUID
    outcome: CandidateOutcome
    rank_score: Decimal | None
    detour_m: int | None


@dataclass(frozen=True)
class Selection:
    report: tuple[ReadyCandidate, ...]
    hold_back: tuple[ReadyCandidate, ...]


def _hit_order(candidate: ReadyCandidate) -> tuple[bool, Decimal, int, uuid.UUID]:
    rank = candidate.rank_score if candidate.rank_score is not None else Decimal(0)
    detour = candidate.detour_m if candidate.detour_m is not None else 0
    return (candidate.rank_score is None, -rank, detour, candidate.candidate_id)


def select_for_report(candidates: Sequence[ReadyCandidate], *, limit: int) -> Selection:
    """Split ready candidates into reported and held back; `limit` = notify.results_per_run."""
    if limit < 1:
        raise ValueError("limit must be at least 1")
    hits: list[ReadyCandidate] = []
    reviews: list[ReadyCandidate] = []
    for candidate in candidates:
        if candidate.outcome is CandidateOutcome.TREFFER:
            hits.append(candidate)
        elif candidate.outcome is CandidateOutcome.PRUEFFALL:
            reviews.append(candidate)
        else:
            raise ValueError(f"a {candidate.outcome.value} candidate is never reported")
    hits.sort(key=_hit_order)
    reviews.sort(key=lambda candidate: candidate.candidate_id)
    return Selection(report=(*hits[:limit], *reviews), hold_back=tuple(hits[limit:]))


def next_to_show(held: Sequence[ReadyCandidate], *, limit: int) -> tuple[ReadyCandidate, ...]:
    """J79: "Mehr anzeigen" shows the best `limit` of the tour's held-back hits."""
    if limit < 1:
        raise ValueError("limit must be at least 1")
    for candidate in held:
        if candidate.outcome is not CandidateOutcome.TREFFER:
            raise ValueError(f"a {candidate.outcome.value} candidate is never held back")
    return tuple(sorted(held, key=_hit_order)[:limit])
