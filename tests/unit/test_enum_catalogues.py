"""Enumerations match the catalogues in DATA_MODEL 4 exactly (as text with check constraints)."""

from enum import StrEnum

import pytest

from dispo_assistent.audit.schemas import ActorType, AuditEventType
from dispo_assistent.core.schemas import Location, LocationPrecision
from dispo_assistent.db.base import enum_check, enum_values
from dispo_assistent.exchange.schemas import Provider
from dispo_assistent.matching.schemas import (
    CandidateOutcome,
    CandidateStatus,
    ExclusionScope,
    RejectionReason,
    RejectionScope,
)
from dispo_assistent.offers.schemas import DataQualityFlag
from dispo_assistent.persons.schemas import AdminAction, Role
from dispo_assistent.search.schemas import ProfileType, SearchTrigger
from dispo_assistent.telegram.schemas import (
    ActionResult,
    ActionSource,
    NotificationKind,
    NotificationStatus,
)
from dispo_assistent.tours.schemas import (
    GapStatus,
    GapType,
    ReturnChoice,
    StartChoice,
    StopOrigin,
    StopType,
)
from dispo_assistent.vehicles.schemas import BodyType, Equipment, VehicleClass
from dispo_assistent.worker.schemas import JobStatus, JobType

CATALOGUES: dict[type[StrEnum], set[str]] = {
    GapType: {"RUECKFAHRT", "ZULADUNG", "ANFAHRT", "ZWISCHEN_AUFTRAEGEN", "FREIER_TAG"},
    GapStatus: {"OFFEN", "BELEGT", "ERSETZT", "ABGELAUFEN"},
    ReturnChoice: {"KOMPLETT", "EIN_AUFTRAG", "KEIN_AUFTRAG"},  # J43
    ExclusionScope: {"TOUR", "ALLE"},  # DATA_MODEL 3.9
    RejectionScope: {"TOUR", "ALLE", "KEIN_AUSSCHLUSS"},  # DATA_MODEL 3.17
    RejectionReason: {"PREIS", "ZEIT", "STRECKE", "ANBIETER", "SONSTIGES", "OHNE"},  # J30, 3.17
    StartChoice: {"STANDORT", "LETZTER_ENTLADEORT", "HEIMAT"},
    StopType: {"PICKUP", "DELIVERY"},
    StopOrigin: {"HAUPTTOUR", "ZWISCHENTOUR"},
    VehicleClass: {"VAN", "TRUCK", "OTHER"},
    BodyType: {"BOX", "CURTAIN", "PANEL_VAN", "FLATBED", "OTHER"},
    Equipment: {
        "TAIL_LIFT",
        "LOADING_CRANE",
        "ADR",
        "STRAPS",
        "HAND_TRUCK",
        "RAMP",
        "FIRE_EXTINGUISHER",
        "PALLET_JACK",
    },
    SearchTrigger: {"TAKT", "WEITER_SUCHEN", "HAUPTLADUNG", "TOUR_GEAENDERT"},
    ProfileType: {"UMKREIS_PAAR", "PLZ_LEITREGIONEN"},
    Provider: {"mock", "exchange"},
    CandidateStatus: {
        "VERWORFEN",
        "BEREIT",
        "GEMELDET",
        "ZURUECKGESTELLT",
        "UEBERNOMMEN",
        "ABGELEHNT",
        "IN_TOUR",
        "VERGEBEN",
        "ABGELAUFEN",
        "ZURUECKGEZOGEN",  # J71
    },
    CandidateOutcome: {"TREFFER", "PRUEFFALL", "VERWORFEN"},
    DataQualityFlag: {
        "COMPLETE",
        "MISSING_WEIGHT",
        "MISSING_LDM",
        "MISSING_DIMENSIONS",
        "MISSING_PRICE",
        "MISSING_DATES",
        "MISSING_LOCATION",
        "CONTRADICTORY",
        "UNPARSEABLE_FIELD",
        "CURRENCY_UNKNOWN",
        "POSTAL_CODE_PARTIAL",
        "POSTAL_CODE_UNKNOWN",
    },
    NotificationKind: {"TOUR_KOPF", "TREFFER", "PRUEFFALL", "FREIER_TAG", "WOCHE"},
    NotificationStatus: {"PENDING", "SENT", "EDITED", "FAILED"},
    ActorType: {"SYSTEM", "ADMIN", "MITGLIED", "WEB"},
    Role: {"ADMIN", "MITGLIED", "FAHRER"},
    ActionSource: {"TELEGRAM", "WEB"},
    ActionResult: {"APPLIED", "DUPLICATE", "DENIED", "INVALID_STATE"},
    AdminAction: {
        "UEBERNEHMEN",
        "ABLEHNEN",
        "AUSSCHLIESSEN_TOUR",
        "AUSSCHLIESSEN_ALLE",
        "NICHT_AUSSCHLIESSEN",
        "GRUND",
        "IN_TOUR_UEBERNEHMEN",
        "MEHR_ANZEIGEN",
        "WEITER_SUCHEN",
        "VOLL",
        "HAUPTLADUNG_SUCHEN",
        "TOUR_ANLEGEN",
        "TOUR_AENDERN",
        "TOUR_STORNIEREN",
        "FAHRZEUG_ANLEGEN",
        "FAHRZEUG_AENDERN",
        "EINSTELLUNG_AENDERN",
        "NUTZER_VERWALTEN",
        "WOCHE_ABRUFEN",
        "SUCHE_ABBRECHEN",
        "SUCHE_FORTSETZEN",
        "STATUS_ABRUFEN",
        "ZURUECKZIEHEN",  # J44, J71
        "RUECKFAHRT_WAEHLEN",  # J43
        "TAKT_FORTSETZEN",  # J81
        "KONTO_ANLEGEN",  # WP 2.8, J85
        "KONTO_DEAKTIVIEREN",  # J84
        "PASSWORT_ZURUECKSETZEN",  # J83
    },
    JobType: {"SUCHLAUF", "LOESCHUNG", "PLANUNGSZIEL", "CACHE"},
    JobStatus: {"OFFEN", "LAEUFT", "ERLEDIGT", "FEHLER"},
    LocationPrecision: {"POSTAL_CODE", "POSTAL_AREA", "CITY"},
}

