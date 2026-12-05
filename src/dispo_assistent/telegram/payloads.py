"""Callback payloads of the buttons: only an action code and an id (ARCHITECTURE 11.3, T5).

Anything that does not match the strict pattern is rejected; what the payload names is then
checked again on the server (existence, message, permission, state).
"""

from __future__ import annotations

import re
import uuid
from enum import StrEnum

from dispo_assistent.persons.schemas import AdminAction


class CallbackAction(StrEnum):
    UEBERNEHMEN = "u"  # candidate
    ABLEHNEN = "a"  # candidate
    SUCHE_ABBRECHEN = "s"  # gap
    SUCHE_FORTSETZEN = "r"  # gap

    @property
    def admin_action(self) -> AdminAction:
        return AdminAction[self.name]


_PAYLOAD = re.compile(r"([uasr]):([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})")


def encode_callback(action: CallbackAction, target: uuid.UUID) -> str:
    return f"{action.value}:{target}"


def decode_callback(data: str | None) -> tuple[CallbackAction, uuid.UUID] | None:
    """The action and target id, or None for anything that is not exactly our format."""
    if data is None:
        return None
    match = _PAYLOAD.fullmatch(data)
    if match is None:
        return None
    return CallbackAction(match.group(1)), uuid.UUID(match.group(2))
