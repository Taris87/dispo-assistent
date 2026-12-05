"""Search-run enumerations (DATA_MODEL 3.5)."""

from __future__ import annotations

from enum import StrEnum


class SearchTrigger(StrEnum):
    TAKT = "TAKT"
    WEITER_SUCHEN = "WEITER_SUCHEN"
    HAUPTLADUNG = "HAUPTLADUNG"
    TOUR_GEAENDERT = "TOUR_GEAENDERT"


class ProfileType(StrEnum):
    UMKREIS_PAAR = "UMKREIS_PAAR"
    PLZ_LEITREGIONEN = "PLZ_LEITREGIONEN"


class ProfileSkipReason(StrEnum):
    """Why a gap gets no search (no request is sent to the exchange)."""

    COUNTRY_NOT_ALLOWED = "COUNTRY_NOT_ALLOWED"  # start or end outside the vehicle's countries
    OUTSIDE_HORIZON = "OUTSIDE_HORIZON"  # the gap's dates do not meet the search horizon
