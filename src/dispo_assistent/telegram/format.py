"""Telegram messages (ARCHITECTURE 9, 11.2) as HTML text plus inline buttons.

Every value that does not come from this module goes through `escape`: offer values, places,
names. HTML mode is used because its escaping is complete and simple; Markdown characters in a
value are then plain text (SECURITY T6). Offer free text is not part of any message. A candidate
message shows only the fields released in `telegram.fields`; the fields actually shown are
returned and stored as `notifications.fields_sent` (DATA_MODEL 3.11). Times are shown in
Europe/Berlin, numbers in German notation; an unknown value is shown as "unbekannt".
"""

from __future__ import annotations

import html
import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import NamedTuple

from dispo_assistent.core.localtime import LOCAL_TIMEZONE
from dispo_assistent.core.schemas import Location
from dispo_assistent.matching.schemas import CandidateOutcome
from dispo_assistent.telegram.payloads import CallbackAction, encode_callback
from dispo_assistent.telegram.schemas import TelegramField
from dispo_assistent.tours.schemas import GapType, StopType, TourStatus

F = TelegramField
UNKNOWN = "unbekannt"
_WEEKDAYS = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
_CENT = Decimal("0.01")
_GAP_TYPES = {
    GapType.RUECKFAHRT: "Rückfahrt",
    GapType.ZULADUNG: "Zuladung",
    GapType.ANFAHRT: "Anfahrt",
    GapType.ZWISCHEN_AUFTRAEGEN: "Zwischen Aufträgen",
    GapType.FREIER_TAG: "Freier Tag",
}
_TOUR_STATUS = {
    TourStatus.AKTIV: "aktiv",
    TourStatus.VOLL: "voll",
    TourStatus.ABGESCHLOSSEN: "abgeschlossen",
    TourStatus.STORNIERT: "storniert",
}
_BODIES = {
    "BOX": "Koffer",
    "CURTAIN": "Plane",
    "PANEL_VAN": "Kastenwagen",
    "FLATBED": "Pritsche",
    "OTHER": "sonstiger",
}
_OUTCOMES = {CandidateOutcome.TREFFER: "Treffer", CandidateOutcome.PRUEFFALL: "Prüffall"}
_PROVIDERS = {"ors": "ORS", "mock": "Mock"}


@dataclass(frozen=True)
class Button:
    text: str
    callback_data: str | None = None
    url: str | None = None


@dataclass(frozen=True)
class OutgoingMessage:
    text: str
    buttons: tuple[tuple[Button, ...], ...] = ()


class StopView(NamedTuple):
    stop_type: StopType
    location: Location
    window_start: datetime | None
    window_end: datetime | None


class GapView(NamedTuple):
    gap_id: uuid.UUID
    gap_type: GapType
    start: Location
    end: Location
    earliest_start: datetime | None
    latest_end: datetime | None
    search_stopped: bool


class TourView(NamedTuple):
    plate: str
    status: TourStatus
    stops: tuple[StopView, ...]
    gaps: tuple[GapView, ...]
    next_search_at: datetime | None


class CandidateCounts(NamedTuple):
    reported: int
    waiting: int
    taken_over: int
    rejected: int


class VehicleOverview(NamedTuple):
    plate: str
    tours: int
    stopped_gaps: int
    next_search_at: datetime | None


class CandidateView(NamedTuple):
    candidate_id: uuid.UUID
    outcome: CandidateOutcome
    gap_type: GapType
    public_id: str | None
    pickup_location: Location | None
    pickup_window: tuple[datetime | None, datetime | None]
    delivery_location: Location | None
    delivery_window: tuple[datetime | None, datetime | None]
    weight_kg: int | None
    loading_meters: Decimal | None
    body_types: tuple[str, ...]
    price_amount: Decimal | None
    price_currency: str | None
    revenue_per_km_eur: Decimal | None
    detour_m: int | None
    routing_provider: str | None
    review_hints: tuple[str, ...]
    deep_link: str | None
    approach_m: int | None = None
    approach_s: int | None = None
    approach_from: Location | None = None


