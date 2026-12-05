"""German texts of the overview (dashboard) and the offers page (WP 2.4; mockup
"Uebersicht" and "Angebote"). Pure; times in Europe/Berlin, numbers in German
notation. Unknown values stay `None` and show as "unbekannt" in the template (RULES.md rule 3).
Offer texts are passed through as they are: the templates escape every value (rule 13).

Words of the decisions after J29/J30 and DATA_MODEL 5.2 instead of the mockup's "Anfragen" and
"Verwerfen". Surplus (stage 5) and acceptance rate (stage 3) are not shown; the calculation shows
only what is computed before stage 5: price, revenue per km, detour and approach (J47).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from urllib.parse import urlsplit

from dispo_assistent.core.localtime import LOCAL_TIMEZONE
from dispo_assistent.matching.reasons import ReasonCode, ReasonSeverity
from dispo_assistent.matching.rejection import RejectionStep
from dispo_assistent.matching.schemas import (
    CandidateOutcome,
    CandidateStatus,
    RejectionReason,
    RejectionScope,
    WeightCheck,
    WeightLight,
)
from dispo_assistent.tours.coverage import Coverage, total
from dispo_assistent.tours.schemas import TourStatus
from dispo_assistent.vehicles.schemas import BodyType
from dispo_assistent.web.tour_form import german_decimal, german_int
from dispo_assistent.web.tour_view import GAP_LABELS, city, moment, progress, vehicle_type, window
from dispo_assistent.web.vehicle_form import BODY_TYPE_LABELS
from dispo_assistent.worker.offer_views import (
    Filter,
    OfferRow,
    SearchState,
    VehicleCoverage,
    VehicleToday,
)

S = CandidateStatus
STATUS = {
    S.GEMELDET: ("Neu", "is-new"),
    S.ZURUECKGESTELLT: ("Zurückgestellt", "is-waiting"),
    S.UEBERNOMMEN: ("Übernommen", "is-taken"),
    S.IN_TOUR: ("In Tour", "is-taken"),
    S.ABGELEHNT: ("Abgelehnt", "is-rejected"),
    S.ZURUECKGEZOGEN: ("Zurückgezogen", "is-rejected"),
    S.VERGEBEN: ("Vergeben", "is-rejected"),
    S.ABGELAUFEN: ("Abgelaufen", "is-done"),
}
FILTER_LABELS = {
    Filter.ALLE: "Alle",
    Filter.NEU: "Neu",
    Filter.UEBERNOMMEN: "Übernommen",
    Filter.IN_TOUR: "In Tour",
    Filter.ABGELEHNT: "Abgelehnt",
    Filter.ABGELAUFEN: "Abgelaufen",
}
DELETED = "Angebot gelöscht (Ende des Ladetags)"
_CENT = Decimal("0.01")
SPARK_LEVELS = 10  # bar heights in tenths, as CSS classes (no style attributes, CSP)
RING = Decimal("175.9")  # circumference of the coverage ring (r = 28), like the mockup


def euro(amount: Decimal | None, currency: str | None = "EUR") -> str | None:
    """„1.150 €“, „1.150,50 €“; another currency by its code; None stays unknown."""
    if amount is None:
        return None
    cents = amount.quantize(_CENT, rounding=ROUND_HALF_UP)
    whole = int(cents)
    rest = abs(cents - whole) * 100
    text = german_int(whole) if rest == 0 else f"{german_int(whole)},{int(rest):02d}"
    symbol = "€" if currency in (None, "EUR") else currency
    return f"{text} {symbol}"


def per_km(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return f"{german_decimal(value.quantize(_CENT, rounding=ROUND_HALF_UP))} €/km"


MINUS = chr(0x2212)  # a shorter way than the gap itself gives a negative detour


def km(meters: int | None) -> str | None:
    if meters is None:
        return None
    value = round(meters / 1000)
    return f"{MINUS if value < 0 else ''}{german_int(abs(value))} km"


def duration(seconds: int | None) -> str | None:
    if seconds is None:
        return None
    total = round(seconds / 60)
    hours, minutes = divmod(abs(total), 60)
    sign = MINUS if total < 0 else ""
    if hours and minutes:
        return f"{sign}{hours} h {minutes} min"
    return f"{sign}{hours} h" if hours else f"{sign}{minutes} min"


def load(row: OfferRow) -> str | None:
    """„8 t · 13,6 LDM · Plane“ from what the offer says; None if it says nothing."""
    parts = []
    if row.weight_kg is not None:
        tons = Decimal(row.weight_kg) / 1000
        parts.append(f"{german_decimal(tons.quantize(Decimal('0.1'), rounding=ROUND_HALF_UP))} t")
    if row.loading_meters is not None:
        parts.append(f"{german_decimal(row.loading_meters)} LDM")
    bodies = [_body(value) for value in row.body_types]
    if bodies:
        parts.append(" oder ".join(bodies))
    return " · ".join(parts) or None


def _body(value: str) -> str:
    try:
        return BODY_TYPE_LABELS.get(BodyType(value), value)
    except ValueError:
        return value


def tons(kg: int) -> str:
    """„3,1 t“ (one decimal place)."""
    value = (Decimal(kg) / 1000).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return f"{german_decimal(value)} t"


@dataclass(frozen=True)
class WeightView:
    """The traffic light of the total weight (J49, J74): text and CSS class."""

    text: str
    css: str  # is-green, is-red, is-unknown


def weight_view(check: WeightCheck | None) -> WeightView | None:
    if check is None:
        return None
    limit = f" von {tons(check.limit_kg)} (F.1)" if check.limit_kg is not None else ""
    if check.light is WeightLight.UNBEKANNT or check.total_kg is None:
        return WeightView(f"Gesamtgewicht unbekannt{limit}", "is-unknown")
    css = "is-green" if check.light is WeightLight.GRUEN else "is-red"
    return WeightView(f"Gesamtgewicht {tons(check.total_kg)}{limit}", css)


def safe_link(link: str | None, hosts: Iterable[str]) -> str | None:
    """The deep link only with https to a host of the source's allow list (SECURITY T6, 4.8)."""
    if link is None:
        return None
    parts = urlsplit(link)
    allowed = {host.lower() for host in hosts}
    if parts.scheme != "https" or (parts.hostname or "") not in allowed or parts.username:
        return None
    return link


