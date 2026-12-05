"""Normalisation of raw exchange offers (DATA_MODEL 3.6): one test per mock scenario, unknown and
unreadable fields, hashes and the deletion deadline at the end of the loading day."""

import copy
import hashlib
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from hypothesis import given
from hypothesis import strategies as st

from dispo_assistent.core.localtime import end_of_local_day
from dispo_assistent.core.schemas import Location, LocationPrecision
from dispo_assistent.exchange.mock import MOCK_DEEP_LINK_HOST, load_fixture_offers
from dispo_assistent.exchange.schemas import Provider, RawOffer
from dispo_assistent.offers.normalize import (
    COUNTRY_TIME_ZONES,
    NORMALIZER_VERSION,
    mark_unknown_postal_codes,
    normalize_offer,
)
from dispo_assistent.offers.schemas import DataQualityFlag as Flag
from dispo_assistent.offers.schemas import NormalizedOffer

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = {
    offer["id"]: offer
    for offer in load_fixture_offers(ROOT / "fixtures" / "exchange" / "freight-offers")
}
FETCHED_AT = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
HOSTS = frozenset({MOCK_DEEP_LINK_HOST})


def utc(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=UTC)


def de(postal_code: str, city: str) -> Location:
    return Location(country="DE", postal_code=postal_code, city=city)


def payload(public_id: str = "MOCK-0001") -> dict[str, Any]:
    return copy.deepcopy(FIXTURES[public_id])


def normalize(data: dict[str, Any], fetched_at: datetime = FETCHED_AT) -> NormalizedOffer:
    return normalize_offer(
        RawOffer.from_payload(data, fetched_at), source=Provider.MOCK, deep_link_hosts=HOSTS
    )


def fixture(public_id: str) -> NormalizedOffer:
    return normalize(payload(public_id))


def first_place(data: dict[str, Any]) -> dict[str, Any]:
    place: dict[str, Any] = data["loadingPlaces"][0]
    return place


# --- one test per scenario (fixtures/exchange/README.md) -----------------------------------


def test_complete_offer() -> None:
    offer = fixture("MOCK-0001")
    assert offer.source == Provider.MOCK
    assert offer.public_id == "MOCK-0001"
    assert offer.public_id_hash == hashlib.sha256(b"MOCK-0001").hexdigest()
    assert offer.deep_link == "https://mock.exchange.test/freight/MOCK-0001"
    assert offer.pickup_location == de("44135", "Dortmund")
    assert offer.delivery_location == de("28195", "Bremen")
    assert (offer.pickup_window_start, offer.pickup_window_end) == (
        utc(2026, 12, 8, 7, 0),
        utc(2026, 12, 8, 11, 0),
    )
    assert (offer.delivery_window_start, offer.delivery_window_end) == (
        utc(2026, 12, 8, 13, 0),
        utc(2026, 12, 8, 17, 0),
    )
    assert offer.weight_kg == 800
    assert offer.loading_meters == Decimal("3.20")
    assert (offer.length_cm, offer.width_cm, offer.height_cm) == (None, None, None)
    assert (offer.pallets, offer.pieces) == (None, None)
    assert offer.required_body_types == ("BOX", "CURTAIN")
    assert offer.required_equipment == ()
    assert offer.dangerous_goods is None
    assert (offer.price_amount, offer.price_currency) == (Decimal("380.00"), "EUR")
    assert offer.provider_company_ref is None
    assert (
        offer.free_text == "TEST Stückgut, 2 Paletten\nTEST Rampe vorhanden, bitte vorher anrufen"
    )
    assert offer.data_quality == (Flag.COMPLETE,)
    assert offer.unparseable_fields == ()
    assert offer.fetched_at == FETCHED_AT
    assert offer.retention_until == utc(2026, 12, 8, 23, 0)  # end of D1 in Europe/Berlin
    assert offer.normalizer_version == NORMALIZER_VERSION


def test_complete_offer_on_the_a9() -> None:
    offer = fixture("MOCK-0002")
    assert (offer.pickup_location, offer.delivery_location) == (
        de("04109", "Leipzig"),
        de("90402", "Nürnberg"),
    )
    assert offer.required_body_types == ("CURTAIN",)  # CURTAIN_SIDER and TAUTLINER
    assert (offer.weight_kg, offer.loading_meters) == (600, Decimal("2.40"))
    assert offer.data_quality == (Flag.COMPLETE,)


