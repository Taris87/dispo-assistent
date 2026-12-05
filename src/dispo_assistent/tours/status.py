"""Status machine of the main tour (DATA_MODEL 5.1) as data: which transition which actor may make.

Pure. The tour service in the worker checks every change here before it writes the row and its
audit event in one transaction (RULES.md rule 8). A person acts as ADMIN (Telegram, stage 1) or
through the web app (WEB, J61); completing a tour after its last stop window is the system's.
"Weiter suchen" changes no status (DATA_MODEL 5.1) and is therefore not in the table; "Wieder im
Takt suchen" takes a "Voll" back (J81, WP 2.7).
"""

from __future__ import annotations

from collections.abc import Mapping

from dispo_assistent.audit.schemas import ActorType
from dispo_assistent.tours.schemas import TourStatus as S

_PERSON = frozenset({ActorType.ADMIN, ActorType.WEB})
_SYSTEM = frozenset({ActorType.SYSTEM})

TRANSITIONS: Mapping[tuple[S | None, S], frozenset[ActorType]] = {
    (None, S.AKTIV): _PERSON,  # tour confirmed; next_search_at = now
    (S.AKTIV, S.VOLL): _PERSON,  # "Voll"; next_search_at = NULL
    (S.VOLL, S.AKTIV): _PERSON,  # J81: "Wieder im Takt suchen"; next_search_at = now
    (S.AKTIV, S.ABGESCHLOSSEN): _SYSTEM,
    (S.VOLL, S.ABGESCHLOSSEN): _SYSTEM,
    (S.AKTIV, S.STORNIERT): _PERSON,
    (S.VOLL, S.STORNIERT): _PERSON,
}

PLANNED_STATUSES = frozenset({S.AKTIV, S.VOLL})


class InvalidTourTransition(Exception):  # noqa: N818 - "InvalidTransition" from DATA_MODEL 5
    """A status change of a tour the status machine does not allow for this actor."""

    def __init__(self, before: S | None, after: S, actor: ActorType) -> None:
        self.before = before
        self.after = after
        self.actor = actor
        origin = before.value if before is not None else "new"
        super().__init__(f"{origin} -> {after.value} is not allowed for {actor.value}")


def check_tour_transition(before: S | None, after: S, actor: ActorType) -> None:
    """Raise InvalidTourTransition unless `actor` may move a tour from `before` to `after`."""
    if actor not in TRANSITIONS.get((before, after), frozenset()):
        raise InvalidTourTransition(before, after, actor)


def is_planned(status: S) -> bool:
    """Planned tours (AKTIV, VOLL) have gaps and can still be changed or cancelled."""
    return status in PLANNED_STATUSES