@dataclass(frozen=True)
class OfferLine:
    """One offer as a row of the list or a card of "Warten auf Entscheidung"."""

    id: uuid.UUID
    status: str
    status_css: str
    review: bool
    route: str
    load: str | None
    plate: str
    when: str | None
    distance_label: str  # "Umweg" along a main tour, "Anfahrt" without one
    distance: str | None
    price: str | None
    per_km: str | None
    per_km_level: int  # 0 to 10 for the bar
    open: bool  # waiting for a decision
    deleted: bool
    weight: WeightView | None = None


def status_text(status: CandidateStatus, taken_by: str | None, taken_back: bool = False) -> str:
    """The chip of a status; a given-away offer names the plate it went to (WP 2.7), and that
    the order there was withdrawn since (J80: the next search evaluates it again)."""
    text = STATUS[status][0]
    if status is not S.VERGEBEN or taken_by is None:
        return text
    text = f"Vergeben an {taken_by}"
    return f"{text} · zurückgezogen" if taken_back else text


def offer_line(row: OfferRow) -> OfferLine:
    css = STATUS[row.status][1]
    status = status_text(row.status, row.taken_by, row.taken_back)
    on_tour = row.on_tour  # without a main tour (free day, stage 3) the approach is empty driving
    level = 0
    if row.revenue_per_km_eur is not None:
        # 3 €/km and more fill the bar: a scale for the eye, not a rating
        level = max(0, min(SPARK_LEVELS, round(float(row.revenue_per_km_eur) / 3 * SPARK_LEVELS)))
    return OfferLine(
        id=row.candidate_id,
        status=status,
        status_css=css,
        review=row.outcome is CandidateOutcome.PRUEFFALL,
        route=DELETED if row.deleted else f"{city(row.pickup)} → {city(row.delivery)}",
        load=load(row),
        plate=row.plate,
        when=window(*row.pickup_window),
        distance_label="Umweg" if on_tour else "Anfahrt",
        distance=km(row.detour_m if on_tour else row.approach_m),
        price=euro(row.price_amount, row.price_currency),
        per_km=per_km(row.revenue_per_km_eur),
        per_km_level=level,
        open=row.status is S.GEMELDET,
        deleted=row.deleted,
        weight=None if row.deleted else weight_view(row.weight),
    )


@dataclass(frozen=True)
class Check:
    kind: str  # ok, warn, info
    text: str


