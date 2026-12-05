"""Start values of the permission table: ADMIN may do everything, MITGLIED and FAHRER nothing."""

from dispo_assistent.persons.permissions import default_permissions
from dispo_assistent.persons.schemas import AdminAction, Role

DOCUMENTED_ACTIONS = {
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
    # "Ab Stufe 2 außerdem" (DATA_MODEL 4.5), WP 2.8; STARTPUNKT_AENDERN follows with stage 3.
    "KONTO_ANLEGEN",
    "KONTO_DEAKTIVIEREN",
    "PASSWORT_ZURUECKSETZEN",
}
# J43, J45 (01.12.2026): stop or resume the search of a gap, status per vehicle.
DECIDED_ACTIONS = {"SUCHE_ABBRECHEN", "SUCHE_FORTSETZEN", "STATUS_ABRUFEN"}
# J43, J44 (WP 2.5): withdraw the last order taken over, choose how the way back is planned.
DECIDED_ACTIONS |= {"ZURUECKZIEHEN", "RUECKFAHRT_WAEHLEN"}
# J81 (WP 2.7): "Wieder im Takt suchen" takes a "Voll" back.
DECIDED_ACTIONS |= {"TAKT_FORTSETZEN"}


def test_admin_action_catalogue_matches_data_model_4_5_and_the_decisions() -> None:
    assert {action.value for action in AdminAction} == DOCUMENTED_ACTIONS | DECIDED_ACTIONS


def test_roles_are_admin_member_and_the_prepared_driver() -> None:
    # J66: FAHRER exists as a value only, without rights and pages, until the driver stage.
    assert {role.value for role in Role} == {"ADMIN", "MITGLIED", "FAHRER"}


def test_defaults_cover_every_role_and_action_exactly_once() -> None:
    defaults = default_permissions()
    pairs = [(entry.role, entry.action) for entry in defaults]
    assert len(pairs) == len(set(pairs))
    assert set(pairs) == {(role, action) for role in Role for action in AdminAction}


def test_admin_is_allowed_everything_and_every_other_role_nothing() -> None:
    for entry in default_permissions():
        assert entry.allowed is (entry.role is Role.ADMIN), (entry.role, entry.action)
