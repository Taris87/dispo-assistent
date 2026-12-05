"""German texts of the tour page (WP 2.3, mockup "Touren"): status chips, time windows,
the "Ablauf" of a tour and its hits. Pure; times in Europe/Berlin. Unknown values stay `None`
and show as "unbekannt" in the template (RULES.md rule 3)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from dispo_assistent.core.localtime import LOCAL_TIMEZONE
from dispo_assistent.core.schemas import Location
from dispo_assistent.matching.schemas import CandidateOutcome, CandidateStatus
from dispo_assistent.tours.planning import order_stops
from dispo_assistent.tours.schemas import (
    TOUR_GAP_TYPES,
    GapType,
    OrderPlan,
    ReturnChoice,
    StopOrigin,
    StopPlan,
    StopType,
    TourStatus,
)
from dispo_assistent.vehicles.schemas import BodyType, VehicleClass
from dispo_assistent.web.tour_form import german_decimal, german_int, local_input
from dispo_assistent.web.tour_map import MapInput, TourMap, build_map
from dispo_assistent.web.vehicle_form import BODY_TYPE_LABELS, VEHICLE_CLASS_LABELS
from dispo_assistent.worker.tour_views import GapRow, HitRow, TourDetail, TourRow, VehicleChoice

WEEKDAYS = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
STATUS = {
    TourStatus.AKTIV: ("Suche läuft", "is-active"),
    TourStatus.VOLL: ("Voll", "is-full"),
    TourStatus.ABGESCHLOSSEN: ("Abgeschlossen", "is-done"),
    TourStatus.STORNIERT: ("Storniert", "is-cancelled"),
}
SOURCE = {"EXCHANGE_LOOKUP": "Angebotsnummer", "DIALOG": "Formular", "TRANSPORT_ORDER": "Auftrag"}
GAP_LABELS = {
    GapType.RUECKFAHRT: "Rückfahrt",
    GapType.ZULADUNG: "Zuladung",
    GapType.ANFAHRT: "Anfahrt",
    GapType.ZWISCHEN_AUFTRAEGEN: "Zwischen Aufträgen",
    GapType.FREIER_TAG: "Freier Tag",
}
GAP_TYPES_IN_STAGE_2 = frozenset({GapType.RUECKFAHRT})  # the others follow with stage 3
# Hits after DATA_MODEL 5.2 with the words of the decisions (J29, J30); "Neu" like the mockup.
HIT_STATUS = {
    CandidateStatus.BEREIT: ("Neu", "is-new"),
    CandidateStatus.GEMELDET: ("Neu", "is-new"),
    CandidateStatus.ZURUECKGESTELLT: ("Zurückgestellt", "is-waiting"),
    CandidateStatus.UEBERNOMMEN: ("Übernommen", "is-taken"),
    CandidateStatus.IN_TOUR: ("In Tour", "is-taken"),
    CandidateStatus.ABGELEHNT: ("Abgelehnt", "is-rejected"),
    CandidateStatus.VERGEBEN: ("Vergeben", "is-rejected"),
}


def moment(value: datetime | None) -> str | None:
    """„Mo 07.12. 06:00“ in Berlin time."""
    if value is None:
        return None
    local = value.astimezone(LOCAL_TIMEZONE)
    return f"{WEEKDAYS[local.weekday()]} {local:%d.%m. %H:%M}"


def window(start: datetime | None, end: datetime | None) -> str | None:
    """„Mo 07.12. 06:00–08:00“, across days with both dates; one known bound alone."""
    if start is None and end is None:
        return None
    if start is None:
        return f"bis {moment(end)}"
    if end is None:
        return f"ab {moment(start)}"
    first, last = start.astimezone(LOCAL_TIMEZONE), end.astimezone(LOCAL_TIMEZONE)
    if first.date() == last.date():
        return f"{moment(start)}–{last:%H:%M}"
    return f"{moment(start)} – {moment(end)}"


def place(location: Location | None) -> str | None:
    if location is None:
        return None
    if location.city:
        return f"{location.city} ({location.postal_code})"
    return f"{location.country} {location.postal_code}"


def city(location: Location | None) -> str:
    if location is None:
        return "unbekannt"
    return location.city or f"{location.country} {location.postal_code}"


def vehicle_type(vehicle_class: str, body_type: str | None) -> str:
    text = VEHICLE_CLASS_LABELS.get(VehicleClass(vehicle_class), vehicle_class)
    if body_type is not None:
        text = f"{text} · {BODY_TYPE_LABELS.get(BodyType(body_type), body_type)}"
    return text


def _first(stops: tuple[StopPlan, ...]) -> datetime | None:
    return (stops[0].window_start or stops[0].window_end) if stops else None


def _last(stops: tuple[StopPlan, ...]) -> datetime | None:
    return (stops[-1].window_end or stops[-1].window_start) if stops else None


def progress(row: TourRow, now: datetime) -> int | None:
    """How far the tour is in time, in percent; None if its start or end is unknown."""
    start, end = _first(row.stops), _last(row.stops)
    if start is None or end is None or end <= start:
        return None
    share = (now - start) / (end - start)
    return max(0, min(100, round(share * 100)))


def hits_text(count: int) -> str:
    return f"{count} Treffer entlang der Route" if count else "Noch keine Treffer"


@dataclass(frozen=True)
class TourCard:
    id: uuid.UUID
    plate: str
    vehicle: str
    status: str
    status_css: str
    route: str
    span: str | None
    progress: int | None
    hits: str
    has_hits: bool
    selected: bool


def tour_card(row: TourRow, now: datetime, selected: uuid.UUID | None) -> TourCard:
    status, css = STATUS[row.status]
    first = row.stops[0].location if row.stops else None
    last = row.stops[-1].location if row.stops else None
    start, end = moment(_first(row.stops)), moment(_last(row.stops))
    return TourCard(
        id=row.id,
        plate=row.plate,
        vehicle=vehicle_type(row.vehicle_class, row.body_type),
        status=status,
        status_css=css,
        route=f"{city(first)} → {city(last)}",
        span=f"{start or 'unbekannt'} → {end or 'unbekannt'}" if start or end else None,
        progress=progress(row, now),
        hits=hits_text(row.hits),
        has_hits=row.hits > 0,
        selected=row.id == selected,
    )


@dataclass(frozen=True)
class StepView:
    title: str
    sub: str | None
    state: str  # done, now, next, free


def _stop_state(stop: StopPlan, now: datetime) -> str:
    start = stop.window_start or stop.window_end
    end = stop.window_end or stop.window_start
    if end is not None and end < now:
        return "done"
    if start is not None and start <= now:
        return "now"
    return "next"


def _load(stop: StopPlan) -> str | None:
    if stop.load_change_kg is None and stop.load_change_ldm is None:
        return None
    parts = []
    if stop.load_change_kg is not None:
        parts.append(f"{german_int(abs(stop.load_change_kg))} kg")
    if stop.load_change_ldm is not None:
        parts.append(f"{german_decimal(abs(stop.load_change_ldm))} LDM")
    return " · ".join(parts)


def steps(detail: TourDetail, now: datetime) -> list[StepView]:
    """The "Ablauf": stops, orders taken into the tour and provisional ones (J44), the buffer
    after unloading and from when the vehicle is free."""
    result = []
    provisional = planned_stops(detail.row.stops, detail.orders)
    for stop, is_provisional in provisional:
        verb = "Beladung" if stop.stop_type is StopType.PICKUP else "Entladung"
        sub = [window(stop.window_start, stop.window_end) or "Zeitfenster unbekannt"]
        load = _load(stop)
        if load is not None:
            sub.append(load)
        mark = ""
        if is_provisional:
            mark = " · Auftrag, vorläufig"
        elif stop.origin is StopOrigin.ZWISCHENTOUR:
            mark = " · Auftrag"
        result.append(
            StepView(
                f"{verb} {city(stop.location)}{mark}",
                " · ".join(sub),
                _stop_state(stop, now),
            )
        )
    back = next((g for g in detail.gaps if g.gap_type is GapType.RUECKFAHRT), None)
    if back is not None:
        buffer = detail.settings.start_buffer_min
        until = moment(back.earliest_start)
        result.append(StepView(f"Puffer {buffer} min", f"bis {until}" if until else None, "next"))
        result.append(
            StepView(
                f"Frei ab {until}" if until else "Frei ab unbekannt",
                f"Standort {city(back.start)} · Rückladung gesucht",
                "free",
            )
        )
    return result


def planned_stops(
    stops: tuple[StopPlan, ...], orders: tuple[OrderPlan, ...]
) -> list[tuple[StopPlan, bool]]:
    """The tour's stops, then those of its provisional orders, each with "provisional"."""
    result = [(stop, False) for stop in stops]
    for order in orders:
        following = result[-1][0].sequence + 1 if result else 1
        result.extend((stop, True) for stop in order_stops(order, first_sequence=following))
    return result


