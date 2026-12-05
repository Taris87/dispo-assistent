"""German texts of the overview and the offers page (WP 2.4; mockup "Uebersicht",
"Angebote"; RULES.md rule 3: unknown stays unknown)."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

from dispo_assistent.core.schemas import Location
from dispo_assistent.matching.rejection import RejectionDialog, RejectionStep
from dispo_assistent.matching.schemas import (
    CandidateOutcome,
    CandidateStatus,
    RejectionReason,
    RejectionScope,
    WeightCheck,
    WeightLight,
)
from dispo_assistent.tours.coverage import Coverage
from dispo_assistent.tours.schemas import GapType, StopPlan, StopType, TourStatus
from dispo_assistent.web import offer_view as v
from dispo_assistent.worker.offer_views import (
    Filter,
    OfferRow,
    OpenGap,
    SearchState,
    VehicleCoverage,
    VehicleToday,
)
from dispo_assistent.worker.tour_views import TourRow

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)  # Monday 10:00 in Berlin
KOELN = Location(country="DE", postal_code="50667", city="Köln")
HAMBURG = Location(country="DE", postal_code="20095", city="Hamburg")
DORTMUND = Location(country="DE", postal_code="44135", city="Dortmund")


def row(**changes: Any) -> OfferRow:
    values: dict[str, Any] = {
        "candidate_id": uuid.UUID(int=1),
        "status": CandidateStatus.GEMELDET,
        "outcome": CandidateOutcome.TREFFER,
        "vehicle_id": uuid.UUID(int=2),
        "plate": "XX-TS 001",
        "vehicle_class": "TRUCK",
        "body_type": "CURTAIN",
        "gap_type": GapType.RUECKFAHRT,
        "gap_start": KOELN,
        "on_tour": True,
        "deleted": False,
        "public_id": "MOCK-0001",
        "deep_link": "https://mock.exchange.test/freight/MOCK-0001",
        "pickup": DORTMUND,
        "delivery": HAMBURG,
        "pickup_window": (NOW, NOW.replace(hour=11)),
        "delivery_window": (None, None),
        "weight_kg": 8000,
        "loading_meters": Decimal("13.6"),
        "body_types": ("CURTAIN", "BOX"),
        "price_amount": Decimal("1150.00"),
        "price_currency": "EUR",
        "revenue_per_km_eur": Decimal("1.504"),
        "detour_m": 18_400,
        "detour_s": 1_500,
        "approach_m": 95_000,
        "approach_s": 3_900,
        "loaded_m": 360_000,
        "routing_provider": "mock",
        "reason_codes": (),
        "free_text": None,
    }
    values.update(changes)
    return OfferRow(**values)


@pytest.mark.parametrize(
    ("amount", "currency", "expected"),
    [
        (Decimal("1150.00"), "EUR", "1.150 €"),
        (Decimal("1150.5"), "EUR", "1.150,50 €"),
        (Decimal("780"), None, "780 €"),
        (Decimal("99.999"), "EUR", "100 €"),
        (Decimal("420"), "CHF", "420 CHF"),
        (None, "EUR", None),
    ],
)
def test_money(amount: Decimal | None, currency: str | None, expected: str | None) -> None:
    assert v.euro(amount, currency) == expected


def test_numbers_and_durations() -> None:
    assert v.per_km(Decimal("1.504")) == "1,5 €/km"
    assert v.per_km(None) is None
    assert v.km(18_400) == "18 km"
    assert v.km(1_234_000) == "1.234 km"
    assert v.km(None) is None
    assert v.duration(3_900) == "1 h 5 min"
    assert v.duration(3_600) == "1 h"
    assert v.duration(600) == "10 min"
    assert v.duration(None) is None
    # the way over the offer can be shorter than the gap itself
    assert v.km(-130_000) == f"{v.MINUS}130 km"
    assert v.duration(-9_180) == f"{v.MINUS}2 h 33 min"
    assert v.duration(-600) == f"{v.MINUS}10 min"
    assert chr(0x2212) == v.MINUS  # the typographic minus, not the hyphen


def test_load_says_only_what_the_offer_says() -> None:
    assert v.load(row()) == "8 t · 13,6 LDM · Plane (Curtainsider) oder Koffer"
    assert v.load(row(weight_kg=None, loading_meters=None, body_types=())) is None
    assert v.load(row(weight_kg=1250, loading_meters=None, body_types=("RAKETE",))) == (
        "1,3 t · RAKETE"
    )


@pytest.mark.parametrize(
    ("link", "shown"),
    [
        ("https://mock.exchange.test/freight/1", True),
        ("http://mock.exchange.test/freight/1", False),
        ("https://evil.example/freight/1", False),
        ("https://user@mock.exchange.test/freight/1", False),
        ("javascript:alert(1)", False),
        (None, False),
    ],
)
def test_the_deep_link_only_to_allowed_hosts(link: str | None, shown: bool) -> None:
    result = v.safe_link(link, {"MOCK.exchange.test"})
    assert (result == link) if shown else result is None


def test_an_offer_line() -> None:
    line = v.offer_line(row())

    assert (line.status, line.status_css, line.review, line.open) == ("Neu", "is-new", False, True)
    assert line.route == "Dortmund → Hamburg"
    assert line.when == "Mo 07.12. 10:00–12:00"
    assert (line.distance_label, line.distance) == ("Umweg", "18 km")
    assert (line.price, line.per_km, line.per_km_level) == ("1.150 €", "1,5 €/km", 5)


def test_a_given_away_offer_names_the_plate_it_went_to() -> None:
    """Mehrfachtreffer (ARCHITECTURE 9, WP 2.7) and the withdrawal after it (J80)."""
    given = v.offer_line(row(status=CandidateStatus.VERGEBEN, taken_by="XX-TS 001"))
    back = v.offer_line(row(status=CandidateStatus.VERGEBEN, taken_by="XX-TS 001", taken_back=True))
    unknown = v.offer_line(row(status=CandidateStatus.VERGEBEN))

    assert (given.status, given.status_css, given.open) == (
        "Vergeben an XX-TS 001",
        "is-rejected",
        False,
    )
    assert back.status == "Vergeben an XX-TS 001 · zurückgezogen"
    assert unknown.status == "Vergeben"  # the plate is not readable: no crash (rule 3)
    assert v.status_text(CandidateStatus.ABGELEHNT, "XX-TS 001", True) == "Abgelehnt"


def test_without_a_main_tour_the_approach_counts() -> None:
    line = v.offer_line(row(on_tour=False, gap_type=GapType.FREIER_TAG))
    assert (line.distance_label, line.distance) == ("Anfahrt", "95 km")


def test_a_deleted_offer_and_unknown_values() -> None:
    line = v.offer_line(
        row(
            deleted=True,
            status=CandidateStatus.ABGELAUFEN,
            outcome=CandidateOutcome.PRUEFFALL,
            pickup=None,
            pickup_window=(None, None),
            price_amount=None,
            revenue_per_km_eur=None,
            detour_m=None,
        )
    )
    assert line.route == v.DELETED
    assert (line.status, line.review, line.open) == ("Abgelaufen", True, False)
    assert (line.when, line.price, line.per_km, line.distance) == (None, None, None, None)
    assert line.per_km_level == 0


def test_checks_name_passed_rules_and_every_review_hint() -> None:
    reasons = (
        {"code": "DATA_MISSING_WEIGHT", "severity": "review", "message_de": "Gewicht fehlt"},
        {"code": "TIME_SLACK_LOW", "severity": "info", "message_de": "Knapp"},
        {"code": "X", "severity": "exclusion", "message_de": "nie gelistet"},
    )

    found = v.checks(row(reason_codes=reasons))

    assert [(c.kind, c.text) for c in found] == [
        ("ok", "Fahrzeug passt (LKW · Plane (Curtainsider), XX-TS 001)"),
        ("ok", "Lade- und Entladeort im Suchkorridor"),
        ("ok", "Umweg 18 km innerhalb der Grenze"),
        ("warn", "Gewicht fehlt"),
        ("info", "Knapp"),
    ]


def test_the_detail() -> None:
    detail = v.offer_detail(row(free_text="<b>Kran</b>"), {"mock.exchange.test"})

    assert detail.ref == "MOCK-0001"
    assert detail.gap == "Rückfahrt ab Köln"
    assert detail.price == "1.150 €"
    assert detail.loaded == "360 km"
    assert detail.detour == "18 km · 25 min"
    assert (detail.approach, detail.approach_from) == ("95 km · 1 h 5 min", "Köln")
    assert detail.routing == "Mock"
    assert detail.free_text == "<b>Kran</b>"  # escaped by the template
    assert detail.deep_link == "https://mock.exchange.test/freight/MOCK-0001"
    assert detail.taken is False
    gone = v.offer_detail(row(deleted=True, approach_m=None, on_tour=False), set())
    assert (gone.checks, gone.approach, gone.detour, gone.deep_link) == ((), None, None, None)
    taken = v.offer_detail(row(status=CandidateStatus.UEBERNOMMEN, detour_s=None), set())
    assert (taken.taken, taken.detour) == (True, "18 km")


def test_filter_pills() -> None:
    pills = v.filter_pills({Filter.ALLE: 7, Filter.NEU: 5}, Filter.NEU)
    assert [(p.value, p.label, p.count, p.active) for p in pills[:3]] == [
        ("alle", "Alle", 7, False),
        ("neu", "Neu", 5, True),
        ("uebernommen", "Übernommen", 0, False),
    ]


def test_spark_bars() -> None:
    assert v.spark([0, 0, 2, 4, 4]) == [(0, False), (0, False), (5, True), (10, True), (10, True)]
    assert v.spark([0] * 4)[-1] == (0, True)
    assert v.spark([]) == []


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (SearchState(0, None, None, None), "Keine aktive Suche"),
        (SearchState(1, None, None, None), "nächster Lauf unbekannt"),
        (SearchState(2, NOW, None, None), "nächster Lauf jetzt"),
        (SearchState(2, NOW.replace(minute=3, second=30), None, None), "in 3 Min."),
    ],
)
def test_search_line(state: SearchState, expected: str) -> None:
    assert expected in v.search_line(state, NOW)


def test_last_run_line() -> None:
    assert v.last_run_line(SearchState(0, None, None, None)) == "Noch kein Suchlauf"
    assert v.last_run_line(SearchState(1, None, NOW, 1214)) == (
        "Letzter Lauf 10:00 · 1.214 Angebote geprüft"
    )
    assert v.last_run_line(SearchState(1, None, NOW, None)).endswith("Anzahl unbekannt")


def cover(days: int, covered: int, unplaced: int = 0) -> Coverage:
    all_days = tuple(date(2026, 12, 7 + i) for i in range(days))
    return Coverage(days=all_days, covered=all_days[:covered], unplaced_tours=unplaced)


def test_coverage_tile_and_rings() -> None:
    items = [
        VehicleCoverage("XX-TS 001", cover(3, 3)),
        VehicleCoverage("XX-TS 002", cover(3, 1, unplaced=1)),
        VehicleCoverage("XX-TS 003", cover(3, 0)),
        VehicleCoverage("XX-TS 004", cover(0, 0)),
    ]

    tile = v.coverage_tile(items, 3)
    rings = [v.coverage_ring(item) for item in items]

    assert (tile.percent, tile.target_days) == (44, 3)
    assert tile.bars == [("XX-TS 001", 100), ("XX-TS 002", 33), ("XX-TS 003", 0), ("XX-TS 004", 0)]
    assert [(r.percent, r.css, r.days, r.offset) for r in rings] == [
        (100, "is-full", "3 von 3 Tagen", "0.0"),
        (33, "is-low", "1 von 3 Tagen · 1 Tour ohne Zeiten nicht gezählt", "117.9"),
        (0, "is-low", "nicht verplant", "175.9"),
        (None, "is-none", "keine Einsatztage", "175.9"),
    ]
    assert v.coverage_ring(VehicleCoverage("X", cover(2, 1))).css == "is-half"


def tour(status: TourStatus = TourStatus.AKTIV, times: bool = True) -> TourRow:
    def stop(n: int, kind: StopType, place: Location, hour: int) -> StopPlan:
        at = NOW.replace(hour=hour) if times else None
        return StopPlan(
            sequence=n, stop_type=kind, location=place, point=None, window_start=at, window_end=at
        )

    return TourRow(
        id=uuid.UUID(int=9),
        vehicle_id=uuid.UUID(int=2),
        plate="XX-TS 001",
        vehicle_label=None,
        vehicle_class="TRUCK",
        body_type=None,
        status=status,
        source="DIALOG",
        source_ref=None,
        gap_types=None,
        next_search_at=None,
        stops=(stop(1, StopType.PICKUP, HAMBURG, 5), stop(2, StopType.DELIVERY, KOELN, 13)),
        hits=0,
    )


def today(**changes: Any) -> VehicleToday:
    values: dict[str, Any] = {
        "vehicle_id": uuid.UUID(int=2),
        "plate": "XX-TS 001",
        "vehicle_class": "TRUCK",
        "body_type": None,
        "home": KOELN,
        "tour": tour(),
        "gap": OpenGap(GapType.RUECKFAHRT, KOELN, NOW.replace(hour=13, minute=30), False),
        "waiting": 2,
    }
    values.update(changes)
    return VehicleToday(**values)


def test_a_vehicle_with_an_open_gap() -> None:
    line = v.vehicle_line(today(), NOW)
    assert line.route == "Hamburg → Köln"
    assert line.eta == "Ankunft Mo 07.12. 14:00"
    assert line.gap == "Rückfahrt ab Mo 07.12. 14:30 in Köln"
    assert (line.state, line.state_css, line.waiting) == (
        "Rückfahrt offen",
        "is-open",
        "2 Angebote",
    )
    assert line.progress == 50


def test_a_vehicle_without_a_tour_or_with_a_stopped_or_no_gap() -> None:
    idle = v.vehicle_line(today(tour=None, gap=None, waiting=1, home=None), NOW)
    assert (idle.route, idle.eta, idle.state, idle.waiting) == (
        "Ohne Haupttour",
        "Standort unbekannt",
        "Ohne Haupttour",
        "1 Angebot",
    )
    stopped = v.vehicle_line(
        today(gap=OpenGap(GapType.RUECKFAHRT, KOELN, None, True), waiting=0), NOW
    )
    assert (stopped.gap, stopped.state, stopped.waiting) == (
        "Suche für die Lücke abgebrochen",
        "Verplant",
        "–",
    )
    full = v.vehicle_line(today(tour=tour(TourStatus.VOLL), gap=None), NOW)
    assert (full.gap, full.state) == ("verplant bis Mo 07.12. 14:00", "Voll")
    timeless = v.vehicle_line(today(tour=tour(times=False), gap=None), NOW)
    assert (timeless.eta, timeless.gap, timeless.state) == (
        "Ankunft unbekannt",
        "verplant",
        "Verplant",
    )


# --- WP 2.5: weight light, working day, orders (J44, J71, J73, J74) ------------------------------


@pytest.mark.parametrize(
    ("check", "expected"),
    [
        (None, None),
        (
            WeightCheck(light=WeightLight.GRUEN, total_kg=3140, limit_kg=3500),
            ("Gesamtgewicht 3,1 t von 3,5 t (F.1)", "is-green"),
        ),
        (
            WeightCheck(light=WeightLight.ROT, total_kg=3600, limit_kg=3500),
            ("Gesamtgewicht 3,6 t von 3,5 t (F.1)", "is-red"),
        ),
        (
            WeightCheck(light=WeightLight.UNBEKANNT, total_kg=None, limit_kg=3500),
            ("Gesamtgewicht unbekannt von 3,5 t (F.1)", "is-unknown"),
        ),
        (
            WeightCheck(light=WeightLight.UNBEKANNT, total_kg=None, limit_kg=None),
            ("Gesamtgewicht unbekannt", "is-unknown"),
        ),
    ],
)
def test_the_weight_light(check: WeightCheck | None, expected: tuple[str, str] | None) -> None:
    shown = v.weight_view(check)
    assert (None if shown is None else (shown.text, shown.css)) == expected


def test_the_weight_light_in_the_line_and_the_check() -> None:
    green = WeightCheck(light=WeightLight.GRUEN, total_kg=3140, limit_kg=3500)
    line = v.offer_line(row(weight=green))
    assert line.weight is not None and line.weight.css == "is-green"
    assert v.offer_line(row(weight=green, deleted=True)).weight is None
    texts = [c.text for c in v.checks(row(weight=green))]
    assert "Gesamtgewicht 3,1 t von 3,5 t (F.1) – im zulässigen Rahmen" in texts
    unknown = WeightCheck(light=WeightLight.UNBEKANNT, total_kg=None, limit_kg=None)
    assert not any("Gesamtgewicht" in c.text for c in v.checks(row(weight=unknown)))


def test_working_day_hints_carry_their_figures_and_keep_the_windows_ok() -> None:
    reasons = (
        {
            "code": "TIME_WORKDAY_EXCEEDED",
            "severity": "review",
            "message_de": "Entladen erst nach Ende des Arbeitstags",
            "values": {"overtime_min": 90, "workday_min": 480},
        },
        {
            "code": "TIME_WORKDAY_SHORT",
            "severity": "review",
            "message_de": "Vom Arbeitstag bleibt weniger als die Mindest-Restzeit",
            "values": {"remaining_min": 150, "min_remaining_min": 240},
        },
        {
            "code": "TIME_WORKDAY_SHORT",
            "severity": "review",
            "message_de": "Vom Arbeitstag bleibt weniger als die Mindest-Restzeit",
            "values": "kaputt",
        },
    )

    found = [(c.kind, c.text) for c in v.checks(row(reason_codes=reasons))]

    assert ("ok", "Zeitfenster mit Puffer erreichbar") in found
    assert (
        "warn",
        "Entladen ca. 1 h 30 min nach Ende des Arbeitstags (8 h) – Überstunden, bitte entscheiden",
    ) in found
    assert ("warn", "Vom Arbeitstag bleiben nur 2 h 30 min (Mindest-Restzeit 4 h)") in found
    assert ("warn", "Vom Arbeitstag bleibt weniger als die Mindest-Restzeit") in found


@pytest.mark.parametrize(
    ("status", "delivery", "start"),
    [
        (CandidateStatus.UEBERNOMMEN, HAMBURG, "Vorläufig eingeplant"),
        (CandidateStatus.IN_TOUR, HAMBURG, "In die Tour übernommen"),
        (CandidateStatus.ZURUECKGEZOGEN, HAMBURG, "Zurückgezogen"),
        (CandidateStatus.GEMELDET, HAMBURG, None),
    ],
)
def test_the_note_of_an_order(
    status: CandidateStatus, delivery: Location, start: str | None
) -> None:
    note = v.order_note(row(status=status, delivery=delivery))
    if start is None:
        assert note is None
    else:
        assert note is not None and note.startswith(start)


def test_a_provisional_order_names_where_the_search_goes_on() -> None:
    taken = row(status=CandidateStatus.UEBERNOMMEN, can_confirm=True, can_withdraw=True)
    detail = v.offer_detail(taken, set())
    assert detail.order_note is not None and " ab Hamburg. " in detail.order_note
    assert (detail.can_confirm, detail.can_withdraw) == (True, True)
    unknown = v.order_note(row(status=CandidateStatus.UEBERNOMMEN, delivery=None))
    assert unknown is not None and "aus. Bitte" in unknown
    assert v.offer_line(row(status=CandidateStatus.ZURUECKGEZOGEN)).status == "Zurückgezogen"


# --- after "Ablehnen" (WP 2.6, J30) ---------------------------------------------------------------


def _dialog(step: RejectionStep, **values: Any) -> RejectionDialog:
    return RejectionDialog(step, rejected_at=NOW, **values)


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"status": CandidateStatus.GEMELDET}, None),
        ({"status": CandidateStatus.ABGELEHNT}, None),  # rejected before the questions existed
        (
            {"status": CandidateStatus.ABGELEHNT, "rejection": _dialog(RejectionStep.AUSSCHLUSS)},
            "ausschluss",
        ),
        ({"status": CandidateStatus.ABGELEHNT, "rejection": _dialog(RejectionStep.GRUND)}, "grund"),
        ({"status": CandidateStatus.ABGELEHNT, "rejection": _dialog(RejectionStep.FERTIG)}, None),
        (
            {
                "status": CandidateStatus.ABGELEHNT,
                "rejection": _dialog(RejectionStep.AUSSCHLUSS),
                "deleted": True,
            },
            None,
        ),
    ],
)
def test_the_question_that_waits(changes: dict[str, Any], expected: str | None) -> None:
    assert v.question(row(**changes)) == expected
    assert v.offer_detail(row(**changes), ()).question == expected


@pytest.mark.parametrize(
    ("dialog", "expected"),
    [
        (None, None),
        (_dialog(RejectionStep.AUSSCHLUSS), None),
        (
            _dialog(RejectionStep.GRUND, scope=RejectionScope.TOUR),
            "Abgelehnt · Ausgeschlossen: nur diese Tour",
        ),
        (
            _dialog(RejectionStep.FERTIG, scope=RejectionScope.ALLE, reason=RejectionReason.ZEIT),
            "Abgelehnt · Ausgeschlossen: alle Fahrzeuge · Grund: Zeit",
        ),
        (
            _dialog(RejectionStep.FERTIG),
            (
                "Abgelehnt · Ausgeschlossen: nein · Grund: keiner. Es erscheint hier wieder, "
                "wenn sich das Angebot ändert."
            ),
        ),
    ],
)
def test_the_note_after_ablehnen(dialog: RejectionDialog | None, expected: str | None) -> None:
    rejected = row(status=CandidateStatus.ABGELEHNT, rejection=dialog)

    assert v.rejection_note(rejected) == expected
    assert v.rejection_note(row(status=CandidateStatus.GEMELDET, rejection=dialog)) is None
