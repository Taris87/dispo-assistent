"""Job enumerations (DATA_MODEL 3.16)."""

from __future__ import annotations

from enum import StrEnum


class JobType(StrEnum):
    SUCHLAUF = "SUCHLAUF"
    LOESCHUNG = "LOESCHUNG"
    PLANUNGSZIEL = "PLANUNGSZIEL"
    CACHE = "CACHE"


class JobStatus(StrEnum):
    OFFEN = "OFFEN"
    LAEUFT = "LAEUFT"
    ERLEDIGT = "ERLEDIGT"
    FEHLER = "FEHLER"
