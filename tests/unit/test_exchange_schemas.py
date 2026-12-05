"""Exchange request and raw-offer structures (read-only subset)."""

from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from dispo_assistent.core.errors import InvalidResponse
from dispo_assistent.exchange.schemas import (
    MAX_RESULTS_PER_PAGE,
    DateInterval,
    FreightOfferSearch,
    OfferPage,
    PostalCodeArea,
    PostalCodeAreasArray,
    RawOffer,
    SortingStep,
    TonRange,
    VehicleBody,
    VehicleProperties,
    VehicleType,
    search_request_body,
)

FETCHED_AT = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)


def test_request_body_uses_the_api_field_names_and_adds_paging(
    freight_profile: Callable[..., FreightOfferSearch],
) -> None:
    profile = freight_profile(
        weight_range_t=TonRange(inclusive_maximum=Decimal("1.1")),
        vehicle_properties=VehicleProperties(
            body=(VehicleBody.BOX,), type=(VehicleType.VEHICLE_UP_TO_3_5_T,)
        ),
        sortings=(SortingStep(field="loadingDate"),),
    )
    body = search_request_body(profile, page=2)
    assert body == {
        "sortings": [{"ascending": True, "field": "loadingDate"}],
        "inclusiveRightUpperBoundDateTime": "2026-12-07T09:00:00Z",
        "startLocation": {
            "objectType": "areaSearch",
            "area": {
                "address": {
                    "objectType": "address",
                    "country": "DE",
                    "postalCode": "50667",
                    "city": "Köln",
                },
                "size_km": 50,
            },
        },
        "destinationLocation": {
            "objectType": "areaSearch",
            "area": {
                "address": {
                    "objectType": "address",
                    "country": "DE",
                    "postalCode": "20095",
                    "city": "Hamburg",
                },
                "size_km": 50,
            },
        },
        "loadingDate": {"objectType": "dateInterval", "start": "2026-12-07", "end": "2026-12-14"},
        "weightRange_t": {"inclusiveMaximum": 1.1},
        "vehicleProperties": {"body": ["BOX"], "type": ["VEHICLE_UP_TO_3_5_T"]},
        "firstResult": 2 * MAX_RESULTS_PER_PAGE,
        "maxResults": MAX_RESULTS_PER_PAGE,
    }


def test_request_body_refuses_negative_pages(
    freight_profile: Callable[..., FreightOfferSearch],
) -> None:
    with pytest.raises(ValueError, match="page"):
        search_request_body(freight_profile(), page=-1)


def test_postal_code_areas_are_chosen_by_object_type() -> None:
    profile = FreightOfferSearch.model_validate(
        {
            "inclusiveRightUpperBoundDateTime": "2026-12-07T09:00:00Z",
            "startLocation": {
                "objectType": "postalCodeAreasArray",
                "postalCodeAreas": [{"country": "DE", "postalCodes": ["50", "51"]}],
            },
            "destinationLocation": {
                "objectType": "postalCodeAreasArray",
                "postalCodeAreas": [{"country": "DE", "postalCodes": ["20"]}],
            },
        }
    )
    assert profile.start_location == PostalCodeAreasArray(
        postal_code_areas=(PostalCodeArea(country="DE", postal_codes=("50", "51")),)
    )
    assert profile.inclusive_right_upper_bound_date_time == FETCHED_AT


@pytest.mark.parametrize(
    "change",
    [
        {"inclusive_right_upper_bound_date_time": datetime(2026, 12, 7, 9, 0)},  # noqa: DTZ001
        {"vehicle_properties": {"body": ["SUBMARINE"], "type": ["TRAILER"]}},
        {"vehicle_properties": {"body": [], "type": ["TRAILER"]}},
        {"weight_range_t": {"inclusiveMaximum": "100.00"}},
        {"weight_range_t": {"inclusiveMaximum": "1.234"}},
        {"loading_date": {"start": date(2026, 12, 9), "end": date(2026, 12, 8)}},
        {"unknown_field": 1},
    ],
)
def test_invalid_profiles_are_rejected(
    freight_profile: Callable[..., FreightOfferSearch], change: dict[str, Any]
) -> None:
    with pytest.raises(ValidationError):
        freight_profile(**change)


def test_date_interval_accepts_a_single_day() -> None:
    interval = DateInterval(start=date(2026, 12, 8), end=date(2026, 12, 8))
    assert interval.model_dump(mode="json") == {
        "objectType": "dateInterval",
        "start": "2026-12-08",
        "end": "2026-12-08",
    }


def test_raw_offer_wraps_an_object_with_an_id() -> None:
    raw = RawOffer.from_payload({"id": "MOCK-0001", "weight_t": 1.0}, FETCHED_AT)
    assert raw.public_id == "MOCK-0001"
    assert raw.payload == {"id": "MOCK-0001", "weight_t": 1.0}
    assert raw.fetched_at == FETCHED_AT


@pytest.mark.parametrize(
    "payload",
    [["MOCK-0001"], "MOCK-0001", {}, {"id": 17}, {"id": ""}, {"id": "X" * 31}],
)
def test_raw_offer_refuses_payloads_without_a_usable_id(payload: object) -> None:
    with pytest.raises(InvalidResponse):
        RawOffer.from_payload(payload, FETCHED_AT)


def test_offer_page_holds_at_most_one_api_page() -> None:
    offers = tuple(
        RawOffer.from_payload({"id": f"MOCK-{n:04d}"}, FETCHED_AT)
        for n in range(MAX_RESULTS_PER_PAGE + 1)
    )
    assert len(OfferPage(page=0, offers=offers[:-1], has_more=True).offers) == 30
    with pytest.raises(ValidationError):
        OfferPage(page=0, offers=offers, has_more=True)
