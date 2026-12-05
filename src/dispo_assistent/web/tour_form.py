"""The tour form of the web app (WP 2.3, mockup "Touren").

Every field is read on its own and gets its own German message. An empty field means unknown
(`None`, RULES.md rule 3), never 0. Times are typed as local time Europe/Berlin
(`datetime-local`) and stored in UTC. A place is a country and a postal code; the city only picks
among several places of one postal code; the worker resolves it in `postal_codes`. The form of a
looked-up offer (`form_from_offer`) is the same form, filled in, so the admin checks and corrects
the stops before confirming (OPEN_QUESTIONS I77).
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import ValidationError
from starlette.datastructures import ImmutableMultiDict

from dispo_assistent.core.localtime import LOCAL_TIMEZONE
from dispo_assistent.core.schemas import Location
from dispo_assistent.offers.schemas import NormalizedOffer
from dispo_assistent.tours.schemas import (
    SOURCE_REF_MAX_LENGTH,
    SOURCE_REF_PATTERN,
    TOUR_LOADING_METERS_BOUNDS,
    TOUR_WEIGHT_KG_BOUNDS,
    PlaceInput,
    StopInput,
    TourInput,
    TourSource,
)

type FormData = ImmutableMultiDict[str, str]

DEFAULT_COUNTRY = "DE"
CITY_MAX_LENGTH = 80
STOPS = ("pickup", "delivery")
FIELDS = (
    "vehicle_id",
    "source",
    "source_ref",
    *(f"{stop}_{part}" for stop in STOPS for part in ("country", "postal_code", "city")),
    *(f"{stop}_{part}" for stop in STOPS for part in ("from", "to")),
    "weight_kg",
    "loading_meters",
)
EMPTY_FORM: dict[str, str] = {
    **dict.fromkeys(FIELDS, ""),
    "source": TourSource.DIALOG.value,
    "pickup_country": DEFAULT_COUNTRY,
    "delivery_country": DEFAULT_COUNTRY,
}
FORM_SOURCES = {TourSource.DIALOG.value, TourSource.EXCHANGE_LOOKUP.value}

_COUNTRY = re.compile(r"^[A-Z]{2}$")
_POSTAL_CODE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 -]{0,15}$")
_LOCAL_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?$")
_WHOLE = re.compile(r"^\d{1,3}(\.\d{3})+$|^\d+$")
_NUMBER = re.compile(r"^\d+(?:[.,](\d+))?$")


def german_int(value: int) -> str:
    return f"{value:,}".replace(",", ".")


def german_decimal(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(".", ",")


def local_input(value: datetime | None) -> str:
    """A stored instant as the value of a `datetime-local` field (Berlin time), or empty."""
    if value is None:
        return ""
    return value.astimezone(LOCAL_TIMEZONE).strftime("%Y-%m-%dT%H:%M")


class _Reader:
    """Reads one form; collects one German message per field."""

    def __init__(self, form: FormData) -> None:
        self.form = form
        self.errors: dict[str, str] = {}

    def text(self, name: str) -> str:
        return (self.form.get(name) or "").strip()

    def fail(self, name: str, message: str) -> None:
        self.errors.setdefault(name, message)

    def vehicle(self) -> uuid.UUID | None:
        try:
            return uuid.UUID(self.text("vehicle_id"))
        except ValueError:
            self.fail("vehicle_id", "Bitte ein Fahrzeug wählen.")
            return None

    def source(self) -> TourSource:
        raw = self.text("source")
        return TourSource(raw) if raw in FORM_SOURCES else TourSource.DIALOG

    def source_ref(self) -> str | None:
        raw = self.text("source_ref")
        if not raw:
            return None
        if len(raw) > SOURCE_REF_MAX_LENGTH or not re.match(SOURCE_REF_PATTERN, raw):
            self.fail(
                "source_ref",
                "Bitte nur Buchstaben, Ziffern, Leerzeichen und . _ / : # - eingeben "
                f"(bis {SOURCE_REF_MAX_LENGTH} Zeichen).",
            )
            return None
        return raw

    def place(self, stop: str) -> PlaceInput | None:
        country = self.text(f"{stop}_country").upper()
        postal_code = self.text(f"{stop}_postal_code")
        city = self.text(f"{stop}_city") or None
        ok = True
        if not _COUNTRY.match(country):
            self.fail(f"{stop}_country", "Bitte das Land zweistellig angeben, z. B. DE.")
            ok = False
        if not postal_code:
            self.fail(f"{stop}_postal_code", "PLZ fehlt.")
            ok = False
        elif not _POSTAL_CODE.match(postal_code):
            self.fail(f"{stop}_postal_code", "Bitte eine gültige PLZ eingeben, z. B. 50667.")
            ok = False
        if city is not None and len(city) > CITY_MAX_LENGTH:
            self.fail(f"{stop}_city", f"Bitte höchstens {CITY_MAX_LENGTH} Zeichen eingeben.")
            ok = False
        if not ok:
            return None
        return PlaceInput(country=country, postal_code=postal_code, city=city)

    def instant(self, name: str) -> datetime | None:
        raw = self.text(name)
        if not raw:
            return None
        if not _LOCAL_TIME.match(raw):
            self.fail(name, "Bitte Datum und Uhrzeit angeben, z. B. 07.12.2026 06:00.")
            return None
        try:
            local = datetime.fromisoformat(raw)
        except ValueError:
            self.fail(name, "Bitte Datum und Uhrzeit angeben, z. B. 07.12.2026 06:00.")
            return None
        return local.replace(tzinfo=LOCAL_TIMEZONE)

    def window(self, stop: str) -> tuple[datetime | None, datetime | None]:
        start = self.instant(f"{stop}_from")
        end = self.instant(f"{stop}_to")
        if start is not None and end is not None and end < start:
            self.fail(f"{stop}_to", "Das Zeitfenster endet vor seinem Beginn.")
        return start, end

    def weight(self) -> int | None:
        raw = self.text("weight_kg")
        if not raw:
            return None
        if not _WHOLE.match(raw):
            self.fail("weight_kg", "Bitte eine ganze Zahl ohne Komma eingeben, z. B. 900.")
            return None
        value = int(raw.replace(".", ""))
        low, high = TOUR_WEIGHT_KG_BOUNDS
        if not low <= value <= high:
            self.fail(
                "weight_kg",
                f"Bitte einen Wert zwischen {german_int(low)} und {german_int(high)} eingeben.",
            )
            return None
        return value

    def loading_meters(self) -> Decimal | None:
        raw = self.text("loading_meters")
        if not raw:
            return None
        match = _NUMBER.match(raw)
        if match is None:
            self.fail("loading_meters", "Bitte eine Zahl eingeben, z. B. 3,6.")
            return None
        if match.group(1) is not None and len(match.group(1)) > 2:
            self.fail("loading_meters", "Bitte höchstens zwei Nachkommastellen eingeben.")
            return None
        value = Decimal(raw.replace(",", "."))
        low, high = TOUR_LOADING_METERS_BOUNDS
        if not low <= value <= high:
            self.fail(
                "loading_meters",
                f"Bitte einen Wert zwischen {german_decimal(low)} und {german_decimal(high)} "
                "eingeben.",
            )
            return None
        return value


def parse_tour_form(form: FormData) -> tuple[TourInput | None, dict[str, str]]:
    """The tour input, or None with one German message per wrong field."""
    reader = _Reader(form)
    vehicle_id = reader.vehicle()
    source = reader.source()
    source_ref = reader.source_ref()
    pickup_place = reader.place("pickup")
    delivery_place = reader.place("delivery")
    pickup_from, pickup_to = reader.window("pickup")
    delivery_from, delivery_to = reader.window("delivery")
    if (
        pickup_from is not None
        and delivery_to is not None
        and delivery_to < pickup_from
        and "delivery_to" not in reader.errors
    ):
        reader.fail("delivery_to", "Die Entladung endet vor dem Beginn der Beladung.")
    weight_kg = reader.weight()
    loading_meters = reader.loading_meters()
    if reader.errors or vehicle_id is None or pickup_place is None or delivery_place is None:
        return None, reader.errors
    try:
        data = TourInput(
            vehicle_id=vehicle_id,
            source=source,
            source_ref=source_ref,
            pickup=StopInput(place=pickup_place, window_start=pickup_from, window_end=pickup_to),
            delivery=StopInput(
                place=delivery_place, window_start=delivery_from, window_end=delivery_to
            ),
            weight_kg=weight_kg,
            loading_meters=loading_meters,
        )
    except ValidationError:  # pragma: no cover - every rule of the model is checked above
        return None, {"vehicle_id": "Die Eingaben passen nicht zusammen."}
    return data, {}


def submitted_values(form: FormData) -> dict[str, str]:
    """The typed values to show the form again with its messages."""
    return {name: (form.get(name) or "") for name in FIELDS}


def _place_values(stop: str, location: Location | None) -> dict[str, str]:
    if location is None:
        return {f"{stop}_country": DEFAULT_COUNTRY, f"{stop}_postal_code": "", f"{stop}_city": ""}
    return {
        f"{stop}_country": location.country,
        f"{stop}_postal_code": location.postal_code,
        f"{stop}_city": location.city or "",
    }


def form_from_offer(offer: NormalizedOffer) -> dict[str, str]:
    """The form filled from a looked-up offer; what the offer does not say stays empty."""
    return {
        **EMPTY_FORM,
        "source": TourSource.EXCHANGE_LOOKUP.value,
        "source_ref": offer.public_id,
        **_place_values("pickup", offer.pickup_location),
        **_place_values("delivery", offer.delivery_location),
        "pickup_from": local_input(offer.pickup_window_start),
        "pickup_to": local_input(offer.pickup_window_end),
        "delivery_from": local_input(offer.delivery_window_start),
        "delivery_to": local_input(offer.delivery_window_end),
        "weight_kg": str(offer.weight_kg) if offer.weight_kg is not None else "",
        "loading_meters": (
            german_decimal(offer.loading_meters) if offer.loading_meters is not None else ""
        ),
    }