def test_weight_missing() -> None:
    offer = fixture("MOCK-0003")
    assert offer.weight_kg is None
    assert offer.data_quality == (Flag.MISSING_WEIGHT,)


def test_loading_meters_missing() -> None:
    offer = fixture("MOCK-0004")
    assert offer.loading_meters is None
    assert offer.data_quality == (Flag.MISSING_LDM,)


def test_price_missing_and_free_text_kept_verbatim() -> None:
    offer = fixture("MOCK-0005")
    assert (offer.price_amount, offer.price_currency) == (None, None)
    assert offer.data_quality == (Flag.MISSING_PRICE,)
    assert offer.free_text == "TEST *Kisten* _eilig_ [Link](https://x.test)"  # escaped on output


def test_oversize() -> None:
    offer = fixture("MOCK-0006")
    assert offer.loading_meters == Decimal("6.80")
    assert offer.data_quality == (Flag.COMPLETE,)


def test_tail_lift_required() -> None:
    offer = fixture("MOCK-0007")
    assert offer.required_equipment == ("TAIL_LIFT",)
    assert offer.dangerous_goods is None
    assert offer.pickup_location == de("06108", "Halle (Saale)")


def test_dangerous_goods() -> None:
    offer = fixture("MOCK-0008")
    assert offer.required_equipment == ("ADR",)
    assert offer.dangerous_goods is True


def test_expired_offer_is_normalised_and_deleted_at_the_end_of_its_loading_day() -> None:
    offer = fixture("MOCK-0009")
    assert (offer.pickup_window_start, offer.pickup_window_end) == (
        utc(2026, 12, 7, 5, 0),
        utc(2026, 12, 7, 7, 0),
    )
    assert offer.retention_until == utc(2026, 12, 7, 23, 0)
    assert offer.data_quality == (Flag.COMPLETE,)  # expiry is a matching rule, not data quality


def test_contradictory_dates() -> None:
    offer = fixture("MOCK-0010")
    assert offer.delivery_window_end == utc(2026, 12, 7, 17, 0)
    assert offer.pickup_window_start == utc(2026, 12, 8, 7, 0)
    assert offer.data_quality == (Flag.CONTRADICTORY,)


def test_outside_the_corridor() -> None:
    offer = fixture("MOCK-0011")
    assert (offer.pickup_location, offer.delivery_location) == (
        de("34117", "Kassel"),
        de("30159", "Hannover"),
    )
    assert offer.data_quality == (Flag.COMPLETE,)


def test_wrong_direction() -> None:
    offer = fixture("MOCK-0012")
    assert (offer.pickup_location, offer.delivery_location) == (
        de("28195", "Bremen"),
        de("44135", "Dortmund"),
    )
    assert offer.data_quality == (Flag.COMPLETE,)


def test_overweight() -> None:
    assert fixture("MOCK-0013").weight_kg == 2400


def test_body_type_without_a_match_in_the_own_catalogue() -> None:
    assert fixture("MOCK-0014").required_body_types == ("OTHER",)


def test_every_fixture_has_a_scenario_test() -> None:
    assert sorted(FIXTURES) == [f"MOCK-{n:04d}" for n in range(1, 15)]


# --- unknown or unreadable fields become None with a flag ---------------------------------


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("weight_t", "schwer"),
        ("weight_t", 1.234),
        ("weight_t", -1),
        ("weight_t", 100),
        ("weight_t", True),
        ("weight_t", float("nan")),
    ],
)
def test_unreadable_weight_becomes_unknown(field: str, value: object) -> None:
    data = payload()
    data[field] = value
    offer = normalize(data)
    assert offer.weight_kg is None
    assert offer.data_quality == (Flag.UNPARSEABLE_FIELD,)
    assert offer.unparseable_fields == ("weight_t",)


@pytest.mark.parametrize("value", ["lang", 120, -0.5, 3.125, None])
def test_unreadable_or_null_length_becomes_unknown(value: object) -> None:
    data = payload()
    data["length_m"] = value
    offer = normalize(data)
    assert offer.loading_meters is None
    expected = (Flag.MISSING_LDM,) if value is None else (Flag.UNPARSEABLE_FIELD,)
    assert offer.data_quality == expected


