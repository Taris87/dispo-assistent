"""After "Ablehnen" (WP 2.6, J30, J75 to J78; DATA_MODEL 3.9, 3.17, 5.2): the questions
"Ausschließen?" and "Grund", and which exclusion applies to a gap of a tour."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from dispo_assistent.matching.evaluate import excluded_by_admin
from dispo_assistent.matching.reasons import CheckStage, ReasonCode
from dispo_assistent.matching.rejection import (
    CLOSED_BY_EXCLUSION,
    EXCLUSION_ANSWERS,
    DialogAction,
    RejectionDialog,
    RejectionStep,
    applicable_exclusion,
    exclusion_scope,
    rejection_dialog,
)
from dispo_assistent.matching.schemas import (
    CandidateOutcome,
    CandidateStatus,
    ExclusionRule,
    ExclusionScope,
    RejectionReason,
    RejectionScope,
)
from dispo_assistent.persons.schemas import AdminAction as A

AT = datetime(2026, 12, 7, 18, 0, tzinfo=UTC)
TOUR = uuid.UUID("00000000-0000-7000-8000-0000000000a1")
OTHER_TOUR = uuid.UUID("00000000-0000-7000-8000-0000000000a2")


def _acts(*actions: A | tuple[A, RejectionReason]) -> list[DialogAction]:
    made = []
    for index, entry in enumerate(actions):
        action, reason = entry if isinstance(entry, tuple) else (entry, None)
        made.append(DialogAction(action, AT + timedelta(minutes=index), reason))
    return made


def test_without_a_rejection_there_are_no_questions() -> None:
    assert rejection_dialog([]) is None
    assert rejection_dialog(_acts(A.UEBERNEHMEN, A.ZURUECKZIEHEN)) is None


def test_after_ablehnen_the_exclusion_question_waits() -> None:
    dialog = rejection_dialog(_acts(A.ABLEHNEN))

    assert dialog == RejectionDialog(RejectionStep.AUSSCHLUSS, rejected_at=AT)
    assert dialog.scope is RejectionScope.KEIN_AUSSCHLUSS
    assert dialog.reason is RejectionReason.OHNE
    assert [action for action in A if dialog.allows(action)] == [
        A.AUSSCHLIESSEN_TOUR,
        A.AUSSCHLIESSEN_ALLE,
        A.NICHT_AUSSCHLIESSEN,
    ]


@pytest.mark.parametrize(
    ("answer", "scope"),
    [
        (A.AUSSCHLIESSEN_TOUR, RejectionScope.TOUR),
        (A.AUSSCHLIESSEN_ALLE, RejectionScope.ALLE),
        (A.NICHT_AUSSCHLIESSEN, RejectionScope.KEIN_AUSSCHLUSS),
    ],
)
def test_an_answer_to_the_exclusion_question_leads_to_the_reason(
    answer: A, scope: RejectionScope
) -> None:
    dialog = rejection_dialog(_acts(A.ABLEHNEN, answer))

    assert dialog == RejectionDialog(RejectionStep.GRUND, rejected_at=AT, scope=scope)
    assert [action for action in A if dialog.allows(action)] == [A.GRUND]


@pytest.mark.parametrize("reason", list(RejectionReason))
def test_the_reason_ends_the_questions(reason: RejectionReason) -> None:
    dialog = rejection_dialog(_acts(A.ABLEHNEN, A.AUSSCHLIESSEN_ALLE, (A.GRUND, reason)))

    assert dialog == RejectionDialog(
        RejectionStep.FERTIG, rejected_at=AT, scope=RejectionScope.ALLE, reason=reason
    )
    assert not any(dialog.allows(action) for action in A)


def test_a_reason_without_a_value_counts_as_skipped() -> None:
    dialog = rejection_dialog(_acts(A.ABLEHNEN, A.NICHT_AUSSCHLIESSEN, A.GRUND))

    assert dialog is not None
    assert dialog.step is RejectionStep.FERTIG
    assert dialog.reason is RejectionReason.OHNE


def test_answers_out_of_order_or_twice_change_nothing() -> None:
    """The use case refuses them; the derivation stays robust anyway."""
    early_reason = rejection_dialog(_acts(A.ABLEHNEN, (A.GRUND, RejectionReason.PREIS)))
    twice = rejection_dialog(_acts(A.ABLEHNEN, A.AUSSCHLIESSEN_TOUR, A.AUSSCHLIESSEN_ALLE))

    assert early_reason == RejectionDialog(RejectionStep.AUSSCHLUSS, rejected_at=AT)
    assert twice == RejectionDialog(RejectionStep.GRUND, rejected_at=AT, scope=RejectionScope.TOUR)


def test_a_new_rejection_starts_the_questions_again() -> None:
    """A rejected offer that changed comes back (DATA_MODEL 5.2) and can be rejected again."""
    first = (A.ABLEHNEN, A.AUSSCHLIESSEN_TOUR, (A.GRUND, RejectionReason.ZEIT))
    dialog = rejection_dialog(_acts(*first, A.ABLEHNEN))

    assert dialog == RejectionDialog(
        RejectionStep.AUSSCHLUSS, rejected_at=AT + timedelta(minutes=3)
    )


def test_the_exclusion_answers_name_their_scope() -> None:
    assert EXCLUSION_ANSWERS == {
        A.AUSSCHLIESSEN_TOUR: RejectionScope.TOUR,
        A.AUSSCHLIESSEN_ALLE: RejectionScope.ALLE,
        A.NICHT_AUSSCHLIESSEN: RejectionScope.KEIN_AUSSCHLUSS,
    }
    assert exclusion_scope(RejectionScope.TOUR) is ExclusionScope.TOUR
    assert exclusion_scope(RejectionScope.ALLE) is ExclusionScope.ALLE
    assert exclusion_scope(RejectionScope.KEIN_AUSSCHLUSS) is None


def test_no_rule_excludes_nothing() -> None:
    assert applicable_exclusion([], TOUR) is None


def test_a_tour_exclusion_holds_for_every_gap_of_that_tour_only() -> None:
    """J75: "Nur diese Tour" covers all gaps of the main tour, recalculated ones included."""
    rules = [ExclusionRule(scope=ExclusionScope.TOUR, tour_id=TOUR)]

    assert applicable_exclusion(rules, TOUR) is ExclusionScope.TOUR
    assert applicable_exclusion(rules, OTHER_TOUR) is None
    assert applicable_exclusion(rules, None) is None


def test_an_exclusion_for_all_vehicles_holds_everywhere_and_wins() -> None:
    rules = [
        ExclusionRule(scope=ExclusionScope.TOUR, tour_id=TOUR),
        ExclusionRule(scope=ExclusionScope.ALLE, tour_id=None),
    ]

    assert applicable_exclusion(rules, TOUR) is ExclusionScope.ALLE
    assert applicable_exclusion(rules, OTHER_TOUR) is ExclusionScope.ALLE
    assert applicable_exclusion(rules, None) is ExclusionScope.ALLE


def test_the_rule_needs_its_tour_exactly_for_the_tour_scope() -> None:
    with pytest.raises(ValueError, match="tour"):
        ExclusionRule(scope=ExclusionScope.TOUR, tour_id=None)
    with pytest.raises(ValueError, match="tour"):
        ExclusionRule(scope=ExclusionScope.ALLE, tour_id=TOUR)


@pytest.mark.parametrize("scope", list(ExclusionScope))
def test_an_excluded_offer_is_discarded_at_stage_zero(scope: ExclusionScope) -> None:
    evaluation = excluded_by_admin(scope)

    assert evaluation.outcome is CandidateOutcome.VERWORFEN
    assert evaluation.discarded_at is CheckStage.EXCLUSION
    (found,) = evaluation.reasons
    assert found.code is ReasonCode.EXCLUDED_BY_ADMIN
    assert found.values == {"scope": scope.value}


def test_an_exclusion_closes_only_candidates_still_open() -> None:
    """J77: shown, held back or ready candidates of the offer go; decisions and orders stay."""
    assert (
        frozenset(
            {CandidateStatus.BEREIT, CandidateStatus.GEMELDET, CandidateStatus.ZURUECKGESTELLT}
        )
        == CLOSED_BY_EXCLUSION
    )
