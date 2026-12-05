"""Status machine of the main tour (DATA_MODEL 5.1): which transition which actor may make."""

from __future__ import annotations

import pytest

from dispo_assistent.audit.schemas import ActorType
from dispo_assistent.tours.schemas import TourStatus as S
from dispo_assistent.tours.status import (
    TRANSITIONS,
    InvalidTourTransition,
    check_tour_transition,
    is_planned,
)

PEOPLE = (ActorType.ADMIN, ActorType.WEB)


@pytest.mark.parametrize("actor", PEOPLE)
def test_a_person_confirms_a_new_tour_as_active(actor: ActorType) -> None:
    check_tour_transition(None, S.AKTIV, actor)


@pytest.mark.parametrize("actor", PEOPLE)
@pytest.mark.parametrize("before", [S.AKTIV, S.VOLL])
def test_a_person_cancels_a_planned_tour(before: S, actor: ActorType) -> None:
    check_tour_transition(before, S.STORNIERT, actor)


@pytest.mark.parametrize("actor", PEOPLE)
def test_a_person_marks_an_active_tour_full(actor: ActorType) -> None:
    check_tour_transition(S.AKTIV, S.VOLL, actor)


@pytest.mark.parametrize("actor", PEOPLE)
def test_a_person_resumes_the_takt_of_a_full_tour(actor: ActorType) -> None:
    """J81 (WP 2.7): "Wieder im Takt suchen" takes a mistaken "Voll" back."""
    check_tour_transition(S.VOLL, S.AKTIV, actor)


def test_the_system_neither_fills_a_tour_nor_resumes_its_takt() -> None:
    for before, after in ((S.AKTIV, S.VOLL), (S.VOLL, S.AKTIV)):
        with pytest.raises(InvalidTourTransition):
            check_tour_transition(before, after, ActorType.SYSTEM)


@pytest.mark.parametrize("actor", PEOPLE)
def test_full_and_active_do_not_repeat(actor: ActorType) -> None:
    for status in (S.AKTIV, S.VOLL):
        with pytest.raises(InvalidTourTransition):
            check_tour_transition(status, status, actor)


@pytest.mark.parametrize("before", [S.AKTIV, S.VOLL])
def test_only_the_system_completes_a_tour(before: S) -> None:
    check_tour_transition(before, S.ABGESCHLOSSEN, ActorType.SYSTEM)
    for actor in PEOPLE:
        with pytest.raises(InvalidTourTransition):
            check_tour_transition(before, S.ABGESCHLOSSEN, actor)


@pytest.mark.parametrize("before", [S.STORNIERT, S.ABGESCHLOSSEN])
@pytest.mark.parametrize("after", list(S))
def test_a_cancelled_or_completed_tour_never_changes_again(before: S, after: S) -> None:
    for actor in ActorType:
        with pytest.raises(InvalidTourTransition):
            check_tour_transition(before, after, actor)


def test_the_system_neither_creates_nor_cancels_a_tour() -> None:
    with pytest.raises(InvalidTourTransition):
        check_tour_transition(None, S.AKTIV, ActorType.SYSTEM)
    with pytest.raises(InvalidTourTransition):
        check_tour_transition(S.AKTIV, S.STORNIERT, ActorType.SYSTEM)


def test_a_member_may_do_nothing() -> None:
    for before, after in TRANSITIONS:
        with pytest.raises(InvalidTourTransition):
            check_tour_transition(before, after, ActorType.MITGLIED)


def test_the_error_names_the_transition() -> None:
    with pytest.raises(InvalidTourTransition) as caught:
        check_tour_transition(S.STORNIERT, S.AKTIV, ActorType.WEB)
    assert (caught.value.before, caught.value.after) == (S.STORNIERT, S.AKTIV)
    assert str(caught.value) == "STORNIERT -> AKTIV is not allowed for WEB"


def test_only_active_and_full_tours_are_planned() -> None:
    assert {status for status in S if is_planned(status)} == {S.AKTIV, S.VOLL}
