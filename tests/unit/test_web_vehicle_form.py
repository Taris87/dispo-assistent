"""The vehicle form of the web app (WP 2.2, mockup "Fahrzeuge"): every field is
checked on its own with a German message, and an empty field means unknown (`None`, RULES.md
rule 3), never 0 or false."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from starlette.datastructures import ImmutableMultiDict

from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.vehicles.schemas import BodyType, Equipment, VehicleClass, VehicleInput
from dispo_assistent.web.vehicle_form import (
    form_values,
    format_decimal,
    format_tonnes,
    parse_vehicle_form,
    vehicle_card,
    working_days_text,
)

MINIMAL = {"plate": "XX-TS 007", "vehicle_class": "VAN", "countries": "DE"}


def _form(values: dict[str, str], **extra: list[str]) -> ImmutableMultiDict[str, str]:
    pairs = list(values.items())
    for name, items in extra.items():
        pairs.extend((name, item) for item in items)
    return ImmutableMultiDict(pairs)


def _parse(
    values: dict[str, str], **extra: list[str]
) -> tuple[VehicleInput | None, dict[str, str]]:
    return parse_vehicle_form(_form(values, **extra))


def _error(field: str, value: str) -> str:
    data, errors = _parse({**MINIMAL, field: value})
    assert data is None
    assert set(errors) == {field}, errors
    return errors[field]


def test_a_complete_form_becomes_the_input() -> None:
    data, errors = _parse(
        {
            "plate": "XX-TS 007",
            "label": "TEST-07",
            "vehicle_class": "TRUCK",
            "body_type": "CURTAIN",
            "tzgm_kg": "7490",
            "zgg_kg": "7.490",
            "curb_weight_kg": "4800",
            "payload_kg": "2690",
            "cargo_length_cm": "620",
            "cargo_width_cm": "245",
            "cargo_height_cm": "250",
            "loading_meters": "6,2",
            "pallet_capacity_euro": "15",
            "has_tail_lift": "ja",
            "tail_lift_capacity_kg": "1000",
            "side_loading": "nein",
            "has_loading_crane": "nein",
            "adr_equipped": "",
            "home_country": "de",
            "home_postal_code": " 55116 ",
            "home_city": "Mainz",
            "countries": "DE, at,NL",
            "is_active": "on",
        },
        equipment=["STRAPS", "PALLET_JACK"],
        working_days=["1", "2", "3", "4", "5"],
    )

    assert errors == {}
    assert data == VehicleInput(
        plate="XX-TS 007",
        label="TEST-07",
        vehicle_class=VehicleClass.TRUCK,
        body_type=BodyType.CURTAIN,
        tzgm_kg=7490,
        zgg_kg=7490,
        curb_weight_kg=4800,
        payload_kg=2690,
        cargo_length_cm=620,
        cargo_width_cm=245,
        cargo_height_cm=250,
        loading_meters=Decimal("6.2"),
        pallet_capacity_euro=15,
        has_tail_lift=True,
        tail_lift_capacity_kg=1000,
        side_loading=False,
        has_loading_crane=False,
        adr_equipped=None,
        equipment=(Equipment.STRAPS, Equipment.PALLET_JACK),
        home_country="DE",
        home_postal_code="55116",
        home_city="Mainz",
        countries=("DE", "AT", "NL"),
        working_days=(1, 2, 3, 4, 5),
        is_active=True,
    )


def test_empty_fields_mean_unknown_never_zero_or_false() -> None:
    blanks = dict.fromkeys(
        (
            "label",
            "body_type",
            "tzgm_kg",
            "zgg_kg",
            "curb_weight_kg",
            "payload_kg",
            "cargo_length_cm",
            "cargo_width_cm",
            "cargo_height_cm",
            "loading_meters",
            "pallet_capacity_euro",
            "has_tail_lift",
            "tail_lift_capacity_kg",
            "side_loading",
            "has_loading_crane",
            "adr_equipped",
            "home_postal_code",
            "home_city",
        ),
        "   ",
    )
    data, errors = _parse({**MINIMAL, **blanks, "home_country": "DE"})

    assert errors == {}
    assert data is not None
    for name in blanks:
        if name != "home_country":
            assert getattr(data, name) is None, name
    assert data.working_days is None  # no day ticked: the global standard from the settings
    assert data.equipment == ()
    assert data.is_active is False  # an unticked checkbox is "no", not unknown


def test_missing_fields_count_as_empty() -> None:
    data, errors = _parse(MINIMAL)
    assert errors == {}
    assert data is not None
    assert (data.payload_kg, data.has_tail_lift, data.home_postal_code) == (None, None, None)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("payload_kg", "-1", "ganze Zahl"),
        ("payload_kg", "1,5", "ganze Zahl"),
        ("payload_kg", "abc", "ganze Zahl"),
        ("payload_kg", "1.10", "ganze Zahl"),
        ("payload_kg", "100001", "zwischen 0 und 100.000"),
        ("tzgm_kg", "0", "zwischen 1 und 100.000"),
        ("zgg_kg", "0", "zwischen 1 und 100.000"),
        ("curb_weight_kg", "0", "zwischen 1 und 100.000"),
        ("cargo_length_cm", "0", "zwischen 1 und 5.000"),
        ("cargo_width_cm", "5001", "zwischen 1 und 5.000"),
        ("cargo_height_cm", "2.5", "ganze Zahl"),
        ("pallet_capacity_euro", "101", "zwischen 0 und 100"),
        ("tail_lift_capacity_kg", "0", "zwischen 1 und 100.000"),
        ("loading_meters", "0", "zwischen 0,01 und 99,99"),
        ("loading_meters", "100", "zwischen 0,01 und 99,99"),
        ("loading_meters", "4,255", "höchstens zwei Nachkommastellen"),
        ("loading_meters", "vier", "Zahl"),
    ],
)
def test_numbers_are_checked_field_by_field(field: str, value: str, message: str) -> None:
    assert message in _error(field, value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [("1100", 1100), ("1.100", 1100), ("12.000", 12000), ("0", 0), (" 750 ", 750)],
)
def test_whole_numbers_accept_german_thousands_separators(value: str, expected: int) -> None:
    data, errors = _parse({**MINIMAL, "payload_kg": value})
    assert errors == {}
    assert data is not None and data.payload_kg == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [("4,2", Decimal("4.2")), ("13.6", Decimal("13.6")), ("7,25", Decimal("7.25"))],
)
def test_loading_meters_take_comma_or_point(value: str, expected: Decimal) -> None:
    data, errors = _parse({**MINIMAL, "loading_meters": value})
    assert errors == {}
    assert data is not None and data.loading_meters == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [("XX-TS 007", "XX-TS 007"), ("  xx-ts   007 ", "XX-TS 007"), ("xx-ts 8", "XX-TS 8")],
)
def test_the_plate_is_trimmed_and_upper_case(value: str, expected: str) -> None:
    data, errors = _parse({**MINIMAL, "plate": value})
    assert errors == {}
    assert data is not None and data.plate == expected


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("", "Kennzeichen fehlt"),
        ("X", "Kennzeichen"),
        ("<b>XX</b>", "Kennzeichen"),
        ("XX-TS 001 " + "1" * 20, "Kennzeichen"),
    ],
)
def test_a_wrong_plate_is_refused(value: str, message: str) -> None:
    assert message in _error("plate", value)


@pytest.mark.parametrize("field", ["has_tail_lift", "side_loading", "has_loading_crane"])
@pytest.mark.parametrize(("value", "expected"), [("ja", True), ("nein", False), ("", None)])
def test_equipment_columns_are_three_valued(field: str, value: str, expected: bool | None) -> None:
    data, errors = _parse({**MINIMAL, field: value})
    assert errors == {}
    assert data is not None and getattr(data, field) is expected


def test_an_unexpected_choice_is_refused() -> None:
    assert "ja, nein oder unbekannt" in _error("adr_equipped", "vielleicht")
    assert "Fahrzeugklasse" in _error("vehicle_class", "")
    assert "Fahrzeugklasse" in _error("vehicle_class", "BUS")
    assert "Aufbau" in _error("body_type", "CABRIO")


def test_body_type_may_stay_unknown() -> None:
    data, _ = _parse({**MINIMAL, "body_type": ""})
    assert data is not None and data.body_type is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [("DE", ("DE",)), ("de, at ,NL", ("DE", "AT", "NL")), ("DE DE;AT", ("DE", "AT"))],
)
def test_countries_are_a_list_of_codes(value: str, expected: tuple[str, ...]) -> None:
    data, errors = _parse({**MINIMAL, "countries": value})
    assert errors == {}
    assert data is not None and data.countries == expected


@pytest.mark.parametrize(
    ("value", "message"), [("", "mindestens ein Land"), ("DEU", "DEU"), ("D1", "D1")]
)
def test_wrong_countries_are_refused(value: str, message: str) -> None:
    assert message in _error("countries", value)


def test_working_days_are_iso_weekdays_in_order() -> None:
    data, errors = _parse(MINIMAL, working_days=["6", "1", "1", "2"])
    assert errors == {}
    assert data is not None and data.working_days == (1, 2, 6)


@pytest.mark.parametrize("day", ["0", "8", "Mo"])
def test_a_wrong_working_day_is_refused(day: str) -> None:
    data, errors = _parse(MINIMAL, working_days=[day])
    assert data is None
    assert "Einsatztag" in errors["working_days"]


@pytest.mark.parametrize("item", ["TAIL_LIFT", "LOADING_CRANE", "ADR", "JETPACK"])
def test_equipment_list_takes_only_items_without_their_own_field(item: str) -> None:
    data, errors = _parse(MINIMAL, equipment=[item])
    assert data is None
    assert "Ausstattung" in errors["equipment"]


def test_tail_lift_capacity_needs_a_tail_lift() -> None:
    data, errors = _parse({**MINIMAL, "has_tail_lift": "nein", "tail_lift_capacity_kg": "750"})
    assert data is None
    assert "Hebebühne" in errors["tail_lift_capacity_kg"]


@pytest.mark.parametrize(
    ("fields", "error_field", "message"),
    [
        ({"home_postal_code": "55116", "home_country": "DEU"}, "home_country", "Land"),
        ({"home_postal_code": "55116", "home_country": ""}, "home_country", "Land"),
        ({"home_postal_code": "5" * 17}, "home_postal_code", "PLZ"),
        ({"home_postal_code": "", "home_city": "Mainz"}, "home_postal_code", "PLZ"),
    ],
)
def test_home_location_needs_country_and_postal_code(
    fields: dict[str, str], error_field: str, message: str
) -> None:
    data, errors = _parse({**MINIMAL, "home_country": "DE", **fields})
    assert data is None
    assert message in errors[error_field]


def test_a_long_label_is_refused() -> None:
    assert "40 Zeichen" in _error("label", "x" * 41)


def test_several_errors_are_reported_together() -> None:
    data, errors = _parse({"plate": "", "vehicle_class": "VAN", "countries": "", "payload_kg": "x"})
    assert data is None
    assert set(errors) == {"plate", "countries", "payload_kg"}


# --- showing values -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kg", "expected"),
    [(1100, "1,1 t"), (12000, "12 t"), (1150, "1,15 t"), (1155, "1,155 t"), (0, "0 t")],
)
def test_weights_show_in_tonnes_like_the_mockup(kg: int, expected: str) -> None:
    assert format_tonnes(kg) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [(Decimal("4.20"), "4,2"), (Decimal("13.60"), "13,6"), (Decimal("7.25"), "7,25")],
)
def test_decimals_show_with_a_comma(value: Decimal, expected: str) -> None:
    assert format_decimal(value) == expected


@pytest.mark.parametrize(
    ("days", "expected"),
    [
        ((1, 2, 3, 4, 5), "Mo–Fr"),
        ((1, 2, 3, 4, 5, 6, 7), "Mo–So"),
        ((1, 3, 5), "Mo, Mi, Fr"),
        ((6,), "Sa"),
        ((1, 2, 4, 5), "Mo, Di, Do, Fr"),
        (None, "Standard aus den Einstellungen"),
    ],
)
def test_working_days_read_like_a_calendar(days: tuple[int, ...] | None, expected: str) -> None:
    assert working_days_text(days) == expected


def test_form_values_of_a_new_vehicle_start_with_germany_and_active() -> None:
    values = form_values(None)
    assert values["countries"] == "DE"
    assert values["home_country"] == "DE"
    assert values["is_active"] is True
    assert values["plate"] == ""
    assert values["working_days"] == []


# --- cards -------------------------------------------------------------------------------------


def _vehicle(**changes: Any) -> Vehicle:
    now = datetime(2026, 12, 7, 9, tzinfo=UTC)
    values: dict[str, Any] = dict.fromkeys(
        (
            "label",
            "body_type",
            "tzgm_kg",
            "zgg_kg",
            "curb_weight_kg",
            "payload_kg",
            "cargo_length_cm",
            "cargo_width_cm",
            "cargo_height_cm",
            "loading_meters",
            "pallet_capacity_euro",
            "has_tail_lift",
            "tail_lift_capacity_kg",
            "side_loading",
            "has_loading_crane",
            "adr_equipped",
            "home_location",
            "home_point",
            "working_days",
            "telegram_topic_id",
        )
    )
    values.update(
        id=uuid.uuid4(),
        plate="XX-TS 007",
        vehicle_class="TRUCK",
        equipment=[],
        countries=["DE"],
        is_active=True,
        data_sources={},
        created_at=now,
        updated_at=now,
    )
    values.update(changes)
    return Vehicle(**values)


@pytest.mark.parametrize(
    ("changes", "kind"),
    [
        ({"has_loading_crane": True, "vehicle_class": "VAN"}, "kran"),
        ({"vehicle_class": "VAN"}, "transporter"),
        ({"vehicle_class": "TRUCK"}, "pritsche"),
        ({"vehicle_class": "OTHER", "has_loading_crane": False}, "pritsche"),
    ],
)
def test_the_card_draws_the_vehicle_like_the_mockup(changes: dict[str, Any], kind: str) -> None:
    assert vehicle_card(_vehicle(**changes), 0).kind == kind


@pytest.mark.parametrize(
    ("active", "tours", "status", "line"),
    [
        (True, 2, "Aktiv · wird gesucht", "2 aktive Haupttouren"),
        (True, 1, "Aktiv · wird gesucht", "1 aktive Haupttour"),
        (True, 0, "Aktiv · ohne Haupttour", "Keine aktive Haupttour"),
        (True, None, "Aktiv", None),  # the tours could not be loaded
        (False, 3, "Inaktiv · keine Suche", "3 aktive Haupttouren"),
    ],
)
def test_the_card_tells_whether_the_vehicle_is_searched(
    active: bool, tours: int | None, status: str, line: str | None
) -> None:
    card = vehicle_card(_vehicle(is_active=active), tours)
    assert (card.status, card.tours, card.is_active) == (status, line, active)


def test_an_empty_vehicle_names_every_unknown_decision_value() -> None:
    card = vehicle_card(_vehicle(), 0)
    assert (card.payload, card.tzgm, card.loading_meters, card.home, card.body_label) == (
        None,
        None,
        None,
        None,
        None,
    )
    assert card.unknown == (
        "Aufbau",
        "Innenlänge",
        "Innenbreite",
        "Innenhöhe",
        "Hebebühne",
        "Ladekran",
        "ADR",
    )
    assert card.working_days == "Standard aus den Einstellungen"


def test_a_complete_vehicle_shows_its_values() -> None:
    card = vehicle_card(
        _vehicle(
            label="TEST-07",
            vehicle_class="VAN",
            body_type="BOX",
            tzgm_kg=3500,
            payload_kg=1100,
            loading_meters=Decimal("4.20"),
            cargo_length_cm=420,
            cargo_width_cm=210,
            cargo_height_cm=220,
            has_tail_lift=True,
            has_loading_crane=False,
            adr_equipped=False,
            side_loading=True,
            equipment=["TAIL_LIFT", "STRAPS"],
            home_location={"country": "DE", "postal_code": "50667", "city": "Köln"},
            countries=["DE", "AT"],
            working_days=[1, 2, 3, 4, 5],
        ),
        1,
    )
    assert (card.class_label, card.body_label, card.payload, card.tzgm) == (
        "Transporter",
        "Koffer",
        "1,1 t",
        "3,5 t",
    )
    assert (card.loading_meters, card.home, card.countries, card.working_days) == (
        "4,2",
        "50667 Köln",
        "DE, AT",
        "Mo–Fr",
    )
    assert card.equipment == ("Hebebühne", "Spanngurte", "Seitenbeladung")
    assert card.unknown == ()


def test_form_values_of_a_stored_vehicle() -> None:
    values = form_values(
        _vehicle(
            label="TEST-07",
            loading_meters=Decimal("13.60"),
            has_tail_lift=False,
            payload_kg=0,
            equipment=["LOADING_CRANE", "RAMP"],
            home_location={"country": "AT", "postal_code": "1010", "city": "Wien"},
            countries=["DE", "AT"],
            working_days=[6, 7],
        )
    )
    assert values["loading_meters"] == "13,6"
    assert (values["has_tail_lift"], values["side_loading"]) == ("nein", "")
    assert values["payload_kg"] == "0"  # zero is a value, not unknown
    assert values["tzgm_kg"] == ""
    assert values["equipment"] == ["RAMP"]  # the crane has its own field
    assert (values["home_country"], values["home_postal_code"], values["home_city"]) == (
        "AT",
        "1010",
        "Wien",
    )
    assert (values["countries"], values["working_days"]) == ("DE, AT", ["6", "7"])
