"""Mehrfachtreffer: one offer at several vehicles (ARCHITECTURE 9; DATA_MODEL 5.2; WP 2.7, J80).

Pure. An offer that fits gaps of several vehicles is a candidate at each of them. "Übernehme ich"
at one locks it everywhere: the offer's other open candidates become VERGEBEN and show "vergeben
an <Kennzeichen>". The plate is kept with the reason ALREADY_TAKEN in front of the candidate's
evaluation, so the page needs no other row to name it, also after the order was withdrawn. The
next evaluation after a withdrawal (J80) replaces the reasons as a whole.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from dispo_assistent.matching.reasons import ReasonCode, reason
from dispo_assistent.matching.schemas import CandidateStatus

# Open candidates of the offer that "Übernehme ich" elsewhere gives away; decisions stay.
GIVEN_AWAY = frozenset(
    {CandidateStatus.BEREIT, CandidateStatus.GEMELDET, CandidateStatus.ZURUECKGESTELLT}
)
_TAKEN = ReasonCode.ALREADY_TAKEN.value


def mark_taken(reason_codes: Sequence[Mapping[str, Any]], plate: str) -> list[dict[str, Any]]:
    """The candidate's reasons with ALREADY_TAKEN and the plate in front (one, the latest)."""
    taken = reason(ReasonCode.ALREADY_TAKEN, plate=plate).model_dump(mode="json")
    return [taken, *(dict(found) for found in reason_codes if found.get("code") != _TAKEN)]


def taken_by(reason_codes: Sequence[Mapping[str, Any]]) -> str | None:
    """The plate the offer was given to, or None (never given away, or not readable)."""
    for found in reason_codes:
        if found.get("code") != _TAKEN:
            continue
        values = found.get("values")
        plate = values.get("plate") if isinstance(values, Mapping) else None
        return plate if isinstance(plate, str) else None
    return None