class TourReport(NamedTuple):
    """A tour for /status: the tour, its counters and the orders taken over for it (None: the
    offer content is already deleted)."""

    tour: TourView
    counts: CandidateCounts
    taken: tuple[CandidateView | None, ...]


# --- values ---


def escape(value: object) -> str:
    """The one escaping function for every value shown in a message (HTML mode)."""
    return html.escape(str(value), quote=True)


def _decimal(value: Decimal, places: int = 2) -> str:
    text = f"{value:,.{places}f}"
    return text.replace(",", "_").replace(".", ",").replace("_", ".")


def _when(value: datetime) -> str:
    local = value.astimezone(LOCAL_TIMEZONE)
    return f"{_WEEKDAYS[local.weekday()]} {local:%d.%m.} {local:%H:%M}"


def _window(start: datetime | None, end: datetime | None) -> str:
    if start is None or end is None:
        return "Zeit unbekannt"
    first = start.astimezone(LOCAL_TIMEZONE)
    last = end.astimezone(LOCAL_TIMEZONE)
    if first.date() == last.date():
        return f"{_when(start)}–{last:%H:%M}"
    return f"{_when(start)} – {_when(end)}"


def _duration(seconds: int) -> str:
    hours, minutes = divmod(round(seconds / 60), 60)
    if hours and minutes:
        return f"ca. {hours} h {minutes} min"
    return f"ca. {hours} h" if hours else f"ca. {minutes} min"


def _place(location: Location | None) -> str:
    if location is None:
        return UNKNOWN
    if location.city:
        return escape(f"{location.postal_code} {location.city}")
    return escape(location.postal_code)


# --- tour header and status ---


def _stop_line(stop: StopView) -> str:
    label = "Laden" if stop.stop_type is StopType.PICKUP else "Entladen"
    return f"{label}: {_place(stop.location)} · {_window(stop.window_start, stop.window_end)}"


def _gap_line(gap: GapView) -> str:
    line = f"{_GAP_TYPES[gap.gap_type]} {_place(gap.start)} → {_place(gap.end)}"
    if gap.earliest_start is not None:
        line += f" ab {_when(gap.earliest_start)}"
    if gap.latest_end is not None:
        line += f" bis {_when(gap.latest_end)}"
    state = "Suche beendet bis zum Endpunkt" if gap.search_stopped else "Suche läuft"
    return f"{line} · {state}"


def _gap_button(gap: GapView) -> Button:
    prefix = f"{_GAP_TYPES[gap.gap_type]} bis {gap.end.city or gap.end.postal_code}"
    if gap.search_stopped:
        return Button(
            f"{prefix}: Suche wieder aufnehmen",
            callback_data=encode_callback(CallbackAction.SUCHE_FORTSETZEN, gap.gap_id),
        )
    return Button(
        f"{prefix}: Suche beenden",
        callback_data=encode_callback(CallbackAction.SUCHE_ABBRECHEN, gap.gap_id),
    )


def render_tour_header(tour: TourView) -> OutgoingMessage:
    """The head of a tour in its plate topic; every hit and review case replies to it."""
    lines = [f"<b>Haupttour {escape(tour.plate)}</b> · {_TOUR_STATUS[tour.status]}"]
    lines += [_stop_line(stop) for stop in tour.stops]
    if tour.gaps:
        lines.append("")
        lines += [_gap_line(gap) for gap in tour.gaps]
    buttons = tuple((_gap_button(gap),) for gap in tour.gaps)
    return OutgoingMessage(text="\n".join(lines), buttons=buttons)


