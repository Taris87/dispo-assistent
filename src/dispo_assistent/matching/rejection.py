"""After "Ablehnen": the questions "Ausschließen?" and "Grund", and which exclusion applies to a
gap (WP 2.6; J30, J75 to J78; ARCHITECTURE 5, 8, 11.2; DATA_MODEL 3.9, 3.17, 5.2).

Pure. The state of the questions is not stored on the candidate: it follows from the applied
actions of the candidate in their order (`admin_actions`, DATA_MODEL 3.12). Only the part after
the last "Ablehnen" counts, because a rejected offer that changed comes back (DATA_MODEL 5.2) and
can be rejected again. The order is fixed: first "Ausschließen?" (Nur diese Tour, Alle Fahrzeuge,
Nein), then the optional reason (Preis, Zeit, Strecke, Anbieter, Sonstiges, Überspringen); each
question is answered once.

An exclusion holds until its offer is deleted. "Nur diese Tour" covers every gap of the main
tour, also the gaps derived again after "Übernehme ich", "Zurückziehen" or a changed tour (J75);
"Alle Fahrzeuge" covers every gap. "Nein" excludes nothing: the rejected candidate of that gap
comes back only with a changed content hash, a new gap is evaluated as usual (J76).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from dispo_assistent.matching.schemas import (
    CandidateStatus,
    ExclusionRule,
    ExclusionScope,
    RejectionReason,
    RejectionScope,
)
from dispo_assistent.persons.schemas import AdminAction

# The answers to "Ausschließen?" and what `rejection_stats.scope` records for them.
EXCLUSION_ANSWERS: Mapping[AdminAction, RejectionScope] = {
    AdminAction.AUSSCHLIESSEN_TOUR: RejectionScope.TOUR,
    AdminAction.AUSSCHLIESSEN_ALLE: RejectionScope.ALLE,
    AdminAction.NICHT_AUSSCHLIESSEN: RejectionScope.KEIN_AUSSCHLUSS,
}
DIALOG_ACTIONS = frozenset({AdminAction.ABLEHNEN, *EXCLUSION_ANSWERS, AdminAction.GRUND})

# J77: an exclusion closes the offer's candidates that are still open in its scope at once.
CLOSED_BY_EXCLUSION = frozenset(
    {CandidateStatus.BEREIT, CandidateStatus.GEMELDET, CandidateStatus.ZURUECKGESTELLT}
)


class RejectionStep(StrEnum):
    AUSSCHLUSS = "AUSSCHLUSS"  # "Ausschließen?" waits for an answer
    GRUND = "GRUND"  # the optional reason waits
    FERTIG = "FERTIG"  # both questions answered


@dataclass(frozen=True)
class DialogAction:
    """An applied action of the candidate: what, when, and for "Grund" which reason."""

    action: AdminAction
    at: datetime
    reason: RejectionReason | None = None


@dataclass(frozen=True)
class RejectionDialog:
    step: RejectionStep
    rejected_at: datetime  # the last "Ablehnen": its Berlin day is the day of the statistics
    scope: RejectionScope = RejectionScope.KEIN_AUSSCHLUSS
    reason: RejectionReason = RejectionReason.OHNE

    def allows(self, action: AdminAction) -> bool:
        """Whether `action` answers the question that waits now."""
        if self.step is RejectionStep.AUSSCHLUSS:
            return action in EXCLUSION_ANSWERS
        return self.step is RejectionStep.GRUND and action is AdminAction.GRUND


def rejection_dialog(applied: Sequence[DialogAction]) -> RejectionDialog | None:
    """The questions after the last "Ablehnen" of `applied` (in their order); None if the
    candidate was never rejected. Answers out of order or given twice change nothing."""
    starts = [index for index, item in enumerate(applied) if item.action is AdminAction.ABLEHNEN]
    if not starts:
        return None
    rejected = applied[starts[-1]]
    dialog = RejectionDialog(RejectionStep.AUSSCHLUSS, rejected_at=rejected.at)
    for item in applied[starts[-1] + 1 :]:
        if not dialog.allows(item.action):
            continue
        if dialog.step is RejectionStep.AUSSCHLUSS:
            dialog = RejectionDialog(
                RejectionStep.GRUND, rejected.at, scope=EXCLUSION_ANSWERS[item.action]
            )
        else:
            dialog = RejectionDialog(
                RejectionStep.FERTIG,
                rejected.at,
                scope=dialog.scope,
                reason=item.reason or RejectionReason.OHNE,
            )
    return dialog


def exclusion_scope(scope: RejectionScope) -> ExclusionScope | None:
    """The exclusion an answer stores; "Nein" stores none."""
    if scope is RejectionScope.KEIN_AUSSCHLUSS:
        return None
    return ExclusionScope(scope.value)


def applicable_exclusion(
    rules: Iterable[ExclusionRule], tour_id: uuid.UUID | None
) -> ExclusionScope | None:
    """The exclusion of an offer that holds for a gap of `tour_id` (J75); "Alle Fahrzeuge" wins."""
    scopes = {
        rule.scope
        for rule in rules
        if rule.scope is ExclusionScope.ALLE or (tour_id is not None and rule.tour_id == tour_id)
    }
    if ExclusionScope.ALLE in scopes:
        return ExclusionScope.ALLE
    return ExclusionScope.TOUR if scopes else None