@dataclass(frozen=True)
class OfferDetail:
    line: OfferLine
    ref: str | None
    vehicle: str
    gap: str
    delivery_when: str | None
    checks: tuple[Check, ...]
    price: str | None
    loaded: str | None
    per_km: str | None
    detour: str | None
    approach: str | None
    approach_from: str
    routing: str | None
    free_text: str | None
    deep_link: str | None
    taken: bool  # UEBERNOMMEN: now ask or book in the exchange (J29)
    order_note: str | None = None  # what the order means for the planning (J44)
    can_confirm: bool = False  # "In Tour übernehmen" possible now
    can_withdraw: bool = False  # "Zurückziehen" possible now
    question: str | None = None  # after "Ablehnen": the form that waits, "ausschluss" or "grund"
    rejection_note: str | None = None  # after "Ablehnen": what was answered so far


_PROVIDERS = {"ors": "OpenRouteService", "mock": "Mock"}
_GROUPS = (
    ("VEH_", "Fahrzeug passt"),
    ("TIME_", "Zeitfenster mit Puffer erreichbar"),
    ("CORRIDOR_", "Lade- und Entladeort im Suchkorridor"),
)
# The working day is no time window: overtime is possible, the dispatcher decides (J73).
_WORKDAY = (ReasonCode.TIME_WORKDAY_EXCEEDED.value, ReasonCode.TIME_WORKDAY_SHORT.value)


def _minutes_text(value: object) -> str | None:
    return duration(value * 60) if isinstance(value, int) else None


def _review_text(found: dict[str, object]) -> str:
    """The German text of a review case; the working day with its figures (J73)."""
    code = found.get("code")
    values = found.get("values")
    figures = values if isinstance(values, dict) else {}
    if code == ReasonCode.TIME_WORKDAY_EXCEEDED.value:
        over = _minutes_text(figures.get("overtime_min"))
        day = _minutes_text(figures.get("workday_min"))
        if over and day:
            return (
                f"Entladen ca. {over} nach Ende des Arbeitstags ({day}) – "
                "Überstunden, bitte entscheiden"
            )
    if code == ReasonCode.TIME_WORKDAY_SHORT.value:
        left = _minutes_text(figures.get("remaining_min"))
        least = _minutes_text(figures.get("min_remaining_min"))
        if left and least:
            return f"Vom Arbeitstag bleiben nur {left} (Mindest-Restzeit {least})"
    return str(found.get("message_de") or code or "")


def checks(row: OfferRow) -> tuple[Check, ...]:
    """What the check found: the hard rules passed (a listed offer passed them) and every
    review case or hint with its German text (Reason Codes, DATA_MODEL 4.4)."""
    codes = [
        code
        for code in (str(found.get("code", "")) for found in row.reason_codes)
        if code not in _WORKDAY
    ]
    result = []
    for prefix, text in _GROUPS:
        if not any(code.startswith(prefix) for code in codes):
            if prefix == "VEH_":
                text = f"{text} ({vehicle_type(row.vehicle_class, row.body_type)}, {row.plate})"
            result.append(Check("ok", text))
    detour = km(row.detour_m)
    if row.on_tour and detour is not None:
        result.append(Check("ok", f"Umweg {detour} innerhalb der Grenze"))
    weight = weight_view(row.weight)
    if weight is not None and weight.css == "is-green":
        result.append(Check("ok", f"{weight.text} – im zulässigen Rahmen"))
    for found in row.reason_codes:
        severity = found.get("severity")
        message = _review_text(found)
        if severity == ReasonSeverity.REVIEW.value:
            result.append(Check("warn", message))
        elif severity == ReasonSeverity.INFO.value:
            result.append(Check("info", message))
    return tuple(result)


def offer_detail(row: OfferRow, link_hosts: Iterable[str]) -> OfferDetail:
    approach_text = None
    if row.approach_m is not None:
        approach_text = km(row.approach_m)
        if row.approach_s is not None:
            approach_text = f"{approach_text} · {duration(row.approach_s)}"
    detour_text = km(row.detour_m)
    if detour_text is not None and row.detour_s is not None:
        detour_text = f"{detour_text} · {duration(row.detour_s)}"
    return OfferDetail(
        line=offer_line(row),
        ref=row.public_id,
        vehicle=f"{row.plate} · {vehicle_type(row.vehicle_class, row.body_type)}",
        gap=f"{GAP_LABELS[row.gap_type]} ab {city(row.gap_start)}",
        delivery_when=window(*row.delivery_window),
        checks=() if row.deleted else checks(row),
        price=euro(row.price_amount, row.price_currency),
        loaded=km(row.loaded_m),
        per_km=per_km(row.revenue_per_km_eur),
        detour=detour_text if row.on_tour else None,
        approach=approach_text,
        approach_from=city(row.gap_start),
        routing=_PROVIDERS.get(row.routing_provider or "", row.routing_provider),
        free_text=row.free_text,
        deep_link=safe_link(row.deep_link, link_hosts),
        taken=row.status is S.UEBERNOMMEN,
        order_note=order_note(row),
        can_confirm=row.can_confirm,
        can_withdraw=row.can_withdraw,
        question=question(row),
        rejection_note=rejection_note(row),
    )


