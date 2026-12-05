"""Mehrfachtreffer (ARCHITECTURE 9; WP 2.7; J80): an offer taken over at one vehicle is given
away at the others, which show "vergeben an <Kennzeichen>"."""

from __future__ import annotations

from dispo_assistent.matching.reasons import ReasonCode, reason
from dispo_assistent.matching.schemas import CandidateStatus as S
from dispo_assistent.matching.taken import GIVEN_AWAY, mark_taken, taken_by

EVALUATED = [
    reason(ReasonCode.DATA_MISSING_WEIGHT).model_dump(mode="json"),
    reason(ReasonCode.DATA_MISSING_PRICE).model_dump(mode="json"),
]


def test_open_candidates_are_given_away_decided_ones_stay() -> None:
    """DATA_MODEL 5.2: BEREIT, GEMELDET and ZURUECKGESTELLT -> VERGEBEN; a decision stays."""
    assert {S.BEREIT, S.GEMELDET, S.ZURUECKGESTELLT} == GIVEN_AWAY


def test_the_plate_goes_first_and_the_evaluation_stays() -> None:
    marked = mark_taken(EVALUATED, "XX-TS 001")
    assert marked[0] == {
        "code": "ALREADY_TAKEN",
        "severity": "exclusion",
        "message_de": "An ein anderes Kennzeichen vergeben",
        "values": {"plate": "XX-TS 001"},
    }
    assert marked[1:] == EVALUATED
    assert taken_by(marked) == "XX-TS 001"


def test_taken_again_names_only_the_last_plate() -> None:
    again = mark_taken(mark_taken(EVALUATED, "XX-TS 001"), "XX-TS 002")
    assert [found["code"] for found in again].count("ALREADY_TAKEN") == 1
    assert taken_by(again) == "XX-TS 002"


def test_a_candidate_never_given_away_names_no_plate() -> None:
    assert taken_by(EVALUATED) is None
    assert taken_by([]) is None


def test_a_damaged_plate_is_unknown_not_an_error() -> None:
    """A row edited by hand or an older format: unknown (RULES.md rule 3), never a crash."""
    assert taken_by([{"code": "ALREADY_TAKEN", "values": {"plate": 7}}]) is None
    assert taken_by([{"code": "ALREADY_TAKEN"}]) is None
    assert taken_by([{"code": "ALREADY_TAKEN", "values": None}]) is None