@pytest.mark.parametrize(
    "price",
    [{"amount": "viel", "currency": "EUR"}, {"amount": 0, "currency": "EUR"}, "380 EUR", []],
)
def test_unreadable_price_becomes_unknown(price: object) -> None:
    data = payload()
    data["price"] = price
    offer = normalize(data)
    assert (offer.price_amount, offer.price_currency) == (None, None)
    assert offer.data_quality == (Flag.UNPARSEABLE_FIELD,)


@pytest.mark.parametrize("currency", ["XYZ", "eur", None, 978])
def test_unknown_currency_keeps_the_amount(currency: object) -> None:
    data = payload()
    data["price"] = {"amount": 380, "currency": currency}
    offer = normalize(data)
    assert (offer.price_amount, offer.price_currency) == (Decimal("380.00"), None)
    assert offer.data_quality == (Flag.CURRENCY_UNKNOWN,)


@pytest.mark.parametrize(
    "link",
    [
        "http://mock.exchange.test/freight/MOCK-0001",
        "https://evil.test/freight/MOCK-0001",
        "https://user@mock.exchange.test/freight/MOCK-0001",
        "https://mock.exchange.test:8443/freight/MOCK-0001",
        "javascript:alert(1)",
        "https://mock.exchange.test/" + "x" * 100,
        17,
    ],
)
def test_deep_links_outside_the_allow_list_are_dropped(link: object) -> None:
    data = payload()
    data["deeplink"] = link
    offer = normalize(data)
    assert offer.deep_link is None
    assert offer.unparseable_fields == ("deeplink",)


def test_missing_deep_link_is_unknown_without_a_flag() -> None:
    data = payload()
    del data["deeplink"]
    offer = normalize(data)
    assert offer.deep_link is None
    assert offer.data_quality == (Flag.COMPLETE,)


def test_deep_link_host_is_compared_case_insensitively() -> None:
    data = payload()
    data["deeplink"] = "https://MOCK.exchange.TEST/freight/MOCK-0001"
    assert normalize(data).deep_link == "https://MOCK.exchange.TEST/freight/MOCK-0001"


def test_partial_postal_code_is_an_area_with_a_flag() -> None:
    data = payload()
    first_place(data)["address"]["postalCode"] = "441"
    offer = normalize(data)
    assert offer.pickup_location == Location(
        country="DE", postal_code="441", city="Dortmund", precision=LocationPrecision.POSTAL_AREA
    )
    assert offer.data_quality == (Flag.POSTAL_CODE_PARTIAL,)


@pytest.mark.parametrize(
    ("change", "flags"),
    [
        ({"postalCode": "ABCDE"}, (Flag.UNPARSEABLE_FIELD,)),
        ({"postalCode": ""}, (Flag.MISSING_LOCATION,)),
        ({"postalCode": None}, (Flag.MISSING_LOCATION,)),
        ({"country": "Deutschland"}, (Flag.UNPARSEABLE_FIELD,)),
        ({"country": None}, (Flag.MISSING_LOCATION,)),
    ],
)
def test_unusable_addresses_leave_the_location_unknown(
    change: dict[str, Any], flags: tuple[Flag, ...]
) -> None:
    data = payload()
    first_place(data)["address"].update(change)
    offer = normalize(data)
    assert offer.pickup_location is None
    assert set(flags) <= set(offer.data_quality)


def test_foreign_postal_codes_are_kept_as_given() -> None:
    data = payload()
    first_place(data)["address"].update({"country": "NL", "postalCode": "7511 JN", "city": None})
    offer = normalize(data)
    assert offer.pickup_location == Location(country="NL", postal_code="7511 JN")
    assert offer.pickup_window_start == utc(2026, 12, 8, 7, 0)  # Europe/Amsterdam, also CET


def test_missing_address_is_a_missing_location() -> None:
    data = payload()
    del first_place(data)["address"]
    offer = normalize(data)
    assert offer.pickup_location is None
    assert Flag.MISSING_LOCATION in offer.data_quality


def test_city_that_is_not_text_is_dropped_with_a_flag() -> None:
    data = payload()
    first_place(data)["address"]["city"] = 44135
    offer = normalize(data)
    assert offer.pickup_location == Location(country="DE", postal_code="44135")
    assert offer.unparseable_fields == ("loadingPlaces[0].address.city",)