def _taken_over_line(view: CandidateView | None, fields: Collection[TelegramField]) -> str:
    """One order the admin took over, with the released fields only."""
    if view is None:
        return "Übernommen: Angebotsinhalt nach dem Ladetag gelöscht"
    allowed = set(fields)
    route = [
        _place(location)
        for field, location in (
            (F.PICKUP_LOCATION, view.pickup_location),
            (F.DELIVERY_LOCATION, view.delivery_location),
        )
        if field in allowed
    ]
    parts = [" → ".join(route)] if route else []
    if F.PICKUP_WINDOW in allowed:
        parts.append(_window(*view.pickup_window))
    if F.APPROACH_KM in allowed:
        if view.approach_m is None or view.approach_from is None:
            parts.append(f"Anfahrt {UNKNOWN}")
        else:
            origin = escape(view.approach_from.city or view.approach_from.postal_code)
            parts.append(f"Anfahrt ab {origin} {round(view.approach_m / 1000)} km")
    if F.OFFER_REFERENCE in allowed:
        parts.append(f"Angebot {escape(view.public_id or UNKNOWN)}")
    return "Übernommen: " + (" · ".join(parts) if parts else "Auftrag")


def render_vehicle_status(
    plate: str, tours: Sequence[TourReport], fields: Collection[TelegramField]
) -> OutgoingMessage:
    """Answer to /status in a plate topic: the vehicle's confirmed tours with the orders taken
    over for them (J45; the orders were asked for by the project lead on 02.12.2026)."""
    lines = [f"<b>Status {escape(plate)}</b>"]
    if not tours:
        return OutgoingMessage(text="\n".join([*lines, "", "Keine bestätigten Touren."]))
    for tour, counts, taken in tours:
        head = f"Haupttour · {_TOUR_STATUS[tour.status]}"
        if tour.next_search_at is not None:
            head += f" · nächste Suche {_when(tour.next_search_at)}"
        lines += ["", head]
        lines += [_stop_line(stop) for stop in tour.stops]
        lines += [_gap_line(gap) for gap in tour.gaps]
        lines += [_taken_over_line(view, fields) for view in taken]
        lines.append(
            f"Gemeldet: {counts.reported} · wartend: {counts.waiting} · "
            f"übernommen: {counts.taken_over} · abgelehnt: {counts.rejected}"
        )
    return OutgoingMessage(text="\n".join(lines))


def render_overview(vehicles: Sequence[VehicleOverview]) -> OutgoingMessage:
    """Answer to /status outside a plate topic: one line per vehicle (J45)."""
    lines = ["<b>Status aller Fahrzeuge</b>"]
    for vehicle in vehicles:
        if vehicle.tours == 0:
            lines.append(f"{escape(vehicle.plate)}: keine Tour")
            continue
        parts = [f"{vehicle.tours} Tour" if vehicle.tours == 1 else f"{vehicle.tours} Touren"]
        if vehicle.stopped_gaps:
            noun = "Suche" if vehicle.stopped_gaps == 1 else "Suchen"
            parts.append(f"{vehicle.stopped_gaps} {noun} beendet")
        if vehicle.next_search_at is not None:
            parts.append(f"nächste Suche {_when(vehicle.next_search_at)}")
        lines.append(f"{escape(vehicle.plate)}: {' · '.join(parts)}")
    lines += ["", "Details mit /status im Thema des Fahrzeugs."]
    return OutgoingMessage(text="\n".join(lines))


# --- candidates ---