def order_note(row: OfferRow) -> str | None:
    """What an order means for the planning (J29, J44, J71)."""
    if row.status is S.UEBERNOMMEN:
        after = f" ab {city(row.delivery)}" if row.delivery is not None else ""
        return (
            "Vorläufig eingeplant: Die weitere Planung und Suche geht von diesem Auftrag aus"
            f"{after}. Bitte das Angebot in der Frachtbörse anfragen bzw. buchen."
        )
    if row.status is S.IN_TOUR:
        return "In die Tour übernommen: Lade- und Entladestopp sind Teil der Haupttour."
    if row.status is S.ZURUECKGEZOGEN:
        return (
            "Zurückgezogen: Es wird wieder vom vorherigen Punkt aus geplant und gesucht; "
            "das Angebot wird am Ende des Ladetags gelöscht."
        )
    return None


EXCLUSION_LABELS = {
    RejectionScope.TOUR: "nur diese Tour",
    RejectionScope.ALLE: "alle Fahrzeuge",
    RejectionScope.KEIN_AUSSCHLUSS: "nein",
}
REASON_LABELS = {
    RejectionReason.PREIS: "Preis",
    RejectionReason.ZEIT: "Zeit",
    RejectionReason.STRECKE: "Strecke",
    RejectionReason.ANBIETER: "Anbieter",
    RejectionReason.SONSTIGES: "Sonstiges",
    RejectionReason.OHNE: "keiner",
}
_QUESTIONS = {RejectionStep.AUSSCHLUSS: "ausschluss", RejectionStep.GRUND: "grund"}


def question(row: OfferRow) -> str | None:
    """The question after "Ablehnen" that waits (J30); none once the offer content is deleted."""
    if row.status is not S.ABGELEHNT or row.rejection is None or row.deleted:
        return None
    return _QUESTIONS.get(row.rejection.step)


def rejection_note(row: OfferRow) -> str | None:
    """What was answered after "Ablehnen" (J30, J75, J76)."""
    if row.status is not S.ABGELEHNT or row.rejection is None:
        return None
    dialog = row.rejection
    if dialog.step is RejectionStep.AUSSCHLUSS:
        return None
    note = f"Abgelehnt · Ausgeschlossen: {EXCLUSION_LABELS[dialog.scope]}"
    if dialog.step is RejectionStep.FERTIG:
        note += f" · Grund: {REASON_LABELS[dialog.reason]}"
    if dialog.scope is RejectionScope.KEIN_AUSSCHLUSS:
        note += ". Es erscheint hier wieder, wenn sich das Angebot ändert."
    return note


# --- the overview -----------------------------------------------------------------------------


@dataclass(frozen=True)
class FilterPill:
    value: str
    label: str
    count: int
    active: bool


def filter_pills(counts: dict[Filter, int], active: Filter) -> list[FilterPill]:
    return [
        FilterPill(item.value, FILTER_LABELS[item], counts.get(item, 0), item is active)
        for item in Filter
    ]


def spark(counts: Sequence[int]) -> list[tuple[int, bool]]:
    """Bar heights in tenths of the busiest hour; the last three hours stand out (mockup)."""
    top = max(counts, default=0)
    recent = len(counts) - 3
    return [
        (round(SPARK_LEVELS * count / top) if top else 0, index >= recent)
        for index, count in enumerate(counts)
    ]