AUDIT_EVENT_TYPES = {
    "TOUR_CREATED",
    "TOUR_CHANGED",
    "TOUR_STATUS_CHANGED",
    "GAPS_RECALCULATED",
    "SEARCH_RUN",
    "SEARCH_FAILED",
    "OFFER_SEEN",
    "OFFER_DELETED",
    "CANDIDATE_STATUS_CHANGED",
    "NOTIFICATION_SENT",
    "NOTIFICATION_FAILED",
    "ACTION_APPLIED",
    "ACTION_DUPLICATE",
    "ACTION_DENIED",
    "ACTION_INVALID_STATE",
    "VEHICLE_CHANGED",
    "SETTING_CHANGED",
    "PERMISSION_CHANGED",
    "USER_ADDED",
    "USER_DEACTIVATED",
    "FOREIGN_CHAT_IGNORED",
    "WEB_LOGIN",
    "WEB_LOGIN_FAILED",
    "WEB_LOGOUT",
    "WEB_USER_LOCKED",
}


@pytest.mark.parametrize(
    ("enum", "expected"), list(CATALOGUES.items()), ids=lambda e: getattr(e, "__name__", "")
)
def test_enum_matches_catalogue(enum: type[StrEnum], expected: set[str]) -> None:
    assert set(enum_values(enum)) == expected


def test_audit_event_types_match_data_model_4_6() -> None:
    assert set(enum_values(AuditEventType)) == AUDIT_EVENT_TYPES


def test_enum_check_renders_an_in_list_with_a_stable_name() -> None:
    constraint = enum_check("status", GapStatus)
    assert constraint.name == "status_enum"
    assert str(constraint.sqltext) == "status IN ('OFFEN', 'BELEGT', 'ERSETZT', 'ABGELAUFEN')"


def test_location_is_postal_code_precise_and_forbids_addresses() -> None:
    location = Location(country="DE", postal_code="20095", city="Hamburg")
    assert location.precision is LocationPrecision.POSTAL_CODE
    with pytest.raises(ValueError, match="extra"):
        Location(country="DE", postal_code="20095", street="Musterweg 1")  # type: ignore[call-arg]
    with pytest.raises(ValueError, match="pattern"):
        Location(country="de", postal_code="20095")
