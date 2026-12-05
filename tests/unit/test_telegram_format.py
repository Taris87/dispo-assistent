"""Telegram messages: a snapshot of every kind, the field list, escaping, callback payloads."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from dispo_assistent.core.schemas import Location
from dispo_assistent.matching.schemas import CandidateOutcome
from dispo_assistent.telegram.format import (
    Button,
    CandidateCounts,
    CandidateView,
    GapView,
    StopView,
    TourReport,
    TourView,
    VehicleOverview,
    escape,
    render_candidate,
    render_decided,
    render_overview,
    render_tour_header,
    render_vehicle_status,
)
from dispo_assistent.telegram.payloads import CallbackAction, decode_callback, encode_callback
from dispo_assistent.telegram.schemas import TelegramField
from dispo_assistent.tours.schemas import GapType, StopType, TourStatus

ALL_FIELDS = tuple(TelegramField)
CANDIDATE = uuid.UUID("01a20000-0000-7000-8000-000000000001")
GAP = uuid.UUID("01a20000-0000-7000-8000-000000000002")


def utc(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=UTC)


def place(postal_code: str, city: str | None) -> Location:
    return Location(country="DE", postal_code=postal_code, city=city)


TOUR = TourView(
    plate="XX-TS 001",
    status=TourStatus.AKTIV,
    stops=(
        StopView(StopType.PICKUP, place("20095", "Hamburg"), utc(7, 5), utc(7, 7)),
        StopView(StopType.DELIVERY, place("50667", "Köln"), utc(7, 12), utc(7, 14)),
    ),
    gaps=(
        GapView(
            gap_id=GAP,
            gap_type=GapType.RUECKFAHRT,
            start=place("50667", "Köln"),
            end=place("20095", "Hamburg"),
            earliest_start=utc(7, 14, 30),
            latest_end=None,
            search_stopped=False,
        ),
    ),
    next_search_at=utc(7, 9, 30),
)

HIT = CandidateView(
    candidate_id=CANDIDATE,
    outcome=CandidateOutcome.TREFFER,
    gap_type=GapType.RUECKFAHRT,
    public_id="MOCK-0001",
    pickup_location=place("44135", "Dortmund"),
    pickup_window=(utc(8, 5), utc(8, 17)),
    delivery_location=place("28195", "Bremen"),
    delivery_window=(utc(8, 7), utc(8, 19)),
    weight_kg=800,
    loading_meters=Decimal("3.20"),
    body_types=("BOX", "CURTAIN"),
    price_amount=Decimal("380.00"),
    price_currency="EUR",
    revenue_per_km_eur=Decimal("1.597"),
    detour_m=35_012,
    routing_provider="ors",
    review_hints=(),
    deep_link="https://mock.exchange.test/freight/MOCK-0001",
)

REVIEW = CandidateView(
    candidate_id=CANDIDATE,
    outcome=CandidateOutcome.PRUEFFALL,
    gap_type=GapType.RUECKFAHRT,
    public_id="MOCK-0003",
    pickup_location=place("48143", "Münster"),
    pickup_window=(utc(8, 5), utc(8, 17)),
    delivery_location=place("28195", "Bremen"),
    delivery_window=(None, None),
    weight_kg=None,
    loading_meters=Decimal("2.40"),
    body_types=(),
    price_amount=None,
    price_currency=None,
    revenue_per_km_eur=None,
    detour_m=None,
    routing_provider=None,
    review_hints=("Gewicht im Angebot fehlt", "Kein Routing-Ergebnis"),
    deep_link=None,
)


# --- snapshots ---


def test_tour_header() -> None:
    message = render_tour_header(TOUR)
    assert message.text == (
        "<b>Haupttour XX-TS 001</b> · aktiv\n"
        "Laden: 20095 Hamburg · Mo 07.12. 06:00–08:00\n"
        "Entladen: 50667 Köln · Mo 07.12. 13:00–15:00\n"
        "\n"
        "Rückfahrt 50667 Köln → 20095 Hamburg ab Mo 07.12. 15:30 · Suche läuft"
    )
    assert message.buttons == (
        (Button("Rückfahrt bis Hamburg: Suche beenden", callback_data=f"s:{GAP}"),),
    )


def test_tour_header_with_a_stopped_search() -> None:
    stopped = TOUR.gaps[0]._replace(search_stopped=True, latest_end=utc(8, 5))
    message = render_tour_header(TOUR._replace(gaps=(stopped,), status=TourStatus.VOLL))
    assert message.text.splitlines()[0] == "<b>Haupttour XX-TS 001</b> · voll"
    assert message.text.splitlines()[-1] == (
        "Rückfahrt 50667 Köln → 20095 Hamburg ab Mo 07.12. 15:30 bis Di 08.12. 06:00"
        " · Suche beendet bis zum Endpunkt"
    )
    assert message.buttons == (
        (Button("Rückfahrt bis Hamburg: Suche wieder aufnehmen", callback_data=f"r:{GAP}"),),
    )


def test_hit() -> None:
    view = HIT._replace(approach_m=93_499, approach_s=4_200, approach_from=place("50667", "Köln"))
    message, sent = render_candidate(view, ALL_FIELDS)
    assert message.text == (
        "<b>Treffer</b> · Rückfahrt\n"
        "Laden: 44135 Dortmund · Di 08.12. 06:00–18:00\n"
        "Entladen: 28195 Bremen · Di 08.12. 08:00–20:00\n"
        "Gewicht: 800 kg · Lademeter: 3,20 · Aufbau: Koffer oder Plane\n"
        "Preis: 380,00 EUR · Erlös je km: 1,60 EUR\n"
        "Umweg: 35 km (ORS)\n"
        "Anfahrt ab Köln: 93 km, ca. 1 h 10 min\n"
        "Angebot: MOCK-0001"
    )
    assert message.buttons == (
        (
            Button("Übernehme ich", callback_data=f"u:{CANDIDATE}"),
            Button("Ablehnen", callback_data=f"a:{CANDIDATE}"),
        ),
    )
    assert TelegramField.REVIEW_HINTS not in sent  # nothing to hint at
    assert set(sent) == set(ALL_FIELDS) - {TelegramField.REVIEW_HINTS}


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(2_700, "ca. 45 min"), (3_600, "ca. 1 h"), (3_629, "ca. 1 h"), (3_631, "ca. 1 h 1 min")],
)
def test_the_approach_time_is_rounded_to_minutes(seconds: int, text: str) -> None:
    view = HIT._replace(approach_m=50_000, approach_s=seconds, approach_from=place("50667", None))
    message, _ = render_candidate(view, (TelegramField.APPROACH_KM,))
    assert message.text == f"<b>Treffer</b>\nAnfahrt ab 50667: 50 km, {text}"


def test_review_case_shows_unknown_values_and_the_hints() -> None:
    message, sent = render_candidate(REVIEW, ALL_FIELDS)
    assert message.text == (
        "<b>Prüffall</b> · Rückfahrt\n"
        "Laden: 48143 Münster · Di 08.12. 06:00–18:00\n"
        "Entladen: 28195 Bremen · Zeit unbekannt\n"
        "Gewicht: unbekannt · Lademeter: 2,40 · Aufbau: beliebig\n"
        "Preis: unbekannt · Erlös je km: unbekannt\n"
        "Umweg: unbekannt\n"
        "Anfahrt: unbekannt\n"
        "Prüfhinweise: Gewicht im Angebot fehlt; Kein Routing-Ergebnis\n"
        "Angebot: MOCK-0003"
    )
    assert TelegramField.REVIEW_HINTS in sent


def test_taken_over_shows_who_and_the_link() -> None:
    message = render_decided(HIT, ALL_FIELDS, taken_over=True, by="Admin (Seed)")
    assert message.text.endswith("\n\n<b>Übernommen von Admin (Seed)</b>")
    assert message.text.startswith("<b>Treffer</b> · Rückfahrt\n")
    assert message.buttons == (
        (
            Button(
                "Angebot in der Frachtbörse öffnen",
                url="https://mock.exchange.test/freight/MOCK-0001",
            ),
        ),
    )


def test_taken_over_without_a_link() -> None:
    message = render_decided(REVIEW, ALL_FIELDS, taken_over=True, by="Admin (Seed)")
    assert message.buttons == ()


def test_rejected_shows_who_and_no_buttons() -> None:
    message = render_decided(HIT, ALL_FIELDS, taken_over=False, by="Admin (Seed)")
    assert message.text.endswith("\n\n<b>Abgelehnt von Admin (Seed)</b>")
    assert message.buttons == ()


def test_vehicle_status_lists_the_taken_over_orders_of_each_tour() -> None:
    counts = CandidateCounts(reported=3, waiting=1, taken_over=2, rejected=0)
    first = HIT._replace(approach_m=93_499, approach_from=place("50667", "Köln"))
    second = REVIEW._replace(public_id="MOCK-0003")
    message = render_vehicle_status(
        "XX-TS 001", [TourReport(TOUR, counts, (first, second, None))], ALL_FIELDS
    )
    assert message.text == (
        "<b>Status XX-TS 001</b>\n"
        "\n"
        "Haupttour · aktiv · nächste Suche Mo 07.12. 10:30\n"
        "Laden: 20095 Hamburg · Mo 07.12. 06:00–08:00\n"
        "Entladen: 50667 Köln · Mo 07.12. 13:00–15:00\n"
        "Rückfahrt 50667 Köln → 20095 Hamburg ab Mo 07.12. 15:30 · Suche läuft\n"
        "Übernommen: 44135 Dortmund → 28195 Bremen · Di 08.12. 06:00–18:00"
        " · Anfahrt ab Köln 93 km · Angebot MOCK-0001\n"
        "Übernommen: 48143 Münster → 28195 Bremen · Di 08.12. 06:00–18:00"
        " · Anfahrt unbekannt · Angebot MOCK-0003\n"
        "Übernommen: Angebotsinhalt nach dem Ladetag gelöscht\n"
        "Gemeldet: 3 · wartend: 1 · übernommen: 2 · abgelehnt: 0"
    )
    assert message.buttons == ()


def test_taken_over_orders_show_only_released_fields() -> None:
    counts = CandidateCounts(reported=1, waiting=0, taken_over=1, rejected=0)
    fields = (TelegramField.PICKUP_LOCATION, TelegramField.DELIVERY_LOCATION)
    message = render_vehicle_status("XX-TS 001", [TourReport(TOUR, counts, (HIT,))], fields)
    assert "Übernommen: 44135 Dortmund → 28195 Bremen\n" in message.text
    assert "MOCK-0001" not in message.text
    bare = render_vehicle_status("XX-TS 001", [TourReport(TOUR, counts, (HIT,))], ())
    assert "Übernommen: Auftrag\n" in bare.text


def test_vehicle_status_without_tours() -> None:
    message = render_vehicle_status("XX-TS 002", [], ALL_FIELDS)
    assert message.text == "<b>Status XX-TS 002</b>\n\nKeine bestätigten Touren."


def test_overview() -> None:
    message = render_overview(
        [
            VehicleOverview("XX-TS 001", tours=1, stopped_gaps=0, next_search_at=utc(7, 9, 30)),
            VehicleOverview("XX-TS 002", tours=0, stopped_gaps=0, next_search_at=None),
            VehicleOverview("XX-TS 003", tours=2, stopped_gaps=1, next_search_at=utc(8, 6)),
        ]
    )
    assert message.text == (
        "<b>Status aller Fahrzeuge</b>\n"
        "XX-TS 001: 1 Tour · nächste Suche Mo 07.12. 10:30\n"
        "XX-TS 002: keine Tour\n"
        "XX-TS 003: 2 Touren · 1 Suche beendet · nächste Suche Di 08.12. 07:00\n"
        "\n"
        "Details mit /status im Thema des Fahrzeugs."
    )


# --- field list ---


def test_only_released_fields_are_sent() -> None:
    fields = (TelegramField.PICKUP_LOCATION, TelegramField.DELIVERY_LOCATION)
    message, sent = render_candidate(HIT, fields)
    assert message.text == ("<b>Treffer</b>\nLaden: 44135 Dortmund\nEntladen: 28195 Bremen")
    assert sent == fields


def test_the_offer_reference_never_shows_without_release() -> None:
    message, sent = render_candidate(HIT, (TelegramField.GAP_TYPE,))
    assert "MOCK-0001" not in message.text
    assert sent == (TelegramField.GAP_TYPE,)


# --- escaping ---

HOSTILE = '*fett* _kursiv_ [Link](https://evil.test) <b>x</b> & "q" `code`'


def test_escape_neutralises_html() -> None:
    assert escape('<b>x</b> & "q"') == "&lt;b&gt;x&lt;/b&gt; &amp; &quot;q&quot;"


def test_markdown_and_html_injection_in_offer_values_stays_text() -> None:
    hostile = HIT._replace(
        pickup_location=place("44135", HOSTILE),
        public_id=HOSTILE,
        body_types=("OTHER",),
    )
    message, _ = render_candidate(hostile, ALL_FIELDS)
    assert "<b>x</b>" not in message.text
    assert "&lt;b&gt;x&lt;/b&gt;" in message.text
    assert "[Link](https://evil.test)" in message.text  # literal text in HTML mode, no link
    assert "<a " not in message.text
    assert message.text.count("<b>") == 1  # only our own heading


def test_injection_in_the_display_name_stays_text() -> None:
    message = render_decided(HIT, ALL_FIELDS, taken_over=True, by="<i>Mallory</i>")
    assert "<i>" not in message.text
    assert "&lt;i&gt;Mallory&lt;/i&gt;" in message.text


# --- callback payloads ---


@pytest.mark.parametrize("action", list(CallbackAction))
def test_payload_round_trip(action: CallbackAction) -> None:
    data = encode_callback(action, CANDIDATE)
    assert len(data.encode()) <= 64  # Telegram's limit for callback_data
    assert decode_callback(data) == (action, CANDIDATE)


@pytest.mark.parametrize(
    "data",
    [
        None,
        "",
        "u",
        "u:",
        "x:" + str(CANDIDATE),
        "u:not-a-uuid",
        "u:" + str(CANDIDATE) + ":extra",
        "U:" + str(CANDIDATE),
        "u:" + str(CANDIDATE).upper(),
        "u: " + str(CANDIDATE),
        "u:" + "0" * 32,
    ],
)
def test_manipulated_payloads_are_rejected(data: str | None) -> None:
    assert decode_callback(data) is None


# --- edge cases ---


def test_windows_over_two_days_places_without_city_and_unknown_gap_times() -> None:
    gap = TOUR.gaps[0]._replace(end=place("20095", None), earliest_start=None)
    tour = TOUR._replace(
        stops=(StopView(StopType.PICKUP, place("20095", "Hamburg"), utc(7, 22), utc(8, 7)),),
        gaps=(gap,),
    )
    message = render_tour_header(tour)
    assert "Laden: 20095 Hamburg · Mo 07.12. 23:00 – Di 08.12. 08:00" in message.text
    assert message.text.endswith("Rückfahrt 50667 Köln → 20095 · Suche läuft")
    assert message.buttons[0][0].text == "Rückfahrt bis 20095: Suche beenden"


def test_a_tour_without_gaps_has_no_buttons() -> None:
    message = render_tour_header(TOUR._replace(gaps=()))
    assert message.text.count("\n") == 2
    assert message.buttons == ()


def test_status_without_a_next_search_and_several_stopped_gaps() -> None:
    counts = CandidateCounts(reported=0, waiting=0, taken_over=0, rejected=0)
    status = render_vehicle_status(
        "XX-TS 001", [TourReport(TOUR._replace(next_search_at=None), counts, ())], ALL_FIELDS
    )
    assert "Haupttour · aktiv\n" in status.text
    overview = render_overview([VehicleOverview("XX-TS 001", 3, 2, None)])
    assert "XX-TS 001: 3 Touren · 2 Suchen beendet\n" in overview.text


def test_price_without_currency_and_routing_source_without_detour() -> None:
    view = HIT._replace(price_currency=None)
    fields = (TelegramField.PRICE, TelegramField.ROUTING_SOURCE)
    message, sent = render_candidate(view, fields)
    assert message.text == "<b>Treffer</b>\nPreis: 380,00 Währung unbekannt\nRouting: ORS"
    assert sent == fields
    unrouted, _ = render_candidate(REVIEW, fields)
    assert unrouted.text == "<b>Prüffall</b>\nPreis: unbekannt"


def test_each_payload_code_stands_for_its_admin_action() -> None:
    assert {action.admin_action.value for action in CallbackAction} == {
        "UEBERNEHMEN",
        "ABLEHNEN",
        "SUCHE_ABBRECHEN",
        "SUCHE_FORTSETZEN",
    }
