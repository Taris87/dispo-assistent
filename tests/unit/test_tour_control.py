"""What the admin controls at a main tour and its gaps (WP 2.7; J22, J43, J45, J79, J81;
DATA_MODEL 5.1, 5.3; ARCHITECTURE 10): which control is possible in which state."""

from __future__ import annotations

import pytest

from dispo_assistent.persons.schemas import AdminAction
from dispo_assistent.tours.control import (
    ALREADY_FULL,
    ALREADY_STOPPED,
    GAP_NOT_OPEN,
    NOT_FULL,
    NOT_STOPPED,
    NOTHING_HELD,
    SEARCH_PENDING,
    TOUR_NOT_PLANNED,
    VEHICLE_INACTIVE,
    TourControl,
    gap_problem,
    tour_problem,
)
from dispo_assistent.tours.schemas import GapStatus, TourStatus

C = TourControl
ON_TOUR = (C.WEITER_SUCHEN, C.VOLL, C.TAKT_FORTSETZEN, C.MEHR_ANZEIGEN)
ON_GAP = (C.SUCHE_ABBRECHEN, C.SUCHE_FORTSETZEN)


def test_every_control_is_an_admin_action_with_its_own_right() -> None:
    assert {control.action for control in C} == {
        AdminAction.WEITER_SUCHEN,
        AdminAction.VOLL,
        AdminAction.TAKT_FORTSETZEN,
        AdminAction.MEHR_ANZEIGEN,
        AdminAction.SUCHE_ABBRECHEN,
        AdminAction.SUCHE_FORTSETZEN,
    }
    assert {control for control in C if control.on_gap} == set(ON_GAP)


def test_only_voll_and_wieder_im_takt_change_the_tour_status() -> None:
    """DATA_MODEL 5.1: "Weiter suchen" changes no status; J81 adds VOLL -> AKTIV."""
    assert {control: control.after for control in C if control.after is not None} == {
        C.VOLL: TourStatus.VOLL,
        C.TAKT_FORTSETZEN: TourStatus.AKTIV,
    }


# --- at the tour --------------------------------------------------------------------------------


@pytest.mark.parametrize("control", ON_TOUR)
@pytest.mark.parametrize("status", [TourStatus.ABGESCHLOSSEN, TourStatus.STORNIERT])
def test_a_finished_or_cancelled_tour_is_not_controlled(
    control: TourControl, status: TourStatus
) -> None:
    assert tour_problem(control, status, held=5) == TOUR_NOT_PLANNED


@pytest.mark.parametrize("status", [TourStatus.AKTIV, TourStatus.VOLL])
def test_weiter_suchen_runs_once_also_when_the_tour_is_full(status: TourStatus) -> None:
    assert tour_problem(C.WEITER_SUCHEN, status) is None


def test_weiter_suchen_waits_for_a_search_already_requested() -> None:
    assert tour_problem(C.WEITER_SUCHEN, TourStatus.AKTIV, search_pending=True) == SEARCH_PENDING


def test_weiter_suchen_needs_an_active_vehicle() -> None:
    """I73: a tour of an inactive vehicle is not searched; the inactive vehicle comes first."""
    assert (
        tour_problem(C.WEITER_SUCHEN, TourStatus.VOLL, vehicle_active=False, search_pending=True)
        == VEHICLE_INACTIVE
    )


def test_voll_only_for_an_active_tour() -> None:
    assert tour_problem(C.VOLL, TourStatus.AKTIV) is None
    assert tour_problem(C.VOLL, TourStatus.VOLL) == ALREADY_FULL


def test_wieder_im_takt_only_for_a_full_tour() -> None:
    assert tour_problem(C.TAKT_FORTSETZEN, TourStatus.VOLL) is None
    assert tour_problem(C.TAKT_FORTSETZEN, TourStatus.AKTIV) == NOT_FULL


@pytest.mark.parametrize("status", [TourStatus.AKTIV, TourStatus.VOLL])
def test_mehr_anzeigen_needs_held_back_hits(status: TourStatus) -> None:
    assert tour_problem(C.MEHR_ANZEIGEN, status, held=1) is None
    assert tour_problem(C.MEHR_ANZEIGEN, status, held=0) == NOTHING_HELD


def test_voll_and_mehr_anzeigen_do_not_care_about_the_vehicle_or_a_pending_search() -> None:
    assert tour_problem(C.VOLL, TourStatus.AKTIV, vehicle_active=False, search_pending=True) is None
    assert tour_problem(C.MEHR_ANZEIGEN, TourStatus.AKTIV, vehicle_active=False, held=2) is None


@pytest.mark.parametrize("control", ON_GAP)
def test_a_gap_control_is_not_a_tour_control(control: TourControl) -> None:
    with pytest.raises(ValueError, match=control.value):
        tour_problem(control, TourStatus.AKTIV)


# --- at a gap (J43, J45) ------------------------------------------------------------------------


def test_the_search_of_an_open_gap_stops_and_resumes() -> None:
    assert gap_problem(C.SUCHE_ABBRECHEN, GapStatus.OFFEN, stopped=False) is None
    assert gap_problem(C.SUCHE_FORTSETZEN, GapStatus.OFFEN, stopped=True) is None


def test_a_second_click_on_the_same_toggle_changes_nothing() -> None:
    assert gap_problem(C.SUCHE_ABBRECHEN, GapStatus.OFFEN, stopped=True) == ALREADY_STOPPED
    assert gap_problem(C.SUCHE_FORTSETZEN, GapStatus.OFFEN, stopped=False) == NOT_STOPPED


@pytest.mark.parametrize("control", ON_GAP)
@pytest.mark.parametrize("status", [GapStatus.BELEGT, GapStatus.ERSETZT, GapStatus.ABGELAUFEN])
@pytest.mark.parametrize("stopped", [False, True])
def test_only_an_open_gap_is_searched(
    control: TourControl, status: GapStatus, stopped: bool
) -> None:
    assert gap_problem(control, status, stopped=stopped) == GAP_NOT_OPEN


@pytest.mark.parametrize("control", ON_TOUR)
def test_a_tour_control_is_not_a_gap_control(control: TourControl) -> None:
    with pytest.raises(ValueError, match=control.value):
        gap_problem(control, GapStatus.OFFEN, stopped=False)