def test_times_missing_mean_the_whole_day() -> None:
    data = payload()
    del first_place(data)["startTime"]
    del first_place(data)["endTime"]
    offer = normalize(data)
    assert (offer.pickup_window_start, offer.pickup_window_end) == (
        utc(2026, 12, 7, 23, 0),
        utc(2026, 12, 8, 23, 0),
    )
    assert offer.data_quality == (Flag.COMPLETE,)


def test_unreadable_time_counts_as_missing_with_a_flag() -> None:
    data = payload()
    first_place(data)["startTime"] = "8 Uhr"
    offer = normalize(data)
    assert offer.pickup_window_start == utc(2026, 12, 7, 23, 0)
    assert offer.unparseable_fields == ("loadingPlaces[0].startTime",)


def test_a_single_known_date_stands_for_both() -> None:
    data = payload()
    del first_place(data)["earliestLoadingDate"]
    offer = normalize(data)
    assert offer.pickup_window_start == utc(2026, 12, 8, 7, 0)  # from latestLoadingDate
    assert offer.data_quality == (Flag.COMPLETE,)

    data = payload()
    first_place(data)["latestLoadingDate"] = "übermorgen"
    offer = normalize(data)
    assert offer.pickup_window_end == utc(2026, 12, 8, 11, 0)
    assert offer.unparseable_fields == ("loadingPlaces[0].latestLoadingDate",)


def test_missing_dates_leave_the_window_unknown_and_delete_at_the_end_of_the_fetch_day() -> None:
    data = payload()
    for key in ("earliestLoadingDate", "latestLoadingDate"):
        del first_place(data)[key]
    offer = normalize(data, fetched_at=utc(2026, 12, 7, 23, 30))  # already 08.12. in Berlin
    assert (offer.pickup_window_start, offer.pickup_window_end) == (None, None)
    assert offer.data_quality == (Flag.MISSING_DATES,)
    assert offer.retention_until == utc(2026, 12, 8, 23, 0)


def test_window_starting_after_it_ends_is_contradictory() -> None:
    data = payload()
    first_place(data).update({"startTime": "15:00", "endTime": "09:00"})
    assert normalize(data).data_quality == (Flag.CONTRADICTORY,)


def test_country_without_a_known_time_zone_leaves_the_window_unknown() -> None:
    data = payload()
    first_place(data)["address"]["country"] = "CN"
    offer = normalize(data)
    assert offer.pickup_location == Location(country="CN", postal_code="44135", city="Dortmund")
    assert (offer.pickup_window_start, offer.pickup_window_end) == (None, None)
    assert offer.unparseable_fields == ("loadingPlaces[0].timezone",)
    assert offer.retention_until == utc(2026, 12, 8, 23, 0)  # the loading date is still known


@pytest.mark.parametrize("places", [None, "kaputt", [], ["LOADING", "UNLOADING"]])
def test_without_usable_places_location_and_dates_are_missing(places: object) -> None:
    data = payload()
    data["loadingPlaces"] = places
    offer = normalize(data)
    assert (offer.pickup_location, offer.delivery_location) == (None, None)
    assert {Flag.MISSING_LOCATION, Flag.MISSING_DATES} <= set(offer.data_quality)
    assert offer.retention_until == utc(2026, 12, 7, 23, 0)  # end of the fetch day


def test_single_place_is_missing_the_delivery() -> None:
    data = payload()
    data["loadingPlaces"] = data["loadingPlaces"][:1]
    offer = normalize(data)
    assert offer.pickup_location == de("44135", "Dortmund")
    assert offer.delivery_location is None
    assert {Flag.MISSING_LOCATION, Flag.MISSING_DATES} <= set(offer.data_quality)


def test_places_in_the_wrong_role_are_contradictory() -> None:
    data = payload()
    first_place(data)["loadingType"] = "UNLOADING"
    assert normalize(data).data_quality == (Flag.CONTRADICTORY,)


def test_intermediate_places_are_ignored_but_first_and_last_count() -> None:
    data = payload()
    stop = copy.deepcopy(first_place(data))
    stop["address"].update({"postalCode": "49074", "city": "Osnabrück"})
    data["loadingPlaces"].insert(1, stop)
    offer = normalize(data)
    assert (offer.pickup_location, offer.delivery_location) == (
        de("44135", "Dortmund"),
        de("28195", "Bremen"),
    )


