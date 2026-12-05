"""German texts of the tour page (WP 2.3): windows, progress, the "Ablauf" and the hits."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from dispo_assistent.core.schemas import Location
from dispo_assistent.matching.schemas import CandidateStatus
from dispo_assistent.tours.schemas import (
    GapType,
    OrderPlan,
    OrderStop,
    ReturnChoice,
    StopOrigin,
    StopPlan,
    StopType,
    TourStatus,
)
from dispo_assistent.web.tour_view import (
    city,
    form_from_tour,
    gap_choice,
    gap_view,
    hit_view,
    hits_text,
    moment,
    place,
    planned_stops,
    progress,
    return_choice,
    steps,
    tour_card,
    vehicle_options,
    vehicle_type,
    window,
)
from dispo_assistent.worker.tour_views import (
    GapRow,
    HitRow,
    TourDetail,
    TourRow,
    TourSettings,
    VehicleChoice,
)

D0 = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)  # Monday 10:00 in Berlin
HAMBURG = Location(country="DE", postal_code="20095", city="Hamburg Altstadt")
KOELN = Location(country="DE", postal_code="50667", city="Köln")


def stop(sequence: int, kind: StopType, location: Location, **changes: Any) -> StopPlan:
    values: dict[str, Any] = {
        "sequence": sequence,
        "stop_type": kind,
        "location": location,
        "point": None,
        "window_start": None,
        "window_end": None,
    }
    values.update(changes)
    return StopPlan(**values)


def row(**changes: Any) -> TourRow:
    values: dict[str, Any] = {
        "id": uuid.UUID(int=1),
        "vehicle_id": uuid.UUID(int=2),
        "plate": "XX-TS 001",
        "vehicle_label": "TEST-01",
        "vehicle_class": "VAN",
        "body_type": "BOX",
        "status": TourStatus.AKTIV,
        "source": "DIALOG",
        "source_ref": None,
        "gap_types": None,
        "next_search_at": None,
        "stops": (
            stop(
                1,
                StopType.PICKUP,
                HAMBURG,
                window_start=D0 - timedelta(hours=4),
                window_end=D0 - timedelta(hours=2),
                load_change_kg=1100,
                load_change_ldm=Decimal("3.60"),
            ),
            stop(
                2,
                StopType.DELIVERY,
                KOELN,
                window_start=D0 + timedelta(hours=3),
                window_end=D0 + timedelta(hours=4),
                load_change_kg=-1100,
                load_change_ldm=Decimal("-3.60"),
            ),
        ),
        "hits": 0,
    }
    values.update(changes)
    return TourRow(**values)


def detail(tour: TourRow | None = None, gaps: tuple[GapRow, ...] = ()) -> TourDetail:
    return TourDetail(
        row=tour or row(),
        route=None,
        stop_points=(),
        gaps=gaps,
        hits=(),
        hidden_hits=0,
        settings=TourSettings(corridor_km=30, detour_km=100, start_buffer_min=30),
    )


def back_gap(**changes: Any) -> GapRow:
    values: dict[str, Any] = {
        "id": uuid.UUID(int=3),
        "gap_type": GapType.RUECKFAHRT,
        "start": KOELN,
        "end": HAMBURG,
        "earliest_start": D0 + timedelta(hours=4, minutes=30),
        "latest_end": None,
        "search_stopped": False,
        "line": None,
    }
    values.update(changes)
    return GapRow(**values)


def test_moments_and_windows_in_berlin_time() -> None:
    assert moment(D0) == "Mo 07.12. 10:00"
    assert moment(None) is None
    assert window(D0, D0 + timedelta(hours=2)) == "Mo 07.12. 10:00–12:00"
    assert window(D0, D0 + timedelta(days=1)) == "Mo 07.12. 10:00 – Di 08.12. 10:00"
    assert window(D0, None) == "ab Mo 07.12. 10:00"
    assert window(None, D0) == "bis Mo 07.12. 10:00"
    assert window(None, None) is None


def test_places_and_cities() -> None:
    assert place(HAMBURG) == "Hamburg Altstadt (20095)"
    assert place(Location(country="DE", postal_code="20095")) == "DE 20095"
    assert place(None) is None
    assert city(None) == "unbekannt"
    assert city(Location(country="AT", postal_code="1010")) == "AT 1010"


def test_progress_follows_the_time_and_stays_unknown_without_times() -> None:
    tour = row()
    assert progress(tour, D0 - timedelta(days=1)) == 0
    assert progress(tour, D0) == 50
    assert progress(tour, D0 + timedelta(days=1)) == 100
    unknown = row(stops=(stop(1, StopType.PICKUP, HAMBURG), stop(2, StopType.DELIVERY, KOELN)))
    assert progress(unknown, D0) is None


def test_the_card_of_a_tour() -> None:
    card = tour_card(row(hits=3), D0, uuid.UUID(int=1))

    assert (card.plate, card.status, card.status_css) == ("XX-TS 001", "Suche läuft", "is-active")
    assert card.route == "Hamburg Altstadt → Köln"
    assert card.span == "Mo 07.12. 06:00 → Mo 07.12. 14:00"
    assert (card.hits, card.has_hits, card.selected) == ("3 Treffer entlang der Route", True, True)
    assert card.vehicle == "Transporter · Koffer"
    unknown = tour_card(
        row(stops=(stop(1, StopType.PICKUP, HAMBURG), stop(2, StopType.DELIVERY, KOELN))),
        D0,
        None,
    )
    assert (unknown.span, unknown.progress, unknown.selected) == (None, None, False)
    assert hits_text(0) == "Noch keine Treffer"


def test_the_flow_shows_the_stops_the_buffer_and_when_the_vehicle_is_free() -> None:
    flow = steps(detail(gaps=(back_gap(),)), D0)

    assert [(s.title, s.state) for s in flow] == [
        ("Beladung Hamburg Altstadt", "done"),
        ("Entladung Köln", "next"),
        ("Puffer 30 min", "next"),
        ("Frei ab Mo 07.12. 14:30", "free"),
    ]
    assert flow[0].sub == "Mo 07.12. 06:00–08:00 · 1.100 kg · 3,6 LDM"
    assert flow[3].sub == "Standort Köln · Rückladung gesucht"


def test_the_flow_while_unloading_and_with_unknown_values() -> None:
    now_unloading = steps(detail(), D0 + timedelta(hours=3, minutes=30))
    assert now_unloading[1].state == "now"
    unknown = steps(
        detail(
            row(stops=(stop(1, StopType.PICKUP, HAMBURG), stop(2, StopType.DELIVERY, KOELN))),
            gaps=(back_gap(earliest_start=None),),
        ),
        D0,
    )
    assert unknown[0].sub == "Zeitfenster unbekannt"
    assert (unknown[2].sub, unknown[3].title) == (None, "Frei ab unbekannt")


def test_a_gap_says_whether_it_is_searched() -> None:
    searched = gap_view(back_gap())
    stopped = gap_view(back_gap(search_stopped=True, earliest_start=None))

    assert (searched.title, searched.route) == ("Rückfahrt", "Köln → Hamburg Altstadt")
    assert searched.when == "ab Mo 07.12. 14:30 · bis offen"
    assert searched.searching and not stopped.searching
    assert searched.id == back_gap().id  # the forms "Suche abbrechen/fortsetzen" need it
    assert stopped.when == "ab unbekannt · bis offen"


def hit(**changes: Any) -> HitRow:
    values: dict[str, Any] = {
        "candidate_id": uuid.UUID(int=4),
        "status": CandidateStatus.GEMELDET,
        "outcome": "TREFFER",
        "pickup": KOELN,
        "delivery": HAMBURG,
        "pickup_window": (D0, D0 + timedelta(hours=2)),
        "price_amount": Decimal("640.00"),
        "price_currency": "EUR",
        "revenue_per_km_eur": Decimal("1.234"),
        "pickup_point": None,
    }
    values.update(changes)
    return HitRow(**values)


def test_a_hit_shows_route_price_and_status() -> None:
    shown = hit_view(1, hit())

    assert (shown.number, shown.route) == (1, "Köln → Hamburg Altstadt")
    assert (shown.price, shown.per_km) == ("640 €", "1,23 €/km")
    assert (shown.status, shown.review) == ("Neu", False)


def test_a_hit_given_away_names_the_plate() -> None:
    shown = hit_view(3, hit(status=CandidateStatus.VERGEBEN, taken_by="XX-TS 002"))
    unknown = hit_view(4, hit(status=CandidateStatus.VERGEBEN))

    assert (shown.status, shown.status_css) == ("Vergeben an XX-TS 002", "is-rejected")
    assert unknown.status == "Vergeben"


def test_a_hit_with_unknown_values_and_another_currency() -> None:
    review = hit_view(
        2,
        hit(
            status=CandidateStatus.UEBERNOMMEN,
            outcome="PRUEFFALL",
            price_amount=None,
            revenue_per_km_eur=None,
            pickup_window=(None, None),
        ),
    )
    swiss = hit_view(3, hit(price_currency="CHF"))

    assert (review.price, review.per_km, review.when) == (None, None, None)
    assert (review.status, review.review) == ("Übernommen", True)
    assert swiss.price == "640 CHF"


def test_the_gap_choice_marks_the_types_of_stage_2() -> None:
    choice = gap_choice(detail(row(gap_types=(GapType.ZULADUNG,))))

    assert choice == [
        ("RUECKFAHRT", "Rückfahrt", False, True),
        ("ZULADUNG", "Zuladung", True, False),
        ("ANFAHRT", "Anfahrt", False, False),
        ("ZWISCHEN_AUFTRAEGEN", "Zwischen Aufträgen", False, False),
    ]


def test_the_vehicle_options_keep_an_inactive_current_vehicle() -> None:
    def choice(number: int, active: bool) -> VehicleChoice:
        return VehicleChoice(
            id=uuid.UUID(int=number),
            plate=f"XX-TS 00{number}",
            label=None,
            vehicle_class="TRUCK",
            body_type=None,
            is_active=active,
            home=None,
        )

    choices = [choice(1, True), choice(2, False), choice(3, False)]

    assert [label for _, label in vehicle_options(choices)] == ["XX-TS 001 · LKW"]
    assert [label for _, label in vehicle_options(choices, uuid.UUID(int=2))] == [
        "XX-TS 001 · LKW",
        "XX-TS 002 · LKW (inaktiv)",
    ]
    assert vehicle_type("OTHER", "FLATBED") == "Sonstiges Fahrzeug · Pritsche / Ladefläche"


def test_the_change_form_is_filled_from_the_tour() -> None:
    values = form_from_tour(detail())

    assert values["pickup_postal_code"] == "20095"
    assert values["pickup_city"] == "Hamburg Altstadt"
    assert values["pickup_from"] == "2026-12-07T06:00"
    assert values["delivery_to"] == "2026-12-07T14:00"
    assert (values["weight_kg"], values["loading_meters"]) == ("1100", "3,6")
    assert values["source_ref"] == ""
    unknown = form_from_tour(
        detail(row(stops=(stop(1, StopType.PICKUP, HAMBURG), stop(2, StopType.DELIVERY, KOELN))))
    )
    assert unknown["pickup_from"] == unknown["weight_kg"] == unknown["loading_meters"] == ""


# --- WP 2.5: orders in the flow and the return choice (J43, J44) ---------------------------------

DORTMUND = Location(country="DE", postal_code="44135", city="Dortmund")
BREMEN = Location(country="DE", postal_code="28195", city="Bremen")


def order(candidate: int, pickup: Location, delivery: Location) -> OrderPlan:
    return OrderPlan(
        candidate_id=uuid.UUID(int=candidate),
        pickup=OrderStop(
            location=pickup, point=None, window_start=D0 + timedelta(hours=6), window_end=None
        ),
        delivery=OrderStop(
            location=delivery, point=None, window_start=None, window_end=D0 + timedelta(hours=9)
        ),
        weight_kg=600,
        loading_meters=None,
    )


def test_the_flow_marks_orders_in_the_tour_and_provisional_ones() -> None:
    confirmed = order(7, KOELN, DORTMUND)
    base = row()
    in_tour = (
        *base.stops,
        *(
            s.model_copy(update={"origin": StopOrigin.ZWISCHENTOUR})
            for s in (
                stop(3, StopType.PICKUP, KOELN, candidate_id=confirmed.candidate_id),
                stop(4, StopType.DELIVERY, DORTMUND, candidate_id=confirmed.candidate_id),
            )
        ),
    )
    plan = replace(
        detail(row(stops=in_tour), gaps=(back_gap(start=BREMEN),)),
        orders=(order(8, DORTMUND, BREMEN),),
    )

    titles = [s.title for s in steps(plan, D0)]

    assert titles[:6] == [
        "Beladung Hamburg Altstadt",
        "Entladung Köln",
        "Beladung Köln · Auftrag",
        "Entladung Dortmund · Auftrag",
        "Beladung Dortmund · Auftrag, vorläufig",
        "Entladung Bremen · Auftrag, vorläufig",
    ]
    assert steps(plan, D0)[5].sub == "bis Mo 07.12. 19:00 · 600 kg"


def test_planned_stops_without_tour_stops_start_at_one() -> None:
    stops = planned_stops((), (order(8, DORTMUND, BREMEN),))
    assert [(s.sequence, provisional) for s, provisional in stops] == [(1, True), (2, True)]


def test_the_return_choice_marks_the_chosen_one() -> None:
    assert return_choice(detail()) == [
        ("offen", "Nicht gewählt – es wird gesucht wie bei „komplett“", True),
        ("komplett", "Komplett mit Aufträgen", False),
        ("ein-auftrag", "Nur ein Auftrag", False),
        ("kein-auftrag", "Kein Auftrag", False),
    ]
    chosen = return_choice(detail(row(return_choice=ReturnChoice.EIN_AUFTRAG)))
    assert [value for value, _label, picked in chosen if picked] == ["ein-auftrag"]


def test_the_change_form_has_no_place_for_a_stop_without_one() -> None:
    unknown = row(
        stops=(
            stop(1, StopType.PICKUP, HAMBURG).model_copy(update={"location": None}),
            stop(2, StopType.DELIVERY, KOELN),
        )
    )
    values = form_from_tour(detail(unknown))
    assert (values["pickup_country"], values["pickup_postal_code"], values["pickup_city"]) == (
        "",
        "",
        "",
    )