RETURN_CHOICES = (
    ("offen", None, "Nicht gewählt – es wird gesucht wie bei „komplett“"),
    ("komplett", ReturnChoice.KOMPLETT, "Komplett mit Aufträgen"),
    ("ein-auftrag", ReturnChoice.EIN_AUFTRAG, "Nur ein Auftrag"),
    ("kein-auftrag", ReturnChoice.KEIN_AUFTRAG, "Kein Auftrag"),
)


def return_choice(detail: TourDetail) -> list[tuple[str, str, bool]]:
    """(value, label, chosen) of the return choice (J43)."""
    return [
        (value, label, choice == detail.row.return_choice)
        for value, choice, label in RETURN_CHOICES
    ]


@dataclass(frozen=True)
class GapView:
    id: uuid.UUID
    title: str
    route: str
    when: str
    searching: bool


def gap_view(gap: GapRow) -> GapView:
    start = moment(gap.earliest_start) or "unbekannt"
    end = moment(gap.latest_end) or "offen"
    return GapView(
        id=gap.id,
        title=GAP_LABELS[gap.gap_type],
        route=f"{city(gap.start)} → {city(gap.end)}",
        when=f"ab {start} · bis {end}",
        searching=not gap.search_stopped,
    )


@dataclass(frozen=True)
class HitView:
    number: int
    route: str
    when: str | None
    price: str | None
    per_km: str | None
    status: str
    status_css: str
    review: bool