@pytest.mark.parametrize(
    ("properties", "bodies", "equipment", "dangerous", "unparseable"),
    [
        ({"body": ["HOVERCRAFT"], "type": ["TRAILER"]}, ("OTHER",), (), None, True),
        ({"type": ["TRAILER"]}, (), (), None, True),
        ("BOX", (), (), None, True),
        (
            {"body": ["PLATFORM", "VAN_CAR"], "type": ["TRAILER"], "equipment": ["SECOND_DRIVER"]},
            ("FLATBED", "PANEL_VAN"),
            ("SECOND_DRIVER",),
            None,
            False,
        ),
        (
            {"body": ["BOX"], "type": ["TRAILER"], "equipment": ["JETPACK", "ACCESS_RAMP"]},
            ("BOX",),
            ("JETPACK", "RAMP"),
            None,
            True,
        ),
        (
            {
                "body": ["BOX", 7],
                "type": ["TRAILER"],
                "equipment": [
                    "FIXED_LOADING_CRANE",
                    "PORTABLE_PUMP_TRUCK",
                    "ADR_EQUIPMENT_SET",
                    "TAIL_LIFT",
                ],
            },
            ("BOX",),
            ("ADR", "LOADING_CRANE", "PALLET_JACK", "TAIL_LIFT"),
            True,
            True,
        ),
        (
            {"body": ["BOX"], "type": ["TRAILER"], "equipment": "TAIL_LIFT"},
            ("BOX",),
            (),
            None,
            True,
        ),
    ],
)
def test_vehicle_properties_map_to_the_own_catalogue(
    properties: object,
    bodies: tuple[str, ...],
    equipment: tuple[str, ...],
    dangerous: bool | None,
    unparseable: bool,
) -> None:
    data = payload()
    data["vehicleProperties"] = properties
    offer = normalize(data)
    assert offer.required_body_types == bodies
    assert offer.required_equipment == equipment
    assert offer.dangerous_goods is dangerous
    assert (Flag.UNPARSEABLE_FIELD in offer.data_quality) is unparseable


def test_free_text_that_is_not_text_is_dropped_with_a_flag() -> None:
    data = payload()
    data["freightDescription"] = ["TEST"]
    del data["publicRemark"]
    offer = normalize(data)
    assert offer.free_text is None
    assert offer.unparseable_fields == ("freightDescription",)


def test_unknown_extra_fields_are_ignored() -> None:
    data = payload()
    data["somethingNew"] = {"nested": True}
    assert normalize(data) == fixture("MOCK-0001")


def test_normalisation_does_not_change_the_raw_payload() -> None:
    data = payload()
    before = copy.deepcopy(data)
    raw = RawOffer.from_payload(data, FETCHED_AT)
    normalize_offer(raw, source=Provider.MOCK, deep_link_hosts=HOSTS)
    assert raw.payload == before


# --- hashes -------------------------------------------------------------------------------


def test_content_hash_follows_decision_relevant_fields_only() -> None:
    base = fixture("MOCK-0001").content_hash
    assert len(base) == 64

    cosmetic = payload()
    cosmetic["freightDescription"] = "TEST anderer Text"
    cosmetic["deeplink"] = "https://mock.exchange.test/freight/anders"
    cosmetic["creationDateTime"] = "2026-12-06T18:00:00Z"
    cosmetic["customer"]["name"] = "TEST-Anbieter 99"
    assert normalize(cosmetic).content_hash == base
    assert normalize(payload(), fetched_at=utc(2026, 12, 7, 15, 0)).content_hash == base

    for change in (
        {"price": {"amount": 390, "currency": "EUR"}},
        {"weight_t": 0.9},
        {"length_m": 3.3},
        {"vehicleProperties": {"body": ["BOX"], "type": ["TRAILER"]}},
    ):
        changed = payload()
        changed.update(change)
        assert normalize(changed).content_hash != base, change

    later = payload()
    first_place(later)["endTime"] = "13:00"
    assert normalize(later).content_hash != base


