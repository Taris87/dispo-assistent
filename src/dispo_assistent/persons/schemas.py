"""Roles and the action catalogue that permissions are granted for (DATA_MODEL 3.10, 4.5)."""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    ADMIN = "ADMIN"
    MITGLIED = "MITGLIED"
    # J66: prepared as a value only. No rights (every permission row is "no") and no pages
    # until the driver stage; until then the system processes no driver data (H4).
    FAHRER = "FAHRER"


class AdminAction(StrEnum):
    UEBERNEHMEN = "UEBERNEHMEN"
    ABLEHNEN = "ABLEHNEN"
    AUSSCHLIESSEN_TOUR = "AUSSCHLIESSEN_TOUR"
    AUSSCHLIESSEN_ALLE = "AUSSCHLIESSEN_ALLE"
    NICHT_AUSSCHLIESSEN = "NICHT_AUSSCHLIESSEN"
    GRUND = "GRUND"
    IN_TOUR_UEBERNEHMEN = "IN_TOUR_UEBERNEHMEN"
    MEHR_ANZEIGEN = "MEHR_ANZEIGEN"
    WEITER_SUCHEN = "WEITER_SUCHEN"
    VOLL = "VOLL"
    HAUPTLADUNG_SUCHEN = "HAUPTLADUNG_SUCHEN"
    TOUR_ANLEGEN = "TOUR_ANLEGEN"
    TOUR_AENDERN = "TOUR_AENDERN"
    TOUR_STORNIEREN = "TOUR_STORNIEREN"
    FAHRZEUG_ANLEGEN = "FAHRZEUG_ANLEGEN"
    FAHRZEUG_AENDERN = "FAHRZEUG_AENDERN"
    EINSTELLUNG_AENDERN = "EINSTELLUNG_AENDERN"
    NUTZER_VERWALTEN = "NUTZER_VERWALTEN"
    WOCHE_ABRUFEN = "WOCHE_ABRUFEN"
    # J43 / J45: stop or resume the search of a gap until its end point; status per vehicle.
    SUCHE_ABBRECHEN = "SUCHE_ABBRECHEN"
    SUCHE_FORTSETZEN = "SUCHE_FORTSETZEN"
    STATUS_ABRUFEN = "STATUS_ABRUFEN"
    # J43 / J44 (WP 2.5): withdraw the last order taken over; choose how the way back is planned.
    ZURUECKZIEHEN = "ZURUECKZIEHEN"
    RUECKFAHRT_WAEHLEN = "RUECKFAHRT_WAEHLEN"
    # J81 (WP 2.7): "Wieder im Takt suchen" takes a "Voll" back (VOLL -> AKTIV).
    TAKT_FORTSETZEN = "TAKT_FORTSETZEN"
    # DATA_MODEL 4.5, WP 2.8: web accounts. KONTO_ANLEGEN also reactivates an account (J85).
    KONTO_ANLEGEN = "KONTO_ANLEGEN"
    KONTO_DEAKTIVIEREN = "KONTO_DEAKTIVIEREN"
    PASSWORT_ZURUECKSETZEN = "PASSWORT_ZURUECKSETZEN"
