"""The vehicle form and the vehicle cards of the web app (WP 2.2, mockup "Fahrzeuge").

Every field is read on its own and gets its own German message. An empty field means unknown
(`None`, RULES.md rule 3), never 0 or false; that is why the equipment with its own column is
asked as "ja / nein / unbekannt" instead of a checkbox. Weights are entered in kg and lengths in
cm like in the vehicle registration; the cards show weights in t like the mockup. The limits
come from `vehicles.schemas`, so the form and the input model cannot drift apart.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from starlette.datastructures import ImmutableMultiDict

from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.vehicles.schemas import (
    COUNTRY_PATTERN,
    INT_BOUNDS,
    LABEL_MAX_LENGTH,
    LIST_EQUIPMENT,
    LOADING_METERS_BOUNDS,
    LOADING_METERS_PLACES,
    PLATE_PATTERN,
    POSTAL_CODE_MAX_LENGTH,
    BodyType,
    Equipment,
    VehicleClass,
    VehicleInput,
)

type FormData = ImmutableMultiDict[str, str]

DEFAULT_COUNTRY = "DE"  # DATA_MODEL 3.1: countries start with {DE}; J27
VEHICLE_CLASS_LABELS = {
    VehicleClass.VAN: "Transporter",
    VehicleClass.TRUCK: "LKW",
    VehicleClass.OTHER: "Sonstiges Fahrzeug",
}
FILTER_LABELS = {
    VehicleClass.VAN: "Transporter",
    VehicleClass.TRUCK: "LKW",
    VehicleClass.OTHER: "Sonstige",
}
BODY_TYPE_LABELS = {
    BodyType.BOX: "Koffer",
    BodyType.CURTAIN: "Plane (Curtainsider)",
    BodyType.PANEL_VAN: "Kastenwagen",
    BodyType.FLATBED: "Pritsche / Ladefläche",
    BodyType.OTHER: "Sonstiger Aufbau",
}
EQUIPMENT_LABELS = {
    Equipment.TAIL_LIFT: "Hebebühne",
    Equipment.LOADING_CRANE: "Ladekran",
    Equipment.ADR: "ADR-Ausrüstung",
    Equipment.STRAPS: "Spanngurte",
    Equipment.HAND_TRUCK: "Sackkarre",
    Equipment.RAMP: "Auffahrrampe",
    Equipment.FIRE_EXTINGUISHER: "Feuerlöscher",
    Equipment.PALLET_JACK: "Hubwagen",
}
WEEKDAYS_SHORT = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
WEEKDAYS_LONG = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
STANDARD_DAYS = "Standard aus den Einstellungen"

TRI_STATE = {"": None, "ja": True, "nein": False}
THREE_VALUED = ("has_tail_lift", "side_loading", "has_loading_crane", "adr_equipped")
TEXT_FIELDS = (
    "plate",
    "label",
    "vehicle_class",
    "body_type",
    *INT_BOUNDS,
    "loading_meters",
    *THREE_VALUED,
    "home_country",
    "home_postal_code",
    "home_city",
    "countries",
)
_WHOLE = re.compile(r"^(?:\d+|\d{1,3}(?:\.\d{3})+)$")
_NUMBER = re.compile(r"^\d+(?:[.,](\d+))?$")
_COUNTRY_SPLIT = re.compile(r"[\s,;]+")

# Unknown values that decide whether an offer fits (matching.rules); shown as "unbekannt".
DECISION_RELEVANT = (
    ("body_type", "Aufbau"),
    ("cargo_length_cm", "Innenlänge"),
    ("cargo_width_cm", "Innenbreite"),
    ("cargo_height_cm", "Innenhöhe"),
    ("has_tail_lift", "Hebebühne"),
    ("has_loading_crane", "Ladekran"),
    ("adr_equipped", "ADR"),
)


def _german_int(value: int) -> str:
    return f"{value:,}".replace(",", ".")


class _Reader:
    """Reads one form; collects one German message per field."""

    def __init__(self, form: FormData) -> None:
        self.form = form
        self.errors: dict[str, str] = {}

    def text(self, name: str) -> str:
        return (self.form.get(name) or "").strip()

    def fail(self, name: str, message: str) -> None:
        self.errors.setdefault(name, message)

    def whole(self, name: str) -> int | None:
        raw = self.text(name)
        if not raw:
            return None
        if not _WHOLE.match(raw):
            self.fail(name, "Bitte eine ganze Zahl ohne Komma eingeben, z. B. 1100.")
            return None
        value = int(raw.replace(".", ""))
        bounds = INT_BOUNDS[name]
        if not bounds.minimum <= value <= bounds.maximum:
            self.fail(
                name,
                f"Bitte einen Wert zwischen {_german_int(bounds.minimum)} und "
                f"{_german_int(bounds.maximum)} eingeben.",
            )
            return None
        return value

    def loading_meters(self) -> Decimal | None:
        raw = self.text("loading_meters")
        if not raw:
            return None
        match = _NUMBER.match(raw)
        if match is None:
            self.fail("loading_meters", "Bitte eine Zahl eingeben, z. B. 4,2.")
            return None
        if match.group(1) is not None and len(match.group(1)) > LOADING_METERS_PLACES:
            self.fail("loading_meters", "Bitte höchstens zwei Nachkommastellen eingeben.")
            return None
        value = Decimal(raw.replace(",", "."))
        bounds = LOADING_METERS_BOUNDS
        if not bounds.minimum <= value <= bounds.maximum:
            self.fail(
                "loading_meters",
                f"Bitte einen Wert zwischen {format_decimal(bounds.minimum)} und "
                f"{format_decimal(bounds.maximum)} eingeben.",
            )
            return None
        return value

    def three_valued(self, name: str) -> bool | None:
        raw = self.text(name)
        if raw not in TRI_STATE:
            self.fail(name, "Bitte ja, nein oder unbekannt wählen.")
            return None
        return TRI_STATE[raw]

    def plate(self) -> str:
        plate = " ".join(self.text("plate").split()).upper()
        if not plate:
            self.fail("plate", "Kennzeichen fehlt.")
        elif not re.match(PLATE_PATTERN, plate):
            self.fail(
                "plate",
                "Das Kennzeichen darf nur Buchstaben, Ziffern, Leerzeichen, Bindestriche und "
                "Punkte enthalten (2 bis 20 Zeichen).",
            )
        return plate

    def label(self) -> str | None:
        label = self.text("label")
        if len(label) > LABEL_MAX_LENGTH:
            self.fail(
                "label", f"Die Kurzbezeichnung darf höchstens {LABEL_MAX_LENGTH} Zeichen haben."
            )
        return label or None

    def vehicle_class(self) -> VehicleClass | None:
        raw = self.text("vehicle_class")
        if raw not in VehicleClass.__members__:
            self.fail("vehicle_class", "Bitte eine Fahrzeugklasse wählen.")
            return None
        return VehicleClass(raw)

    def body_type(self) -> BodyType | None:
        raw = self.text("body_type")
        if not raw:
            return None
        if raw not in BodyType.__members__:
            self.fail("body_type", "Bitte einen Aufbau aus der Liste wählen.")
            return None
        return BodyType(raw)

    def equipment(self) -> tuple[Equipment, ...]:
        chosen = set(self.form.getlist("equipment"))
        allowed = {item.value for item in LIST_EQUIPMENT}
        if chosen - allowed:
            self.fail("equipment", "Diese Ausstattung gibt es in der Liste nicht.")
        return tuple(item for item in LIST_EQUIPMENT if item.value in chosen)

    def countries(self) -> tuple[str, ...]:
        codes = [code.upper() for code in _COUNTRY_SPLIT.split(self.text("countries")) if code]
        if not codes:
            self.fail("countries", "Bitte mindestens ein Land angeben, z. B. DE.")
        wrong = [code for code in codes if not re.match(COUNTRY_PATTERN, code)]
        if wrong:
            self.fail(
                "countries",
                f"Unbekanntes Länderkürzel: {', '.join(wrong)}. Bitte zweistellig, z. B. DE, AT.",
            )
        return tuple(dict.fromkeys(codes))

    def working_days(self) -> tuple[int, ...] | None:
        raw = self.form.getlist("working_days")
        if not raw:
            return None
        if any(day not in {"1", "2", "3", "4", "5", "6", "7"} for day in raw):
            self.fail("working_days", "Bitte nur Einsatztage von Montag bis Sonntag wählen.")
            return None
        return tuple(sorted({int(day) for day in raw}))

    def home(self) -> tuple[str | None, str | None, str | None]:
        country = self.text("home_country").upper()
        postal_code = " ".join(self.text("home_postal_code").split()).upper()
        city = " ".join(self.text("home_city").split())
        if not postal_code:
            if city:
                self.fail("home_postal_code", "Bitte zum Ort auch die PLZ angeben.")
            return None, None, None
        if len(postal_code) > POSTAL_CODE_MAX_LENGTH:
            self.fail(
                "home_postal_code",
                f"Die PLZ darf höchstens {POSTAL_CODE_MAX_LENGTH} Zeichen haben.",
            )
        if not re.match(COUNTRY_PATTERN, country):
            self.fail("home_country", "Bitte das Land der PLZ zweistellig angeben, z. B. DE.")
        return country, postal_code, city or None


def parse_vehicle_form(form: FormData) -> tuple[VehicleInput | None, dict[str, str]]:
    """The input, or None with one German message per wrong field."""
    reader = _Reader(form)
    numbers = {name: reader.whole(name) for name in INT_BOUNDS}
    three = {name: reader.three_valued(name) for name in THREE_VALUED}
    if three["has_tail_lift"] is False and numbers["tail_lift_capacity_kg"] is not None:
        reader.fail("tail_lift_capacity_kg", "Eine Tragkraft gibt es nur mit Hebebühne.")
    home_country, home_postal_code, home_city = reader.home()
    values: dict[str, Any] = {
        "plate": reader.plate(),
        "label": reader.label(),
        "vehicle_class": reader.vehicle_class(),
        "body_type": reader.body_type(),
        **numbers,
        "loading_meters": reader.loading_meters(),
        **three,
        "equipment": reader.equipment(),
        "home_country": home_country,
        "home_postal_code": home_postal_code,
        "home_city": home_city,
        "countries": reader.countries(),
        "working_days": reader.working_days(),
        "is_active": form.get("is_active") == "on",
    }
    if reader.errors:
        return None, reader.errors
    return VehicleInput(**values), {}


# --- values for the form ----------------------------------------------------------------------


def _tri(value: bool | None) -> str:
    return "" if value is None else ("ja" if value else "nein")


def form_values(vehicle: Vehicle | None) -> dict[str, Any]:
    """The fields of the form for a new (None) or a stored vehicle, as the form shows them."""
    if vehicle is None:
        values: dict[str, Any] = dict.fromkeys(TEXT_FIELDS, "")
        values.update(
            countries=DEFAULT_COUNTRY,
            home_country=DEFAULT_COUNTRY,
            equipment=[],
            working_days=[],
            is_active=True,
        )
        return values
    home = vehicle.home_location or {}
    return {
        "plate": vehicle.plate,
        "label": vehicle.label or "",
        "vehicle_class": vehicle.vehicle_class,
        "body_type": vehicle.body_type or "",
        **{name: _blank(getattr(vehicle, name)) for name in INT_BOUNDS},
        "loading_meters": (
            format_decimal(vehicle.loading_meters) if vehicle.loading_meters is not None else ""
        ),
        **{name: _tri(getattr(vehicle, name)) for name in THREE_VALUED},
        "home_country": home.get("country") or DEFAULT_COUNTRY,
        "home_postal_code": home.get("postal_code") or "",
        "home_city": home.get("city") or "",
        "countries": ", ".join(vehicle.countries),
        "equipment": [item for item in vehicle.equipment if Equipment(item) in LIST_EQUIPMENT],
        "working_days": [str(day) for day in vehicle.working_days or ()],
        "is_active": vehicle.is_active,
    }


def submitted_values(form: FormData) -> dict[str, Any]:
    """What the person typed, to show the form again with the messages."""
    values: dict[str, Any] = {name: form.get(name) or "" for name in TEXT_FIELDS}
    values.update(
        equipment=form.getlist("equipment"),
        working_days=form.getlist("working_days"),
        is_active=form.get("is_active") == "on",
    )
    return values


def _blank(value: int | None) -> str:
    return "" if value is None else str(value)


# --- showing values ---------------------------------------------------------------------------


def format_decimal(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(".", ",")


def format_tonnes(kg: int) -> str:
    return f"{format_decimal(Decimal(kg) / 1000)} t"


def working_days_text(days: Iterable[int] | None) -> str:
    """„Mo–Fr“, „Mo, Mi, Fr“; runs of three days or more are written as a range."""
    if days is None:
        return STANDARD_DAYS
    runs: list[list[int]] = []
    for day in sorted(days):
        if runs and day == runs[-1][-1] + 1:
            runs[-1].append(day)
        else:
            runs.append([day])
    parts: list[str] = []
    for run in runs:
        if len(run) >= 3:
            parts.append(f"{WEEKDAYS_SHORT[run[0] - 1]}–{WEEKDAYS_SHORT[run[-1] - 1]}")
        else:
            parts.extend(WEEKDAYS_SHORT[day - 1] for day in run)
    return ", ".join(parts)


@dataclass(frozen=True)
class VehicleCard:
    """One card of the vehicle list. `None` values show as „unbekannt“ (J70, I72)."""

    id: uuid.UUID
    plate: str
    label: str | None
    kind: str  # drawing of the mockup: kran, pritsche, transporter
    class_label: str
    body_label: str | None
    payload: str | None
    tzgm: str | None
    loading_meters: str | None
    home: str | None
    equipment: tuple[str, ...]
    unknown: tuple[str, ...]
    countries: str
    working_days: str
    is_active: bool
    status: str
    tours: str | None


def _kind(vehicle: Vehicle) -> str:
    if vehicle.has_loading_crane is True:
        return "kran"
    if vehicle.vehicle_class == VehicleClass.VAN.value:
        return "transporter"
    return "pritsche"


def _status(is_active: bool, active_tours: int | None) -> str:
    if not is_active:
        return "Inaktiv · keine Suche"
    if active_tours is None:
        return "Aktiv"
    return "Aktiv · wird gesucht" if active_tours else "Aktiv · ohne Haupttour"


def _tours(active_tours: int | None) -> str | None:
    if active_tours is None:
        return None
    if active_tours == 0:
        return "Keine aktive Haupttour"
    return f"{active_tours} aktive Haupttour" + ("" if active_tours == 1 else "en")


def vehicle_card(vehicle: Vehicle, active_tours: int | None) -> VehicleCard:
    """The card of one vehicle; `active_tours` is None when the tours could not be loaded."""
    home = vehicle.home_location
    equipment = [
        EQUIPMENT_LABELS[Equipment(item)] for item in Equipment if item in vehicle.equipment
    ]
    if vehicle.side_loading is True:
        equipment.append("Seitenbeladung")
    body = BodyType(vehicle.body_type) if vehicle.body_type is not None else None
    return VehicleCard(
        id=vehicle.id,
        plate=vehicle.plate,
        label=vehicle.label,
        kind=_kind(vehicle),
        class_label=VEHICLE_CLASS_LABELS[VehicleClass(vehicle.vehicle_class)],
        body_label=BODY_TYPE_LABELS[body] if body is not None else None,
        payload=format_tonnes(vehicle.payload_kg) if vehicle.payload_kg is not None else None,
        tzgm=format_tonnes(vehicle.tzgm_kg) if vehicle.tzgm_kg is not None else None,
        loading_meters=(
            format_decimal(vehicle.loading_meters) if vehicle.loading_meters is not None else None
        ),
        home=(
            " ".join(part for part in (home.get("postal_code"), home.get("city")) if part)
            if home
            else None
        ),
        equipment=tuple(equipment),
        unknown=tuple(label for name, label in DECISION_RELEVANT if getattr(vehicle, name) is None),
        countries=", ".join(vehicle.countries),
        working_days=working_days_text(vehicle.working_days),
        is_active=vehicle.is_active,
        status=_status(vehicle.is_active, active_tours),
        tours=_tours(active_tours),
    )
