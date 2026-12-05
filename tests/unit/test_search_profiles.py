"""Search profile "Umkreis-Paar" (ARCHITECTURE 7.2): a radius around the gap's start and end,
dates within the horizon, capacity and vehicle filters only where the vehicle value is known."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

from dispo_assistent.core.schemas import GeoPoint, Location
from dispo_assistent.exchange.schemas import (
    DateInterval,
    FreightOfferSearch,
    MetreRange,
    TonRange,
    VehicleBody,
    VehicleProperties,
    VehicleType,
    search_request_body,
)
from dispo_assistent.search.profiles import area_pair_profile
from dispo_assistent.search.schemas import ProfileSkipReason
from dispo_assistent.tours.schemas import GapPlan, GapStatus, GapType
from dispo_assistent.vehicles.schemas import VehicleProfile

KOELN = Location(country="DE", postal_code="50667", city="Köln")
HAMBURG = Location(country="DE", postal_code="20095", city="Hamburg")
P_KOELN = GeoPoint(longitude=6.9542, latitude=50.9381)
P_HAMBURG = GeoPoint(longitude=9.9931, latitude=53.5503)
NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)  # Monday 10:00 in Berlin


def gap(**changes: Any) -> GapPlan:
    values: dict[str, Any] = {
        "id": uuid.UUID(int=1),
        "tour_id": uuid.UUID(int=2),
        "vehicle_id": uuid.UUID(int=3),
        "gap_type": GapType.RUECKFAHRT,
        "status": GapStatus.OFFEN,
        "start_location": KOELN,
        "end_location": HAMBURG,
        "start_point": P_KOELN,
        "end_point": P_HAMBURG,
        "earliest_start": datetime(2026, 12, 7, 14, 30, tzinfo=UTC),
        "latest_end": None,
        "free_kg": 1100,
        "free_ldm": Decimal("4.20"),
    }
    values.update(changes)
    return GapPlan(**values)


def vehicle(**changes: Any) -> VehicleProfile:
    values: dict[str, Any] = {
        "id": uuid.UUID(int=3),
        "plate": "XX-TS 001",
        "body_type": "BOX",
        "tzgm_kg": 3500,
        "payload_kg": 1100,
        "loading_meters": Decimal("4.20"),
        "countries": ("DE",),
        "home_location": HAMBURG,
        "home_point": P_HAMBURG,
    }
    values.update(changes)
    return VehicleProfile(**values)


def profile(
    gap_plan: GapPlan | None = None,
    vehicle_profile: VehicleProfile | None = None,
    *,
    radius: float = 50,
    horizon: int = 7,
    now: datetime = NOW,
) -> FreightOfferSearch:
    result = area_pair_profile(
        gap_plan or gap(),
        vehicle_profile or vehicle(),
        area_radius_km=radius,
        horizon_days=horizon,
        now=now,
    )
    assert isinstance(result, FreightOfferSearch), result
    return result


def test_full_vehicle_gives_the_complete_filter_in_exchange_structure() -> None:
    body = search_request_body(profile(), page=0)
    assert body == {
        "inclusiveRightUpperBoundDateTime": "2026-12-07T09:00:00Z",
        "startLocation": {
            "objectType": "areaSearch",
            "area": {
                "address": {
                    "objectType": "address",
                    "country": "DE",
                    "postalCode": "50667",
                    "city": "Köln",
                    "geoCoordinate": {"longitude": 6.9542, "latitude": 50.9381},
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
                    "geoCoordinate": {"longitude": 9.9931, "latitude": 53.5503},
                },
                "size_km": 50,
            },
        },
        "loadingDate": {"objectType": "dateInterval", "start": "2026-12-07", "end": "2026-12-14"},
        "lengthRange_m": {"inclusiveMaximum": 4.2},
        "weightRange_t": {"inclusiveMaximum": 1.1},
        "vehicleProperties": {"body": ["BOX"], "type": ["VEHICLE_UP_TO_3_5_T"]},
        "firstResult": 0,
        "maxResults": 30,
    }


# --- unknown vehicle values set no filter -------------------------------------------------


def test_unknown_free_capacity_sets_no_weight_or_length_filter() -> None:
    result = profile(gap(free_kg=None, free_ldm=None))
    assert (result.weight_range_t, result.length_range_m) == (None, None)


@pytest.mark.parametrize(
    "changes", [{"body_type": None}, {"body_type": "OTHER"}, {"tzgm_kg": None}, {"tzgm_kg": 18000}]
)
def test_unknown_body_or_vehicle_type_sets_no_vehicle_filter(changes: dict[str, Any]) -> None:
    assert profile(vehicle_profile=vehicle(**changes)).vehicle_properties is None


@pytest.mark.parametrize(
    ("body_type", "bodies"),
    [
        ("BOX", (VehicleBody.BOX,)),
        ("CURTAIN", (VehicleBody.CURTAIN_SIDER, VehicleBody.TAUTLINER)),
        ("PANEL_VAN", (VehicleBody.VAN_CAR,)),
        ("FLATBED", (VehicleBody.FLATBED, VehicleBody.PLATFORM)),
    ],
)
def test_body_maps_to_every_matching_exchange_body(
    body_type: str, bodies: tuple[VehicleBody, ...]
) -> None:
    properties = profile(vehicle_profile=vehicle(body_type=body_type)).vehicle_properties
    assert properties == VehicleProperties(body=bodies, type=(VehicleType.VEHICLE_UP_TO_3_5_T,))


@pytest.mark.parametrize(
    ("tzgm_kg", "vehicle_type"),
    [
        (2800, VehicleType.VEHICLE_UP_TO_3_5_T),
        (3500, VehicleType.VEHICLE_UP_TO_3_5_T),
        (3501, VehicleType.VEHICLE_UP_TO_7_5_T),
        (7500, VehicleType.VEHICLE_UP_TO_7_5_T),
        (12000, VehicleType.VEHICLE_UP_TO_12_T),
    ],
)
def test_vehicle_type_follows_the_permissible_total_mass(
    tzgm_kg: int, vehicle_type: VehicleType
) -> None:
    properties = profile(vehicle_profile=vehicle(tzgm_kg=tzgm_kg)).vehicle_properties
    assert properties is not None
    assert properties.type == (vehicle_type,)


def test_capacity_is_rounded_down_and_capped_at_the_api_limit() -> None:
    result = profile(gap(free_kg=1105, free_ldm=Decimal("4.25")))
    assert result.weight_range_t == TonRange(inclusive_maximum=Decimal("1.10"))
    assert result.length_range_m == MetreRange(inclusive_maximum=Decimal("4.25"))
    large = profile(gap(free_kg=150_000, free_ldm=Decimal("120.00")))
    assert large.weight_range_t == TonRange(inclusive_maximum=Decimal("99.99"))
    assert large.length_range_m == MetreRange(inclusive_maximum=Decimal("99.99"))


def test_radius_is_rounded_up_to_whole_kilometres() -> None:
    result = profile(radius=37.2)
    assert result.start_location.area.size_km == 38  # type: ignore[union-attr]
    assert result.destination_location.area.size_km == 38  # type: ignore[union-attr]


# --- dates within the horizon ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("earliest_start", "latest_end", "expected"),
    [
        (None, None, (date(2026, 12, 7), date(2026, 12, 14))),
        (datetime(2026, 12, 1, 8, 0, tzinfo=UTC), None, (date(2026, 12, 7), date(2026, 12, 14))),
        (datetime(2026, 12, 9, 8, 0, tzinfo=UTC), None, (date(2026, 12, 9), date(2026, 12, 14))),
        (
            datetime(2026, 12, 7, 14, 30, tzinfo=UTC),
            datetime(2026, 12, 9, 6, 0, tzinfo=UTC),
            (date(2026, 12, 7), date(2026, 12, 9)),
        ),
        (
            datetime(2026, 12, 7, 23, 30, tzinfo=UTC),  # already 08.12. in Berlin
            datetime(2026, 12, 20, 6, 0, tzinfo=UTC),
            (date(2026, 12, 8), date(2026, 12, 14)),
        ),
    ],
)
def test_loading_dates_are_the_gap_window_within_the_horizon(
    earliest_start: datetime | None, latest_end: datetime | None, expected: tuple[date, date]
) -> None:
    result = profile(gap(earliest_start=earliest_start, latest_end=latest_end))
    assert result.loading_date == DateInterval(start=expected[0], end=expected[1])


def test_today_is_the_local_day_in_berlin() -> None:
    late = datetime(2026, 12, 7, 23, 30, tzinfo=UTC)
    result = profile(gap(earliest_start=None), now=late, horizon=3)
    assert result.loading_date == DateInterval(start=date(2026, 12, 8), end=date(2026, 12, 11))
    assert result.inclusive_right_upper_bound_date_time == late


@pytest.mark.parametrize(
    "changes",
    [
        {"latest_end": datetime(2026, 12, 6, 6, 0, tzinfo=UTC)},  # gap already over
        {"earliest_start": datetime(2026, 12, 20, 8, 0, tzinfo=UTC)},  # beyond the horizon
    ],
)
def test_gaps_outside_the_horizon_are_not_searched(changes: dict[str, Any]) -> None:
    result = area_pair_profile(
        gap(**changes), vehicle(), area_radius_km=50, horizon_days=7, now=NOW
    )
    assert result is ProfileSkipReason.OUTSIDE_HORIZON


@pytest.mark.parametrize(
    "changes",
    [
        {"end_location": Location(country="NL", postal_code="7511 JN", city="Enschede")},
        {"start_location": Location(country="AT", postal_code="5020", city="Salzburg")},
    ],
)
def test_countries_outside_the_vehicle_list_are_not_searched(changes: dict[str, Any]) -> None:
    result = area_pair_profile(
        gap(**changes), vehicle(), area_radius_km=50, horizon_days=7, now=NOW
    )
    assert result is ProfileSkipReason.COUNTRY_NOT_ALLOWED