def _money(amount: Decimal | None, currency: str | None) -> str | None:
    if amount is None:
        return None
    symbol = "€" if currency in (None, "EUR") else currency
    return f"{german_decimal(amount)} {symbol}"


def hit_view(number: int, hit: HitRow) -> HitView:
    status, css = HIT_STATUS[hit.status]
    if hit.taken_by is not None:  # Mehrfachtreffer (ARCHITECTURE 9, WP 2.7)
        status = f"Vergeben an {hit.taken_by}"
    return HitView(
        number=number,
        route=f"{city(hit.pickup)} → {city(hit.delivery)}",
        when=window(*hit.pickup_window),
        price=_money(hit.price_amount, hit.price_currency),
        per_km=(
            f"{german_decimal(hit.revenue_per_km_eur.quantize(Decimal('0.01')))} €/km"
            if hit.revenue_per_km_eur is not None
            else None
        ),
        status=status,
        status_css=css,
        review=hit.outcome == CandidateOutcome.PRUEFFALL.value,
    )


def tour_map(detail: TourDetail) -> TourMap:
    """The map of the tour; its stops and the ends of its gaps carry their place names."""
    places = [(city(stop.location), stop.point) for stop in detail.row.stops]
    places += [(city(gap.end), gap.line[-1]) for gap in detail.gaps if gap.line is not None]
    return build_map(
        MapInput(
            route=detail.route,
            stops=detail.stop_points,
            corridor_km=float(detail.settings.corridor_km),
            gaps=tuple(gap.line for gap in detail.gaps if gap.line is not None),
            hits=tuple(hit.pickup_point for hit in detail.hits),
            places=places,
        )
    )


def gap_choice(detail: TourDetail) -> list[tuple[str, str, bool, bool]]:
    """(value, label, chosen, active in stage 2) for the gap choice of the tour."""
    chosen = detail.row.gap_types or ()
    return [
        (
            gap_type.value,
            GAP_LABELS[gap_type],
            gap_type in chosen,
            gap_type in GAP_TYPES_IN_STAGE_2,
        )
        for gap_type in TOUR_GAP_TYPES
    ]


def vehicle_options(
    choices: list[VehicleChoice], current: uuid.UUID | None = None
) -> list[tuple[str, str]]:
    """Active vehicles for the form; an inactive current vehicle stays selectable."""
    return [
        (
            str(choice.id),
            f"{choice.plate} · {vehicle_type(choice.vehicle_class, choice.body_type)}"
            + ("" if choice.is_active else " (inaktiv)"),
        )
        for choice in choices
        if choice.is_active or choice.id == current
    ]


def form_from_tour(detail: TourDetail) -> dict[str, str]:
    """The change form, filled from the stored tour."""
    row = detail.row
    pickup, delivery = row.stops[0], row.stops[-1]

    def place_values(prefix: str, stop: StopPlan) -> dict[str, str]:
        place = stop.location  # the main stops always have their place (tour_stops.location)
        return {
            f"{prefix}_country": place.country if place is not None else "",
            f"{prefix}_postal_code": place.postal_code if place is not None else "",
            f"{prefix}_city": (place.city or "") if place is not None else "",
            f"{prefix}_from": local_input(stop.window_start),
            f"{prefix}_to": local_input(stop.window_end),
        }

    return {
        "vehicle_id": str(row.vehicle_id),
        "source": row.source,
        "source_ref": row.source_ref or "",
        **place_values("pickup", pickup),
        **place_values("delivery", delivery),
        "weight_kg": str(pickup.load_change_kg) if pickup.load_change_kg is not None else "",
        "loading_meters": (
            german_decimal(pickup.load_change_ldm) if pickup.load_change_ldm is not None else ""
        ),
    }