def test_unknown_postal_codes_add_a_flag_but_keep_the_hash() -> None:
    offer = fixture("MOCK-0001")
    marked = mark_unknown_postal_codes(offer, pickup=True, delivery=False)
    assert marked.data_quality == (Flag.POSTAL_CODE_UNKNOWN,)
    assert marked.content_hash == offer.content_hash
    assert mark_unknown_postal_codes(offer, pickup=False, delivery=False) == offer
    flagged = mark_unknown_postal_codes(fixture("MOCK-0003"), pickup=True, delivery=True)
    assert flagged.data_quality == (Flag.MISSING_WEIGHT, Flag.POSTAL_CODE_UNKNOWN)


# --- deletion deadline: end of the loading day in Europe/Berlin ---------------------------


@pytest.mark.parametrize(
    ("loading_day", "retention"),
    [
        ("2026-03-29", utc(2026, 3, 29, 22, 0)),  # summer time starts: 23-hour day
        ("2026-10-25", utc(2026, 10, 25, 23, 0)),  # summer time ends: 25-hour day
        ("2026-07-01", utc(2026, 7, 1, 22, 0)),
        ("2026-12-31", utc(2026, 12, 31, 23, 0)),
    ],
)
def test_retention_ends_with_the_loading_day_also_when_the_clocks_change(
    loading_day: str, retention: datetime
) -> None:
    data = payload()
    first_place(data)["earliestLoadingDate"] = loading_day
    first_place(data)["latestLoadingDate"] = loading_day
    assert normalize(data).retention_until == retention


def test_retention_uses_the_latest_loading_date() -> None:
    data = payload()
    first_place(data)["latestLoadingDate"] = "2026-12-10"
    assert normalize(data).retention_until == utc(2026, 12, 10, 23, 0)


def test_windows_on_the_day_summer_time_starts() -> None:
    data = payload()
    first_place(data).update(
        {"earliestLoadingDate": "2026-03-29", "latestLoadingDate": "2026-03-29"}
    )
    offer = normalize(data)
    assert offer.pickup_window_start == utc(2026, 3, 29, 6, 0)  # 08:00 CEST
    assert offer.pickup_window_end == utc(2026, 3, 29, 10, 0)


@given(st.dates(min_value=date(2024, 1, 1), max_value=date(2035, 12, 31)))
def test_retention_is_always_the_end_of_the_local_loading_day(day: date) -> None:
    data = payload()
    first_place(data)["earliestLoadingDate"] = day.isoformat()
    first_place(data)["latestLoadingDate"] = day.isoformat()
    assert normalize(data).retention_until == end_of_local_day(day)


def test_every_listed_time_zone_exists() -> None:
    for country, name in COUNTRY_TIME_ZONES.items():
        assert ZoneInfo(name).key == name, country


@pytest.mark.parametrize(
    ("change", "path"),
    [
        ({"address": "44135 Dortmund"}, "loadingPlaces[0].address"),
        (
            {"address": {"country": "DE", "postalCode": 44135}},
            "loadingPlaces[0].address.postalCode",
        ),
        (
            {"address": {"country": "NL", "postalCode": "nl-75"}},
            "loadingPlaces[0].address.postalCode",
        ),
        ({"earliestLoadingDate": 20261208}, "loadingPlaces[0].earliestLoadingDate"),
        ({"loadingType": 1}, None),
    ],
)
def test_unreadable_place_fields_are_flagged(change: dict[str, Any], path: str | None) -> None:
    data = payload()
    first_place(data).update(change)
    offer = normalize(data)
    if path is None:
        assert Flag.CONTRADICTORY in offer.data_quality
    else:
        assert path in offer.unparseable_fields


def test_deep_link_with_an_unreadable_port_is_dropped() -> None:
    data = payload()
    data["deeplink"] = "https://mock.exchange.test:port/freight/MOCK-0001"
    assert normalize(data).deep_link is None


def test_several_bad_values_name_their_field_once() -> None:
    data = payload()
    data["vehicleProperties"] = {"body": ["HOVERCRAFT", 7], "type": ["TRAILER"], "equipment": [7]}
    offer = normalize(data)
    assert offer.required_body_types == ("OTHER",)
    assert offer.unparseable_fields == ("vehicleProperties.body", "vehicleProperties.equipment")


def test_blank_free_text_counts_as_none() -> None:
    data = payload()
    data["freightDescription"] = "   "
    data["publicRemark"] = ""
    assert normalize(data).free_text is None
