"""Candidate status machine (DATA_MODEL 5.2) as data: which transition which actor may make.

Pure. The candidate service in the worker checks every change here before it writes the row and
its audit event in one transaction (RULES.md rule 8). I48 adds the re-evaluation of a changed
offer while the candidate is still the system's own (VERWORFEN, BEREIT), WP 2.6 the closing by an
exclusion (J77) and the re-evaluation of a rejected offer (I99), WP 2.7 the re-evaluation of a
given-away offer after its order was withdrawn (J80), WP 2.8 the re-evaluation of a shown or
held-back offer after a rule changed (J86). A person decides as ADMIN
(Telegram, stage 1) or through the web app (WEB, J65), like for tours (I80).
"""

from __future__ import annotations

from collections.abc import Mapping

from dispo_assistent.audit.schemas import ActorType
from dispo_assistent.matching.schemas import CandidateOutcome
from dispo_assistent.matching.schemas import CandidateStatus as S

_SYSTEM = frozenset({ActorType.SYSTEM})
_ADMIN = frozenset({ActorType.ADMIN, ActorType.WEB})

TRANSITIONS: Mapping[tuple[S | None, S], frozenset[ActorType]] = {
    (None, S.VERWORFEN): _SYSTEM,
    (None, S.BEREIT): _SYSTEM,
    (S.BEREIT, S.GEMELDET): _SYSTEM,
    (S.BEREIT, S.ZURUECKGESTELLT): _SYSTEM,
    (S.ZURUECKGESTELLT, S.GEMELDET): _ADMIN,
    (S.GEMELDET, S.UEBERNOMMEN): _ADMIN,
    (S.GEMELDET, S.ABGELEHNT): _ADMIN,
    (S.UEBERNOMMEN, S.IN_TOUR): _ADMIN,
    (S.UEBERNOMMEN, S.ZURUECKGEZOGEN): _ADMIN,  # J44, J71: withdraw the last order taken over
    (S.BEREIT, S.VERGEBEN): _SYSTEM,
    (S.GEMELDET, S.VERGEBEN): _SYSTEM,
    (S.ZURUECKGESTELLT, S.VERGEBEN): _SYSTEM,
    (S.BEREIT, S.ABGELAUFEN): _SYSTEM,
    (S.GEMELDET, S.ABGELAUFEN): _SYSTEM,
    (S.ZURUECKGESTELLT, S.ABGELAUFEN): _SYSTEM,
    (S.UEBERNOMMEN, S.ABGELAUFEN): _SYSTEM,
    (S.ABGELEHNT, S.BEREIT): _SYSTEM,
    (S.VERWORFEN, S.BEREIT): _SYSTEM,
    (S.VERWORFEN, S.VERWORFEN): _SYSTEM,
    (S.BEREIT, S.VERWORFEN): _SYSTEM,
    (S.BEREIT, S.BEREIT): _SYSTEM,
    # J77: the admin's exclusion closes the offer's other open candidates in its scope at once.
    (S.GEMELDET, S.VERWORFEN): _SYSTEM,
    (S.ZURUECKGESTELLT, S.VERWORFEN): _SYSTEM,
    # I99: a rejected offer that changed but fails a rule now stays rejected, newly evaluated.
    (S.ABGELEHNT, S.ABGELEHNT): _SYSTEM,
    # J80: the order was withdrawn; the next search evaluates the offer at the others again.
    (S.VERGEBEN, S.BEREIT): _SYSTEM,
    (S.VERGEBEN, S.VERWORFEN): _SYSTEM,
    # J86: a rule changed; a shown or held-back offer that still fits keeps its place.
    (S.GEMELDET, S.GEMELDET): _SYSTEM,
    (S.ZURUECKGESTELLT, S.ZURUECKGESTELLT): _SYSTEM,
}
# Shown or held back: an evaluation after a rule change keeps them where they are (J86).
_KEPT_WHEN_FITTING = frozenset({S.GEMELDET, S.ZURUECKGESTELLT})

FINAL_STATUSES = frozenset(
    {S.VERWORFEN, S.IN_TOUR, S.VERGEBEN, S.ABGELAUFEN, S.ABGELEHNT, S.ZURUECKGEZOGEN}
)


class InvalidTransition(Exception):  # noqa: N818 - name from DATA_MODEL 5
    """A status change the status machine does not allow for this actor."""

    def __init__(self, before: S | None, after: S, actor: ActorType) -> None:
        self.before = before
        self.after = after
        self.actor = actor
        origin = before.value if before is not None else "new"
        super().__init__(f"{origin} -> {after.value} is not allowed for {actor.value}")


def check_transition(before: S | None, after: S, actor: ActorType) -> None:
    """Raise InvalidTransition unless `actor` may move a candidate from `before` to `after`."""
    if actor not in TRANSITIONS.get((before, after), frozenset()):
        raise InvalidTransition(before, after, actor)


def evaluated_status(before: S | None, outcome: CandidateOutcome) -> S:
    """The status an evaluation gives (I48): a hit or review case is BEREIT, a discarded offer
    VERWORFEN; a rejected one stays ABGELEHNT unless it meets the rules again (DATA_MODEL 5.2,
    I99); a shown or held-back one stays where it is while it still fits (J86)."""
    if outcome is not CandidateOutcome.VERWORFEN:
        return before if before in _KEPT_WHEN_FITTING else S.BEREIT
    return S.ABGELEHNT if before is S.ABGELEHNT else S.VERWORFEN


def is_final(status: S) -> bool:
    """End states (DATA_MODEL 5.2); ABGELEHNT can only return through a changed offer, VERGEBEN
    only through an evaluation after its order was withdrawn (J80)."""
    return status in FINAL_STATUSES
