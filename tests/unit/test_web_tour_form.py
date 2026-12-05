"""The tour form of the web app (WP 2.3, mockup "Touren"): every field on its own, an
empty field means unknown (RULES.md rule 3), local times in Europe/Berlin."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError
from starlette.datastructures import ImmutableMultiDict

from dispo_assistent.core.schemas import Location
from dispo_assistent.exchange.schemas import Provider
from dispo_assistent.offers.schemas import DataQualityFlag, NormalizedOffer
from dispo_assistent.tours.schemas import (
    PlaceInput,
    StopInput,
    StopType,
    TourInput,
    TourSource,
    stop_drafts,
)
from dispo_assistent.web.tour_form import (
    EMPTY_FORM,
    form_from_offer,
    parse_tour_form,
)

VEHICLE = uuid.UUID("01a23c14-0000-7000-8000-000000000001")
VALID: dict[str, str] = {
    "vehicle_id": str(VEHICLE),
    "source": "DIALOG",
    "source_ref": "A-4711",
    "pickup_country": "DE",
    "pickup_postal_code": "20095",
    "pickup_city": "",
    "pickup_from": "2026-12-07T06:00",
    "pickup_to": "2026-12-07T08:00",
    "delivery_country": "DE",
    "delivery_postal_code": "50667",
    "delivery_city": "",
    "delivery_from": "2026-12-07T13:00",
    "delivery_to": "2026-12-07T15:00",
    "weight_kg": "900",
    "loading_meters": "3,6",
}


def parse(**changes: str) -> tuple[TourInput | None, dict[str, str]]:
    return parse_tour_form(ImmutableMultiDict({**VALID, **changes}))


def test_a_complete_form_becomes_a_tour_input_in_utc() -> None:
    data, errors = parse()

    assert errors == {}
    assert data is not None
    assert data.vehicle_id == VEHICLE
    assert data.source is TourSource.DIALOG
    assert data.source_ref == "A-4711"
    assert data.pickup.place == PlaceInput(country="DE", postal_code="20095")
    assert data.pickup.window_start == datetime(2026, 12, 7, 5, 0, tzinfo=UTC)  # 06:00 Berlin
    assert data.delivery.window_end == datetime(2026, 12, 7, 14, 0, tzinfo=UTC)
    assert (data.weight_kg, data.loading_meters) == (900, Decimal("3.6"))


def test_summer_time_is_converted_with_two_hours() -> None:
    data, _ = parse(pickup_from="2026-07-01T06:00", pickup_to="", delivery_from="", delivery_to="")
    assert data is not None
    assert data.pickup.window_start == datetime(2026, 7, 1, 4, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "field", ["pickup_from", "pickup_to", "delivery_from", "delivery_to", "weight_kg"]
)
def test_an_empty_field_stays_unknown(field: str) -> None:
    data, errors = parse(**{field: ""})

    assert errors == {}
    assert data is not None
    values = {
        "pickup_from": data.pickup.window_start,
        "pickup_to": data.pickup.window_end,
        "delivery_from": data.delivery.window_start,
        "delivery_to": data.delivery.window_end,
        "weight_kg": data.weight_kg,
    }
    assert values[field] is None


def test_empty_reference_and_city_are_none_and_the_country_is_upper_case() -> None:
    data, errors = parse(source_ref="  ", pickup_city="  ", pickup_country="de")
    assert errors == {}
    assert data is not None
    assert data.source_ref is None
    assert (data.pickup.place.city, data.pickup.place.country) == (None, "DE")


def test_a_city_picks_one_of_several_places() -> None:
    data, _ = parse(pickup_city=" Hamburg HafenCity ")
    assert data is not None
    assert data.pickup.place.city == "Hamburg HafenCity"


def test_the_weight_accepts_a_thousands_point() -> None:
    data, _ = parse(weight_kg="1.100")
    assert data is not None
    assert data.weight_kg == 1100


@pytest.mark.parametrize(
    ("changes", "field", "message"),
    [
        ({"vehicle_id": ""}, "vehicle_id", "Bitte ein Fahrzeug wählen."),
        ({"vehicle_id": "kein-uuid"}, "vehicle_id", "Bitte ein Fahrzeug wählen."),
        ({"pickup_postal_code": ""}, "pickup_postal_code", "PLZ fehlt."),
        ({"delivery_postal_code": "<b>"}, "delivery_postal_code", "Bitte eine gültige PLZ"),
        ({"pickup_country": "Deutschland"}, "pickup_country", "zweistellig"),
        ({"pickup_city": "x" * 81}, "pickup_city", "höchstens 80 Zeichen"),
        ({"pickup_from": "morgen"}, "pickup_from", "Datum und Uhrzeit"),
        ({"pickup_to": "2026-12-07T05:00"}, "pickup_to", "endet vor seinem Beginn"),
        ({"delivery_to": "2026-12-07T05:00", "delivery_from": ""}, "delivery_to", "vor dem Beginn"),
        ({"weight_kg": "0"}, "weight_kg", "zwischen 1 und 100.000"),
        ({"weight_kg": "9,5"}, "weight_kg", "ganze Zahl"),
        ({"loading_meters": "abc"}, "loading_meters", "Zahl"),
        ({"loading_meters": "1,234"}, "loading_meters", "zwei Nachkommastellen"),
        ({"loading_meters": "120"}, "loading_meters", "zwischen 0,01 und 99,99"),
        ({"source_ref": "<script>"}, "source_ref", "Buchstaben, Ziffern"),
        ({"source_ref": "x" * 65}, "source_ref", "bis 64 Zeichen"),
    ],
)
def test_every_wrong_field_gets_its_own_german_message(
    changes: dict[str, str], field: str, message: str
) -> None:
    data, errors = parse(**changes)

    assert data is None
    assert field in errors
    assert message in errors[field]


def test_an_unknown_source_is_a_dialog() -> None:
    data, _ = parse(source="ERFUNDEN")
    assert data is not None
    assert data.source is TourSource.DIALOG


def test_the_lookup_keeps_its_source() -> None:
    data, _ = parse(source="EXCHANGE_LOOKUP", source_ref="MOCK-0001")
    assert data is not None
    assert (data.source, data.source_ref) == (TourSource.EXCHANGE_LOOKUP, "MOCK-0001")


def test_the_empty_form_starts_with_germany() -> None:
    assert EMPTY_FORM["pickup_country"] == EMPTY_FORM["delivery_country"] == "DE"
    assert EMPTY_FORM["source"] == "DIALOG"


# --- the tour input itself ---------------------------------------------------------------------


def _input(**changes: Any) -> TourInput:
    values: dict[str, Any] = {
        "vehicle_id": VEHICLE,
        "source": TourSource.DIALOG,
        "pickup": StopInput(place=PlaceInput(country="DE", postal_code="20095")),
        "delivery": StopInput(place=PlaceInput(country="DE", postal_code="50667")),
    }
    values.update(changes)
    return TourInput(**values)


def test_the_stops_carry_the_load_on_and_off() -> None:
    pickup, delivery = stop_drafts(_input(weight_kg=900, loading_meters=Decimal("3.6")))

    assert (pickup.sequence, pickup.stop_type) == (1, StopType.PICKUP)
    assert (delivery.sequence, delivery.stop_type) == (2, StopType.DELIVERY)
    assert (pickup.load_change_kg, pickup.load_change_ldm) == (900, Decimal("3.6"))
    assert (delivery.load_change_kg, delivery.load_change_ldm) == (-900, Decimal("-3.6"))


def test_an_unknown_load_stays_unknown_on_both_stops() -> None:
    pickup, delivery = stop_drafts(_input())
    for stop in (pickup, delivery):
        assert stop.load_change_kg is None
        assert stop.load_change_ldm is None


def test_the_input_refuses_a_window_that_ends_before_it_starts() -> None:
    start = datetime(2026, 12, 7, 8, 0, tzinfo=UTC)
    with pytest.raises(ValidationError):
        StopInput(
            place=PlaceInput(country="DE", postal_code="20095"),
            window_start=start,
            window_end=start.replace(hour=7),
        )


def test_the_input_refuses_an_unloading_before_the_loading() -> None:
    place = PlaceInput(country="DE", postal_code="20095")
    with pytest.raises(ValidationError):
        _input(
            pickup=StopInput(place=place, window_start=datetime(2026, 12, 7, 8, 0, tzinfo=UTC)),
            delivery=StopInput(place=place, window_end=datetime(2026, 12, 7, 7, 0, tzinfo=UTC)),
        )


# --- the form from a looked-up offer -----------------------------------------------------------


def _offer(**changes: Any) -> NormalizedOffer:
    values: dict[str, Any] = {
        "source": Provider.MOCK,
        "public_id": "MOCK-0001",
        "public_id_hash": "0" * 64,
        "deep_link": None,
        "content_hash": "1" * 64,
        "pickup_location": Location(country="DE", postal_code="20095", city="Hamburg"),
        "delivery_location": Location(country="DE", postal_code="50667", city="Köln"),
        "pickup_window_start": datetime(2026, 12, 7, 5, 0, tzinfo=UTC),
        "pickup_window_end": datetime(2026, 12, 7, 7, 0, tzinfo=UTC),
        "delivery_window_start": None,
        "delivery_window_end": datetime(2026, 12, 7, 14, 0, tzinfo=UTC),
        "weight_kg": 900,
        "loading_meters": Decimal("3.60"),
        "required_body_types": (),
        "required_equipment": (),
        "dangerous_goods": None,
        "price_amount": None,
        "price_currency": None,
        "free_text": None,
        "data_quality": (DataQualityFlag.COMPLETE,),
        "unparseable_fields": (),
        "fetched_at": datetime(2026, 12, 7, 9, 0, tzinfo=UTC),
        "retention_until": datetime(2026, 12, 7, 23, 0, tzinfo=UTC),
        "normalizer_version": "1",
    }
    values.update(changes)
    return NormalizedOffer(**values)


def test_a_looked_up_offer_fills_the_form_in_local_time() -> None:
    values = form_from_offer(_offer())

    assert values["source"] == "EXCHANGE_LOOKUP"
    assert values["source_ref"] == "MOCK-0001"
    assert (values["pickup_postal_code"], values["pickup_city"]) == ("20095", "Hamburg")
    assert values["pickup_from"] == "2026-12-07T06:00"
    assert values["delivery_from"] == ""  # unknown stays empty
    assert values["delivery_to"] == "2026-12-07T15:00"
    assert (values["weight_kg"], values["loading_meters"]) == ("900", "3,6")


def test_an_offer_without_places_and_load_leaves_the_fields_empty() -> None:
    values = form_from_offer(
        _offer(pickup_location=None, delivery_location=None, weight_kg=None, loading_meters=None)
    )
    assert values["pickup_postal_code"] == values["delivery_postal_code"] == ""
    assert values["pickup_country"] == "DE"
    assert values["weight_kg"] == values["loading_meters"] == ""


def test_the_looked_up_form_parses_back_to_the_same_tour() -> None:
    values = {**form_from_offer(_offer()), "vehicle_id": str(VEHICLE)}
    data, errors = parse_tour_form(ImmutableMultiDict(values))

    assert errors == {}
    assert data is not None
    assert data.pickup.window_start == datetime(2026, 12, 7, 5, 0, tzinfo=UTC)
    assert data.source is TourSource.EXCHANGE_LOOKUP