def search_line(state: SearchState, now: datetime) -> str:
    """„Frachtsuche aktiv · nächster Lauf in 3 Min.“ (header chip of the overview)."""
    if not state.active_tours:
        return "Keine aktive Suche – keine Haupttour mit Status „Suche läuft“"
    due = state.next_search_at
    if due is None:
        return "Frachtsuche aktiv · nächster Lauf unbekannt"
    minutes = int((due - now).total_seconds() // 60)
    if minutes <= 0:
        return "Frachtsuche aktiv · nächster Lauf jetzt"
    return f"Frachtsuche aktiv · nächster Lauf in {minutes} Min."


def last_run_line(state: SearchState) -> str:
    """„Letzter Lauf 07:40 · 214 Angebote geprüft“ (header chip of the offers page)."""
    if state.last_run_at is None:
        return "Noch kein Suchlauf"
    at = state.last_run_at.astimezone(LOCAL_TIMEZONE)
    offers = state.last_run_offers
    found = f"{german_int(offers)} Angebote geprüft" if offers is not None else "Anzahl unbekannt"
    return f"Letzter Lauf {at:%H:%M} · {found}"


@dataclass(frozen=True)
class CoverageTile:
    percent: int | None
    target_days: int
    bars: list[tuple[str, int]]  # plate, percent (0 when unknown)


def coverage_tile(items: Sequence[VehicleCoverage], target_days: int) -> CoverageTile:
    return CoverageTile(
        percent=total(item.coverage for item in items),
        target_days=target_days,
        bars=[(item.plate, item.coverage.percent or 0) for item in items],
    )


@dataclass(frozen=True)
class CoverageRing:
    plate: str
    percent: int | None
    offset: str  # stroke-dashoffset of the ring
    css: str  # is-full, is-half, is-low, is-none
    days: str


def coverage_ring(item: VehicleCoverage) -> CoverageRing:
    result: Coverage = item.coverage
    percent = result.percent
    share = Decimal(percent or 0) / 100
    if percent is None:
        css, days = "is-none", "keine Einsatztage"
    else:
        css = "is-full" if percent >= 100 else "is-half" if percent >= 50 else "is-low"
        covered, looked = len(result.covered), len(result.days)
        days = f"{covered} von {looked} Tagen" if covered else "nicht verplant"
    if result.unplaced_tours:
        days = f"{days} · {result.unplaced_tours} Tour ohne Zeiten nicht gezählt"
    return CoverageRing(
        plate=item.plate,
        percent=percent,
        offset=str((RING * (1 - share)).quantize(Decimal("0.1"))),
        css=css,
        days=days,
    )


@dataclass(frozen=True)
class VehicleLine:
    """One vehicle under "Fahrzeuge heute"."""

    plate: str
    vehicle: str
    route: str
    eta: str
    progress: int | None
    gap: str
    state: str
    state_css: str
    waiting: str


def _waiting(count: int) -> str:
    if not count:
        return "–"
    return "1 Angebot" if count == 1 else f"{count} Angebote"


def vehicle_line(item: VehicleToday, now: datetime) -> VehicleLine:
    vehicle = vehicle_type(item.vehicle_class, item.body_type)
    tour = item.tour
    if tour is None:
        home = f"Standort {city(item.home)}" if item.home is not None else "Standort unbekannt"
        return VehicleLine(
            plate=item.plate,
            vehicle=vehicle,
            route="Ohne Haupttour",
            eta=home,
            progress=None,
            gap="Umkreissuche ohne Haupttour folgt mit Stufe 3",
            state="Ohne Haupttour",
            state_css="is-idle",
            waiting=_waiting(item.waiting),
        )
    first = tour.stops[0].location if tour.stops else None
    last_stop = tour.stops[-1] if tour.stops else None
    arrival = moment(last_stop.window_end or last_stop.window_start) if last_stop else None
    gap = item.gap
    if gap is not None and not gap.search_stopped and tour.status is TourStatus.AKTIV:
        start = moment(gap.earliest_start) or "unbekannt"
        text = f"{GAP_LABELS[gap.gap_type]} ab {start} in {city(gap.start)}"
        state, css = f"{GAP_LABELS[gap.gap_type]} offen", "is-open"
    elif gap is not None and gap.search_stopped:
        text, state, css = "Suche für die Lücke abgebrochen", "Verplant", "is-planned"
    else:
        until = moment(last_stop.window_end or last_stop.window_start) if last_stop else None
        text = f"verplant bis {until}" if until else "verplant"
        state, css = (
            ("Voll", "is-planned")
            if tour.status is TourStatus.VOLL
            else (
                "Verplant",
                "is-planned",
            )
        )
    return VehicleLine(
        plate=item.plate,
        vehicle=vehicle,
        route=f"{city(first)} → {city(last_stop.location if last_stop else None)}",
        eta=f"Ankunft {arrival}" if arrival else "Ankunft unbekannt",
        progress=progress(tour, now),
        gap=text,
        state=state,
        state_css=css,
        waiting=_waiting(item.waiting),
    )
