"""Candidate status machine (DATA_MODEL 5.2 plus the re-evaluation of I48, J77 and I99)."""

import pytest

from dispo_assistent.audit.schemas import ActorType
from dispo_assistent.matching.schemas import CandidateOutcome
from dispo_assistent.matching.schemas import CandidateStatus as S
from dispo_assistent.matching.status import (
    InvalidTransition,
    check_transition,
    evaluated_status,
    is_final,
)

SYSTEM = ActorType.SYSTEM
ADMIN = ActorType.ADMIN

ALLOWED = [
    (None, S.VERWORFEN, SYSTEM),
    (None, S.BEREIT, SYSTEM),
    (S.BEREIT, S.GEMELDET, SYSTEM),
    (S.BEREIT, S.ZURUECKGESTELLT, SYSTEM),
    (S.ZURUECKGESTELLT, S.GEMELDET, ADMIN),
    (S.GEMELDET, S.UEBERNOMMEN, ADMIN),
    (S.GEMELDET, S.ABGELEHNT, ADMIN),
    (S.UEBERNOMMEN, S.IN_TOUR, ADMIN),
    (S.UEBERNOMMEN, S.ZURUECKGEZOGEN, ADMIN),  # J44, J71: withdraw the last order (WP 2.5)
    (S.GEMELDET, S.VERGEBEN, SYSTEM),
    (S.ZURUECKGESTELLT, S.VERGEBEN, SYSTEM),
    (S.BEREIT, S.VERGEBEN, SYSTEM),
    (S.GEMELDET, S.ABGELAUFEN, SYSTEM),
    (S.ZURUECKGESTELLT, S.ABGELAUFEN, SYSTEM),
    (S.UEBERNOMMEN, S.ABGELAUFEN, SYSTEM),
    (S.BEREIT, S.ABGELAUFEN, SYSTEM),
    (S.ABGELEHNT, S.BEREIT, SYSTEM),
    # I48: a changed offer is evaluated again while the candidate is the system's own.
    (S.VERWORFEN, S.BEREIT, SYSTEM),
    (S.VERWORFEN, S.VERWORFEN, SYSTEM),
    (S.BEREIT, S.VERWORFEN, SYSTEM),
    (S.BEREIT, S.BEREIT, SYSTEM),
    # J77: the admin's exclusion closes the offer's other open candidates at once (WP 2.6).
    (S.GEMELDET, S.VERWORFEN, SYSTEM),
    (S.ZURUECKGESTELLT, S.VERWORFEN, SYSTEM),
    # I99: a rejected offer that changed but now fails a rule stays rejected, newly evaluated.
    (S.ABGELEHNT, S.ABGELEHNT, SYSTEM),
    # J80 (WP 2.7): after the order was withdrawn, the next search evaluates the offer's
    # candidates at the other vehicles again.
    (S.VERGEBEN, S.BEREIT, SYSTEM),
    (S.VERGEBEN, S.VERWORFEN, SYSTEM),
    # J86 (WP 2.8): after a rule changed, a shown or held-back offer is evaluated again; it
    # keeps its place while it still meets the rules (and leaves with VERWORFEN otherwise).
    (S.GEMELDET, S.GEMELDET, SYSTEM),
    (S.ZURUECKGESTELLT, S.ZURUECKGESTELLT, SYSTEM),
]


@pytest.mark.parametrize(("before", "after", "actor"), ALLOWED)
def test_documented_transitions_are_allowed(before: S | None, after: S, actor: ActorType) -> None:
    check_transition(before, after, actor)


# Stage 2: the person decides in the web app (J65); actor WEB like for tours (I80).
@pytest.mark.parametrize(("before", "after"), [(b, a) for b, a, actor in ALLOWED if actor is ADMIN])
def test_every_decision_of_the_admin_is_allowed_from_the_web_app(
    before: S | None, after: S
) -> None:
    check_transition(before, after, ActorType.WEB)


@pytest.mark.parametrize(
    ("before", "after"), [(b, a) for b, a, actor in ALLOWED if actor is SYSTEM]
)
def test_the_web_app_makes_no_transition_of_the_system(before: S | None, after: S) -> None:
    with pytest.raises(InvalidTransition):
        check_transition(before, after, ActorType.WEB)


