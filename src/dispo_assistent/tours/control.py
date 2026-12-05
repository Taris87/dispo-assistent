"""What the admin controls at a main tour and its gaps (WP 2.7; J22, J43, J45, J79, J81;
DATA_MODEL 5.1, 5.3; ARCHITECTURE 10, 11.2).

Pure. The use case in the worker (`worker.tour_control`) reads the state under row locks and
asks here whether the control is possible; the answer names why not, as the payload `reason` of
INVALID_STATE in `admin_actions`.

- "Weiter suchen": one search run now, also when the tour is VOLL; it changes no status
  (DATA_MODEL 5.1). Not twice while one waits, and not for an inactive vehicle (I73).
- "Voll": AKTIV -> VOLL, the Takt stops. "Wieder im Takt suchen": VOLL -> AKTIV (J81).
- "Mehr anzeigen": the next N held-back hits of the tour (J79).
- "Suche abbrechen" and "fortsetzen" for an open gap until its end point (J43, J45).

A finished or cancelled tour is controlled no more. Hits shown at a full tour stay decidable:
the dispatcher decides (J73).
"""

from __future__ import annotations

from enum import StrEnum

from dispo_assistent.persons.schemas import AdminAction
from dispo_assistent.tours.schemas import GapStatus, TourStatus
from dispo_assistent.tours.status import is_planned

# Why a control is not possible now (payload `reason` of INVALID_STATE).
TOUR_NOT_PLANNED = "TOUR_NOT_PLANNED"  # the tour is finished or cancelled
ALREADY_FULL = "ALREADY_FULL"  # "Voll" for a tour that is full already
NOT_FULL = "NOT_FULL"  # "Wieder im Takt suchen" for a tour that is not full
SEARCH_PENDING = "SEARCH_PENDING"  # "Weiter suchen" waits for the worker already
VEHICLE_INACTIVE = "VEHICLE_INACTIVE"  # an inactive vehicle is not searched (I73)
NOTHING_HELD = "NOTHING_HELD"  # "Mehr anzeigen" without held-back hits
GAP_NOT_OPEN = "GAP_NOT_OPEN"  # the gap is taken, replaced or expired
ALREADY_STOPPED = "ALREADY_STOPPED"  # the search of the gap is stopped already
NOT_STOPPED = "NOT_STOPPED"  # the search of the gap runs already


class TourControl(StrEnum):
    WEITER_SUCHEN = "WEITER_SUCHEN"
    VOLL = "VOLL"
    TAKT_FORTSETZEN = "TAKT_FORTSETZEN"
    MEHR_ANZEIGEN = "MEHR_ANZEIGEN"
    SUCHE_ABBRECHEN = "SUCHE_ABBRECHEN"
    SUCHE_FORTSETZEN = "SUCHE_FORTSETZEN"

    @property
    def action(self) -> AdminAction:
        return AdminAction(self.value)

    @property
    def on_gap(self) -> bool:
        """Stop and resume act on one gap; the others on the tour."""
        return self in (TourControl.SUCHE_ABBRECHEN, TourControl.SUCHE_FORTSETZEN)

    @property
    def after(self) -> TourStatus | None:
        """The tour's new status, or None when the control changes no status."""
        return _AFTER.get(self)


_AFTER = {TourControl.VOLL: TourStatus.VOLL, TourControl.TAKT_FORTSETZEN: TourStatus.AKTIV}


def tour_problem(
    control: TourControl,
    status: TourStatus,
    *,
    vehicle_active: bool = True,
    search_pending: bool = False,
    held: int = 0,
) -> str | None:
    """Why `control` is not possible at a tour in `status`, or None. `held` counts the tour's
    held-back hits, `search_pending` a "Weiter suchen" that waits for the worker."""
    if control.on_gap:
        raise ValueError(f"{control.value} acts on a gap")
    if not is_planned(status):
        return TOUR_NOT_PLANNED
    if control is TourControl.VOLL:
        return None if status is TourStatus.AKTIV else ALREADY_FULL
    if control is TourControl.TAKT_FORTSETZEN:
        return None if status is TourStatus.VOLL else NOT_FULL
    if control is TourControl.WEITER_SUCHEN:
        if not vehicle_active:
            return VEHICLE_INACTIVE
        return SEARCH_PENDING if search_pending else None
    return None if held > 0 else NOTHING_HELD


def gap_problem(control: TourControl, status: GapStatus, *, stopped: bool) -> str | None:
    """Why stopping or resuming the search of a gap is not possible, or None."""
    if not control.on_gap:
        raise ValueError(f"{control.value} acts on a tour")
    if status is not GapStatus.OFFEN:
        return GAP_NOT_OPEN
    if control is TourControl.SUCHE_ABBRECHEN:
        return ALREADY_STOPPED if stopped else None
    return None if stopped else NOT_STOPPED