def _candidate_lines(
    view: CandidateView, fields: Collection[TelegramField]
) -> tuple[list[str], list[TelegramField]]:
    allowed = set(fields)
    sent: set[TelegramField] = set()

    def use(field: TelegramField, text: str) -> str | None:
        if field not in allowed:
            return None
        sent.add(field)
        return text

    def line(label: str, *parts: str | None) -> str | None:
        shown = [part for part in parts if part is not None]
        return f"{label}: {' · '.join(shown)}" if shown else None

    heading = f"<b>{_OUTCOMES[view.outcome]}</b>"
    gap_type = use(F.GAP_TYPE, _GAP_TYPES[view.gap_type])
    lines: list[str | None] = [f"{heading} · {gap_type}" if gap_type else heading]
    lines.append(
        line(
            "Laden",
            use(F.PICKUP_LOCATION, _place(view.pickup_location)),
            use(F.PICKUP_WINDOW, _window(*view.pickup_window)),
        )
    )
    lines.append(
        line(
            "Entladen",
            use(F.DELIVERY_LOCATION, _place(view.delivery_location)),
            use(F.DELIVERY_WINDOW, _window(*view.delivery_window)),
        )
    )
    weight = f"{_decimal(Decimal(view.weight_kg), 0)} kg" if view.weight_kg is not None else UNKNOWN
    meters = _decimal(view.loading_meters) if view.loading_meters is not None else UNKNOWN
    bodies = (
        " oder ".join(escape(_BODIES.get(body, body)) for body in view.body_types)
        if view.body_types
        else "beliebig"
    )
    cargo = [
        use(F.WEIGHT_KG, f"Gewicht: {weight}"),
        use(F.LOADING_METERS, f"Lademeter: {meters}"),
        use(F.BODY_TYPE, f"Aufbau: {bodies}"),
    ]
    lines.append(" · ".join(part for part in cargo if part) or None)
    price = UNKNOWN
    if view.price_amount is not None:
        currency = escape(view.price_currency) if view.price_currency else "Währung unbekannt"
        price = f"{_decimal(view.price_amount)} {currency}"
    revenue = UNKNOWN
    if view.revenue_per_km_eur is not None:
        revenue = f"{_decimal(view.revenue_per_km_eur.quantize(_CENT, ROUND_HALF_UP))} EUR"
    money = [use(F.PRICE, f"Preis: {price}"), use(F.REVENUE_PER_KM, f"Erlös je km: {revenue}")]
    lines.append(" · ".join(part for part in money if part) or None)
    provider = escape(_PROVIDERS.get(view.routing_provider or "", view.routing_provider or ""))
    detour = f"{round(max(view.detour_m, 0) / 1000)} km" if view.detour_m is not None else UNKNOWN
    detour_line = use(F.DETOUR_KM, f"Umweg: {detour}")
    source = use(F.ROUTING_SOURCE, provider) if provider else None
    if detour_line and source:
        detour_line += f" ({source})"
    elif source:
        detour_line = f"Routing: {source}"
    lines.append(detour_line)
    approach = f"Anfahrt: {UNKNOWN}"
    if view.approach_m is not None and view.approach_from is not None:
        origin = escape(view.approach_from.city or view.approach_from.postal_code)
        approach = f"Anfahrt ab {origin}: {round(view.approach_m / 1000)} km"
        if view.approach_s is not None:
            approach += f", {_duration(view.approach_s)}"
    lines.append(use(F.APPROACH_KM, approach))
    if view.review_hints:
        lines.append(
            use(F.REVIEW_HINTS, "Prüfhinweise: " + "; ".join(map(escape, view.review_hints)))
        )
    lines.append(use(F.OFFER_REFERENCE, f"Angebot: {escape(view.public_id or UNKNOWN)}"))
    shown = [text for text in lines if text is not None]
    return shown, [field for field in TelegramField if field in sent]


def render_candidate(
    view: CandidateView, fields: Collection[TelegramField]
) -> tuple[OutgoingMessage, tuple[TelegramField, ...]]:
    """A hit or review case with "Übernehme ich" and "Ablehnen"; returns the fields shown."""
    lines, sent = _candidate_lines(view, fields)
    buttons = (
        (
            Button(
                "Übernehme ich",
                callback_data=encode_callback(CallbackAction.UEBERNEHMEN, view.candidate_id),
            ),
            Button(
                "Ablehnen",
                callback_data=encode_callback(CallbackAction.ABLEHNEN, view.candidate_id),
            ),
        ),
    )
    return OutgoingMessage(text="\n".join(lines), buttons=buttons), tuple(sent)


def render_decided(
    view: CandidateView, fields: Collection[TelegramField], *, taken_over: bool, by: str
) -> OutgoingMessage:
    """The same message after the admin's decision; after a takeover with the offer link."""
    lines, _ = _candidate_lines(view, fields)
    verdict = "Übernommen" if taken_over else "Abgelehnt"
    text = "\n".join(lines) + f"\n\n<b>{verdict} von {escape(by)}</b>"
    buttons: tuple[tuple[Button, ...], ...] = ()
    if taken_over and view.deep_link:
        buttons = ((Button("Angebot in der Frachtbörse öffnen", url=view.deep_link),),)
    return OutgoingMessage(text=text, buttons=buttons)