@pytest.mark.parametrize(
    ("before", "after", "actor"),
    [
        (S.GEMELDET, S.UEBERNOMMEN, SYSTEM),  # only the admin takes over
        (S.BEREIT, S.GEMELDET, ADMIN),  # only the system reports
        (S.UEBERNOMMEN, S.UEBERNOMMEN, ADMIN),  # a double click changes nothing
        (S.ABGELEHNT, S.UEBERNOMMEN, ADMIN),
        (S.VERWORFEN, S.GEMELDET, SYSTEM),
        (S.IN_TOUR, S.ABGELAUFEN, SYSTEM),
        (None, S.GEMELDET, SYSTEM),
        (S.UEBERNOMMEN, S.ABGELEHNT, ADMIN),  # withdrawing is ZURUECKGEZOGEN (J71)
        (S.IN_TOUR, S.ZURUECKGEZOGEN, ADMIN),  # an order in the tour is confirmed (J44)
        (S.ZURUECKGEZOGEN, S.UEBERNOMMEN, ADMIN),
        (S.UEBERNOMMEN, S.ZURUECKGEZOGEN, SYSTEM),
        (S.GEMELDET, S.UEBERNOMMEN, ActorType.MITGLIED),
        (S.GEMELDET, S.VERWORFEN, ADMIN),  # rejecting is ABGELEHNT, closing by exclusion SYSTEM
        (S.ABGELEHNT, S.VERWORFEN, SYSTEM),  # a rejection stays a rejection (I99)
        (S.ABGELEHNT, S.ABGELEHNT, ADMIN),  # the questions after "Ablehnen" keep the status
        (S.UEBERNOMMEN, S.VERWORFEN, SYSTEM),  # an order is never closed by an exclusion
        (S.VERGEBEN, S.GEMELDET, SYSTEM),  # a given-away offer returns only through an evaluation
        (S.VERGEBEN, S.BEREIT, ADMIN),
        (S.UEBERNOMMEN, S.VERGEBEN, SYSTEM),  # the order itself is never given away
        (S.IN_TOUR, S.VERGEBEN, SYSTEM),
        (S.ABGELEHNT, S.VERGEBEN, SYSTEM),  # a decision stays as it was
        (S.GEMELDET, S.GEMELDET, ADMIN),  # only an evaluation keeps a shown offer (J86)
        (S.GEMELDET, S.BEREIT, SYSTEM),  # a shown offer is not shown a second time
    ],
)
def test_everything_else_raises(before: S | None, after: S, actor: ActorType) -> None:
    with pytest.raises(InvalidTransition, match=after.value):
        check_transition(before, after, actor)


def test_the_error_names_the_transition() -> None:
    with pytest.raises(InvalidTransition) as raised:
        check_transition(S.ABGELEHNT, S.UEBERNOMMEN, ADMIN)
    assert raised.value.before is S.ABGELEHNT
    assert raised.value.after is S.UEBERNOMMEN
    assert raised.value.actor is ADMIN
    assert str(raised.value) == "ABGELEHNT -> UEBERNOMMEN is not allowed for ADMIN"


def test_new_candidates_have_no_before() -> None:
    with pytest.raises(InvalidTransition, match="new -> GEMELDET"):
        check_transition(None, S.GEMELDET, SYSTEM)


@pytest.mark.parametrize(
    ("before", "outcome", "after"),
    [
        (None, CandidateOutcome.TREFFER, S.BEREIT),
        (None, CandidateOutcome.PRUEFFALL, S.BEREIT),
        (None, CandidateOutcome.VERWORFEN, S.VERWORFEN),
        (S.VERWORFEN, CandidateOutcome.TREFFER, S.BEREIT),
        (S.BEREIT, CandidateOutcome.VERWORFEN, S.VERWORFEN),
        # DATA_MODEL 5.2: a rejected offer returns only with a changed hash and the rules met
        (S.ABGELEHNT, CandidateOutcome.PRUEFFALL, S.BEREIT),
        (S.ABGELEHNT, CandidateOutcome.VERWORFEN, S.ABGELEHNT),
        # J80: a given-away offer, evaluated again after the order was withdrawn
        (S.VERGEBEN, CandidateOutcome.TREFFER, S.BEREIT),
        (S.VERGEBEN, CandidateOutcome.VERWORFEN, S.VERWORFEN),
        # J86: a rule changed; shown and held-back offers stay where they are if they still fit
        (S.GEMELDET, CandidateOutcome.TREFFER, S.GEMELDET),
        (S.GEMELDET, CandidateOutcome.PRUEFFALL, S.GEMELDET),
        (S.GEMELDET, CandidateOutcome.VERWORFEN, S.VERWORFEN),
        (S.ZURUECKGESTELLT, CandidateOutcome.TREFFER, S.ZURUECKGESTELLT),
        (S.ZURUECKGESTELLT, CandidateOutcome.VERWORFEN, S.VERWORFEN),
    ],
)
def test_status_after_an_evaluation(before: S | None, outcome: CandidateOutcome, after: S) -> None:
    assert evaluated_status(before, outcome) is after
    check_transition(before, after, SYSTEM)


@pytest.mark.parametrize("status", list(S))
def test_final_statuses(status: S) -> None:
    final = {S.VERWORFEN, S.IN_TOUR, S.VERGEBEN, S.ABGELAUFEN, S.ABGELEHNT, S.ZURUECKGEZOGEN}
    assert is_final(status) is (status in final)
