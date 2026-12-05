"""The settings form of the web app (WP 2.8; mockup "Einstellungen"; J82).

Which key shows in which part of the page, with label, unit and help text; reading the submitted
form into changes; values as text for the inputs and for display. Here only the form is checked
(a number field must hold a number); whether a value fits its key decides its definition in the
use case (`worker.setting_changes`). For a vehicle or a tour an empty field means "no own value",
so the general value applies again (I113); the general value itself cannot be empty.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from starlette.datastructures import ImmutableMultiDict

from dispo_assistent.settings.definitions import SETTING_DEFINITIONS, german_number
from dispo_assistent.settings.schemas import AfterLoadingDay, SettingScope
from dispo_assistent.tours.schemas import GapType
from dispo_assistent.worker.setting_changes import SettingChange
from dispo_assistent.worker.setting_preview import PREVIEW_KEYS


class Kind(StrEnum):
    WHOLE = "WHOLE"  # whole number (minutes, days, cm, hours, count)
    DECIMAL = "DECIMAL"  # km, percent
    BOOL = "BOOL"
    WEEKDAYS = "WEEKDAYS"
    GAP_TYPES = "GAP_TYPES"
    WEIGHTS = "WEIGHTS"
    FIXED = "FIXED"  # shown only (J65, J82)


@dataclass(frozen=True)
class FieldSpec:
    key: str
    label: str
    unit: str
    help: str
    kind: Kind
    group: str

    @property
    def preview(self) -> bool:
        return self.key in PREVIEW_KEYS


@dataclass(frozen=True)
class Group:
    id: str
    title: str
    sub: str


GROUPS = (
    Group("suche", "Suche & Filter", "Puffer, Umweg und Korridor mit Vorschau"),
    Group("planung", "Planung", "Horizont, Einsatztage, Arbeitstag und Lücken"),
    Group("regeln", "Regeln", "Ausschlüsse, Prüfhinweise und Rangfolge"),
    Group("telegram", "Telegram", "Seit der Web-App ohne Wirkung (J65); nur zur Ansicht"),
)

SPECS: tuple[FieldSpec, ...] = (
    FieldSpec(
        "gaps.start_buffer_min",
        "Puffer nach Entladung",
        "min",
        "Zeit zwischen Entladung und nächstem Auftrag, damit der Fahrer ohne Zeitdruck fährt. "
        "Eine Änderung berechnet die Lücken sofort neu.",
        Kind.WHOLE,
        "suche",
    ),
    FieldSpec(
        "time.pickup_buffer_min",
        "Puffer vor Ladeschluss",
        "min",
        "So viel Luft muss bis zum Ende eines Ladefensters bleiben, sonst wird es ein Prüffall; "
        "gilt auch vor der Beladung der nächsten Haupttour.",
        Kind.WHOLE,
        "suche",
    ),
    FieldSpec(
        "time.delivery_buffer_min",
        "Puffer vor Lieferschluss",
        "min",
        "So viel Luft muss bis zum Ende eines Lieferfensters bleiben, sonst wird es ein Prüffall.",
        Kind.WHOLE,
        "suche",
    ),
    FieldSpec(
        "detour.max_km",
        "Maximaler Umweg",
        "km",
        "Angebote mit größerem Umweg werden verworfen und nicht angezeigt.",
        Kind.DECIMAL,
        "suche",
    ),
    FieldSpec(
        "detour.max_percent",
        "Maximaler Umweg in Prozent",
        "%",
        "Bezogen auf die Strecke der Lücke; beide Grenzen gelten.",
        Kind.DECIMAL,
        "suche",
    ),
    FieldSpec(
        "corridor.max_distance_km",
        "Breite Suchkorridor",
        "km",
        "Abstand links und rechts der Route, in dem Lade- und Entladeort liegen dürfen.",
        Kind.DECIMAL,
        "suche",
    ),
    FieldSpec(
        "search.area_radius_km",
        "Suchradius um Start und Ziel",
        "km",
        "Umkreis, in dem die Frachtbörse um den Beginn und das Ende einer Lücke sucht "
        "(höchstens 200 km).",
        Kind.DECIMAL,
        "suche",
    ),
    FieldSpec(
        "search.interval_min",
        "Suchintervall",
        "min",
        "Wie oft die Frachtsuche je Haupttour automatisch läuft.",
        Kind.WHOLE,
        "suche",
    ),
    FieldSpec(
        "notify.results_per_run",
        "Treffer je Fahrzeug und Suchlauf",
        "",
        "So viele beste Treffer zeigt die Übersicht je Fahrzeug und Lauf; Prüffälle immer, der "
        "Rest über „Mehr anzeigen“.",
        Kind.WHOLE,
        "suche",
    ),
    FieldSpec(
        "search.horizon_days",
        "Suchhorizont",
        "Tage",
        "So weit voraus sucht das System Angebote.",
        Kind.WHOLE,
        "planung",
    ),
    FieldSpec(
        "planning.target_days",
        "Planungsziel",
        "Tage",
        "So viele Tage im Voraus sollen fest geplant sein (Abdeckung in der Übersicht).",
        Kind.WHOLE,
        "planung",
    ),
    FieldSpec(
        "planning.working_days",
        "Einsatztage",
        "",
        "Gilt für Fahrzeuge ohne eigene Einsatztage.",
        Kind.WEEKDAYS,
        "planung",
    ),
    FieldSpec(
        "planning.workday_min",
        "Länge des Arbeitstags",
        "min",
        "Ab dem ersten Stopp des Tages; darüber wird ein Treffer ein Prüffall (Überstunden "
        "sind möglich).",
        Kind.WHOLE,
        "planung",
    ),
    FieldSpec(
        "planning.min_remaining_min",
        "Mindest-Restzeit am Tag",
        "min",
        "Bleibt weniger, wird eine weitere Tour am selben Tag ein Prüffall.",
        Kind.WHOLE,
        "planung",
    ),
    FieldSpec(
        "gaps.default_types",
        "Standard-Lückentypen",
        "",
        "Für Haupttouren ohne eigene Auswahl. In Stufe 2 wird nur die Rückfahrt gesucht. Eine "
        "Änderung berechnet die Lücken sofort neu.",
        Kind.GAP_TYPES,
        "planung",
    ),
    FieldSpec(
        "rules.exclude_dangerous_goods",
        "Gefahrgut ausschließen",
        "",
        "Angebote mit Gefahrgut werden verworfen, solange die ADR-Ausrüstung offen ist.",
        Kind.BOOL,
        "regeln",
    ),
    FieldSpec(
        "rules.height_check_cm",
        "Höhe mit Prüfhinweis ab",
        "cm",
        "Ab dieser Ladungshöhe wird ein Treffer ein Prüffall.",
        Kind.WHOLE,
        "regeln",
    ),
    FieldSpec(
        "rank.weights",
        "Gewichte der Rangfolge",
        "",
        "Umweg und Erlös je km, je 0 bis 1; die Rangfolge nutzt in Stufe 2 nur den Umweg.",
        Kind.WEIGHTS,
        "regeln",
    ),
    FieldSpec(
        "routing.cache_ttl_hours",
        "Gültigkeit gespeicherter Routen",
        "h",
        "So lange wird eine berechnete Route wiederverwendet, statt neu gefragt.",
        Kind.WHOLE,
        "regeln",
    ),
    FieldSpec(
        "telegram.fields",
        "Felder in Telegram-Nachrichten",
        "",
        "Nur Stufe 1.",
        Kind.FIXED,
        "telegram",
    ),
    FieldSpec(
        "telegram.after_loading_day",
        "Nachrichten nach dem Ladetag",
        "",
        "Nur Stufe 1.",
        Kind.FIXED,
        "telegram",
    ),
)
SPEC_BY_KEY: Mapping[str, FieldSpec] = {spec.key: spec for spec in SPECS}

WEEKDAYS = (
    (1, "Mo"),
    (2, "Di"),
    (3, "Mi"),
    (4, "Do"),
    (5, "Fr"),
    (6, "Sa"),
    (7, "So"),
)
GAP_TYPE_LABELS = {
    GapType.RUECKFAHRT: "Rückfahrt",
    GapType.ZULADUNG: "Zuladung",
    GapType.ANFAHRT: "Anfahrt",
    GapType.ZWISCHEN_AUFTRAEGEN: "Zwischen Aufträgen",
    GapType.FREIER_TAG: "Freier Tag",
}
AFTER_LOADING_LABELS = {
    AfterLoadingDay.STEHEN_LASSEN.value: "stehen lassen",
    AfterLoadingDay.KUERZEN.value: "kürzen",
}
WEIGHT_PARTS = (("detour", "Umweg"), ("revenue_per_km", "Erlös je km"))
OWN = ".eigen"  # checkbox of a list: "own selection for this vehicle"

EMPTY_GLOBAL = "Bitte einen Wert eingeben."
NOT_WHOLE = "Bitte eine ganze Zahl eingeben."
NOT_DECIMAL = "Bitte eine Zahl eingeben, z. B. 12,5."
NOT_A_CHOICE = "Bitte aus der Liste wählen."
_WHOLE = re.compile(r"\d{1,3}(\.\d{3})+|\d+")
_DECIMAL = re.compile(r"\d+([.,]\d+)?")


def editable(spec: FieldSpec, scope: SettingScope) -> bool:
    definition = SETTING_DEFINITIONS[spec.key]
    return definition.changeable and scope in definition.scopes


def minutes_text(value: int) -> str:
    """90 -> "1 h 30 min"; below an hour only minutes."""
    hours, minutes = divmod(value, 60)
    if not hours:
        return f"{minutes} min"
    return f"{hours} h" + (f" {minutes} min" if minutes else "")


def display(spec: FieldSpec, value: Any) -> str:
    """A stored value as the page shows it."""
    if spec.kind is Kind.BOOL:
        return "ja" if value else "nein"
    if spec.kind is Kind.WEEKDAYS:
        names = [name for number, name in WEEKDAYS if number in value]
        return ", ".join(names) if names else "keine"
    if spec.kind is Kind.GAP_TYPES:
        return ", ".join(GAP_TYPE_LABELS[GapType(item)] for item in value) or "keine"
    if spec.kind is Kind.WEIGHTS:
        return " · ".join(f"{label} {german_number(value[part])}" for part, label in WEIGHT_PARTS)
    if spec.key == "telegram.fields":
        return f"{len(value)} Felder freigegeben"
    if spec.key == "telegram.after_loading_day":
        return AFTER_LOADING_LABELS.get(value, str(value))
    if spec.unit == "min":
        return minutes_text(value)
    number = german_number(value)
    return f"{number} {spec.unit}" if spec.unit else number


def input_value(spec: FieldSpec, value: Any) -> Any:
    """A stored value for the input of `spec` (None: no own value); none for a fixed key."""
    if spec.kind is Kind.FIXED:
        return ""
    if value is None:
        return [] if spec.kind in (Kind.WEEKDAYS, Kind.GAP_TYPES) else ""
    if spec.kind is Kind.BOOL:
        return "ja" if value else "nein"
    if spec.kind in (Kind.WEEKDAYS, Kind.GAP_TYPES):
        return [str(item) for item in value]
    if spec.kind is Kind.WEIGHTS:
        return {part: german_number(value[part]) for part, _ in WEIGHT_PARTS}
    return german_number(value)


def submitted_value(spec: FieldSpec, form: ImmutableMultiDict[str, str]) -> Any:
    """What the person typed, to show it again after an error or a preview."""
    if spec.kind in (Kind.WEEKDAYS, Kind.GAP_TYPES):
        return form.getlist(spec.key)
    if spec.kind is Kind.WEIGHTS:
        return {part: form.get(f"{spec.key}.{part}", "") for part, _ in WEIGHT_PARTS}
    return form.get(spec.key, "")


def _whole(text: str) -> int | None:
    return int(text.replace(".", "")) if _WHOLE.fullmatch(text) else None


def _decimal(text: str) -> float | None:
    return float(text.replace(",", ".")) if _DECIMAL.fullmatch(text) else None


def _parse_one(spec: FieldSpec, form: ImmutableMultiDict[str, str]) -> tuple[Any, str | None]:
    """(value, None), (None, None) for "no own value", or (None, message)."""
    if spec.kind is Kind.WEEKDAYS:
        chosen = form.getlist(spec.key)
        numbers = {number for number, _ in WEEKDAYS if str(number) in chosen}
        if len(numbers) != len(set(chosen)):
            return None, NOT_A_CHOICE
        return sorted(numbers), None
    if spec.kind is Kind.GAP_TYPES:
        picked = set(form.getlist(spec.key))
        known = [member.value for member in GapType if member.value in picked]
        if len(known) != len(picked):
            return None, NOT_A_CHOICE
        return known, None
    if spec.kind is Kind.WEIGHTS:
        parts = {
            part: _decimal(form.get(f"{spec.key}.{part}", "").strip()) for part, _ in WEIGHT_PARTS
        }
        if any(value is None for value in parts.values()):
            return None, NOT_DECIMAL
        return parts, None
    text = form.get(spec.key, "").strip()
    if not text:
        return None, None
    if spec.kind is Kind.BOOL:
        if text not in ("ja", "nein"):
            return None, NOT_A_CHOICE
        return text == "ja", None
    value: int | float | None = _whole(text) if spec.kind is Kind.WHOLE else _decimal(text)
    if value is None:
        return None, NOT_WHOLE if spec.kind is Kind.WHOLE else NOT_DECIMAL
    return value, None


def parse_settings_form(
    form: ImmutableMultiDict[str, str], scope: SettingScope, specs: Sequence[FieldSpec]
) -> tuple[list[SettingChange], dict[str, str]]:
    """The changes of the editable fields `specs` and what could not be read.

    For a vehicle or a tour an empty field (a list without the box "eigene Auswahl") removes
    the own value; for all vehicles a value is required.
    """
    changes: list[SettingChange] = []
    errors: dict[str, str] = {}
    scoped = scope is not SettingScope.GLOBAL
    for spec in specs:
        if spec.kind is Kind.FIXED:
            continue
        if scoped and spec.kind in (Kind.WEEKDAYS, Kind.GAP_TYPES) and not form.get(spec.key + OWN):
            changes.append(SettingChange(spec.key, remove=True))
            continue
        value, problem = _parse_one(spec, form)
        if problem is not None:
            errors[spec.key] = problem
        elif value is None and scoped:
            changes.append(SettingChange(spec.key, remove=True))
        elif value is None:
            errors[spec.key] = EMPTY_GLOBAL
        else:
            changes.append(SettingChange(spec.key, value))
    return changes, errors
