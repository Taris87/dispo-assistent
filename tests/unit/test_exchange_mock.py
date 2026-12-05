"""MockFreightSearch and its fixtures: structure, filters, paging, date shift, lookup."""

import json
import re
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from dispo_assistent.core.clock import FixedClock
from dispo_assistent.core.config import Settings
from dispo_assistent.core.errors import InvalidResponse, NotConfiguredError
from dispo_assistent.exchange.factory import build_freight_search
from dispo_assistent.exchange.mock import (
    FIXTURE_REFERENCE_DATE,
    MOCK_DEEP_LINK_HOST,
    MockFreightSearch,
    load_fixture_offers,
    shift_days_for,
    shift_offer_dates,
)
from dispo_assistent.exchange.schemas import (
    ACCEPTED_CURRENCIES,
    DateInterval,
    FreightOfferSearch,
    LoadingType,
    SortingStep,
    VehicleBody,
    VehicleEquipment,
    VehicleType,
)

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "fixtures" / "exchange" / "freight-offers"
README = ROOT / "fixtures" / "exchange" / "README.md"
D0 = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
ALL_IDS = [f"MOCK-{n:04d}" for n in range(1, 15)]

Profile = Callable[..., FreightOfferSearch]


def offer_json(public_id: str, **fields: Any) -> dict[str, Any]:
    return {"id": public_id, **fields}


def write_offers(directory: Path, offers: list[dict[str, Any]]) -> Path:
    for offer in offers:
        (directory / f"{offer['id']}.json").write_text(json.dumps(offer), encoding="utf-8")
    return directory


def loading(day: str) -> dict[str, Any]:
    return {
        "loadingPlaces": [
            {"loadingType": "LOADING", "earliestLoadingDate": day, "latestLoadingDate": day},
            {"loadingType": "UNLOADING", "earliestLoadingDate": day, "latestLoadingDate": day},
        ]
    }


# --- fixture files -------------------------------------------------------------------------


def test_fixture_reference_day_is_a_monday() -> None:
    assert FIXTURE_REFERENCE_DATE.isoweekday() == 1


def test_every_fixture_file_is_named_after_its_mock_id() -> None:
    files = sorted(FIXTURES.glob("*.json"))
    ids = [json.loads(path.read_text(encoding="utf-8"))["id"] for path in files]
    assert ids == ALL_IDS
    for path, public_id in zip(files, ids, strict=True):
        assert path.name.startswith(f"{public_id}_")


@pytest.mark.parametrize("offer", load_fixture_offers(FIXTURES), ids=lambda offer: offer["id"])
def test_fixture_follows_the_published_freight_offer_structure(offer: dict[str, Any]) -> None:
    assert "contactPerson" not in offer  # the search never returns a contact person
    assert offer["deeplink"] == f"https://{MOCK_DEEP_LINK_HOST}/freight/{offer['id']}"
    assert isinstance(offer["trackable"], bool)
    assert isinstance(offer["acceptQuotes"], bool)
    assert 3 <= len(offer["freightDescription"]) <= 50
    assert offer["freightDescription"].startswith("TEST")
    assert set(offer["customer"]) == {"id", "name", "taxId"}
    assert offer["customer"]["name"].startswith("TEST-")
    properties = offer["vehicleProperties"]
    assert properties["body"]
    assert properties["type"]
    for value in properties["body"]:
        VehicleBody(value)  # raises for values the documentation does not list
    for value in properties["type"]:
        VehicleType(value)
    for value in properties.get("equipment", []):
        VehicleEquipment(value)
    places = offer["loadingPlaces"]
    assert 2 <= len(places) <= 10
    assert places[0]["loadingType"] == LoadingType.LOADING
    assert places[-1]["loadingType"] == LoadingType.UNLOADING
    for place in places:
        address = place["address"]
        assert address["objectType"] == "address"
        assert address["country"] == "DE"
        assert re.fullmatch(r"\d{5}", address["postalCode"])
        assert re.fullmatch(r"\d{2}:\d{2}", place["startTime"])
        assert re.fullmatch(r"\d{2}:\d{2}", place["endTime"])
    if "price" in offer:
        assert offer["price"]["currency"] in ACCEPTED_CURRENCIES


def test_readme_documents_every_fixture() -> None:
    text = README.read_text(encoding="utf-8")
    for public_id in ALL_IDS:
        assert public_id in text


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("{not json", "not valid JSON"),
        ('["MOCK-0001"]', "JSON object"),
        ('{"weight_t": 1}', "MOCK-"),
        ('{"id": "OFFER-1"}', "MOCK-"),
    ],
)
def test_unusable_fixture_files_are_refused(tmp_path: Path, content: str, message: str) -> None:
    (tmp_path / "bad.json").write_text(content, encoding="utf-8")
    with pytest.raises(InvalidResponse, match=message):
        load_fixture_offers(tmp_path)


def test_duplicate_fixture_ids_are_refused(tmp_path: Path) -> None:
    write_offers(tmp_path, [offer_json("MOCK-1")])
    (tmp_path / "copy.json").write_text(json.dumps(offer_json("MOCK-1")), encoding="utf-8")
    with pytest.raises(InvalidResponse, match="duplicate"):
        load_fixture_offers(tmp_path)


# --- search -------------------------------------------------------------------------------


async def test_search_in_the_reference_week_returns_every_scenario(
    freight_profile: Profile,
) -> None:
    mock = MockFreightSearch(FixedClock(D0), FIXTURES)
    page = await mock.find_offers(freight_profile(), page=0)
    ids = [offer.public_id for offer in page.offers]
    assert sorted(ids) == ALL_IDS
    assert ids[0] == "MOCK-0009"  # default order: loading date ascending, the expired one first
    assert not page.has_more
    assert all(offer.fetched_at == D0 for offer in page.offers)
    assert mock.provider == "mock"
    assert mock.deep_link_hosts == frozenset({MOCK_DEEP_LINK_HOST})


async def test_search_keeps_only_offers_loading_within_the_interval(
    freight_profile: Profile,
) -> None:
    mock = MockFreightSearch(FixedClock(D0), FIXTURES)
    monday = DateInterval(start=date(2026, 12, 7), end=date(2026, 12, 7))
    page = await mock.find_offers(freight_profile(loading_date=monday), page=0)
    assert [offer.public_id for offer in page.offers] == ["MOCK-0009"]


async def test_offers_with_unknown_loading_dates_are_not_filtered_out(
    tmp_path: Path, freight_profile: Profile
) -> None:
    write_offers(
        tmp_path,
        [
            offer_json("MOCK-1", **loading("2026-12-20")),
            offer_json("MOCK-2", **loading("später")),
            offer_json("MOCK-3", loadingPlaces="kaputt"),
        ],
    )
    page = await MockFreightSearch(FixedClock(D0), tmp_path).find_offers(freight_profile(), page=0)
    assert [offer.public_id for offer in page.offers] == ["MOCK-2", "MOCK-3"]


async def test_search_respects_the_bounds_on_the_creation_time(freight_profile: Profile) -> None:
    mock = MockFreightSearch(FixedClock(D0), FIXTURES)
    early = freight_profile(
        inclusive_right_upper_bound_date_time=datetime(2026, 12, 6, 0, 0, tzinfo=UTC)
    )
    assert [o.public_id for o in (await mock.find_offers(early, page=0)).offers] == ["MOCK-0009"]

    later = freight_profile(
        exclusive_left_lower_bound_date_time=datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
    )
    ids = [offer.public_id for offer in (await mock.find_offers(later, page=0)).offers]
    assert "MOCK-0009" not in ids
    assert len(ids) == len(ALL_IDS) - 1


async def test_search_sorts_by_the_requested_steps(freight_profile: Profile) -> None:
    mock = MockFreightSearch(FixedClock(D0), FIXTURES)
    newest_first = freight_profile(
        sortings=(SortingStep(field="creationDateTime", ascending=False),)
    )
    ids = [offer.public_id for offer in (await mock.find_offers(newest_first, page=0)).offers]
    assert ids[-1] == "MOCK-0009"
    assert ids[:-1] == sorted(ids[:-1])  # equal creation times keep the id order


async def test_offers_without_a_sort_value_come_last_in_both_directions(
    tmp_path: Path, freight_profile: Profile
) -> None:
    write_offers(
        tmp_path,
        [
            offer_json("MOCK-1", creationDateTime="2026-12-06T10:00:00Z"),
            offer_json("MOCK-2"),
            offer_json("MOCK-3", creationDateTime="2026-12-06T12:00:00Z"),
        ],
    )
    mock = MockFreightSearch(FixedClock(D0), tmp_path)
    for ascending, expected in ((True, ["MOCK-1", "MOCK-3"]), (False, ["MOCK-3", "MOCK-1"])):
        profile = freight_profile(
            sortings=(SortingStep(field="creationDateTime", ascending=ascending),)
        )
        ids = [offer.public_id for offer in (await mock.find_offers(profile, page=0)).offers]
        assert ids == [*expected, "MOCK-2"]


async def test_search_pages_hold_at_most_30_offers(
    tmp_path: Path, freight_profile: Profile
) -> None:
    write_offers(
        tmp_path, [offer_json(f"MOCK-{n:03d}", **loading("2026-12-08")) for n in range(65)]
    )
    mock = MockFreightSearch(FixedClock(D0), tmp_path)
    pages = [await mock.find_offers(freight_profile(), page=n) for n in range(4)]
    assert [len(page.offers) for page in pages] == [30, 30, 5, 0]
    assert [page.has_more for page in pages] == [True, True, False, False]
    ids = [offer.public_id for page in pages for offer in page.offers]
    assert len(ids) == len(set(ids)) == 65
    assert [request["firstResult"] for request in mock.sent_requests] == [0, 30, 60, 90]
    assert {request["maxResults"] for request in mock.sent_requests} == {30}


async def test_negative_pages_are_refused(freight_profile: Profile) -> None:
    with pytest.raises(ValueError, match="page"):
        await MockFreightSearch(FixedClock(D0), FIXTURES).find_offers(freight_profile(), page=-1)


# --- lookup and date shift ----------------------------------------------------------------


async def test_lookup_returns_a_copy_of_the_offer_or_none() -> None:
    mock = MockFreightSearch(FixedClock(D0), FIXTURES)
    raw = await mock.lookup_offer("MOCK-0002")
    assert raw is not None
    assert raw.public_id == "MOCK-0002"
    assert raw.fetched_at == D0
    raw.payload["weight_t"] = 99
    again = await mock.lookup_offer("MOCK-0002")
    assert again is not None
    assert again.payload["weight_t"] == 0.6
    assert await mock.lookup_offer("MOCK-9999") is None


def test_shift_days_maps_the_reference_day_to_today() -> None:
    assert shift_days_for(FIXTURE_REFERENCE_DATE) == 0
    assert shift_days_for(date(2026, 12, 10)) == 3
    assert shift_days_for(date(2026, 12, 1)) == -6


def test_shift_moves_loading_dates_and_creation_time_only() -> None:
    offer = offer_json(
        "MOCK-1",
        creationDateTime="2026-12-06T23:30:00Z",
        loadingPlaces=[
            {"earliestLoadingDate": "2026-12-07", "latestLoadingDate": "2026-12-08"},
            {"earliestLoadingDate": "morgen", "startTime": "08:00"},
            "kein Ort",
        ],
    )
    shifted = shift_offer_dates(offer, 7)
    assert shifted["creationDateTime"] == "2026-12-13T23:30:00Z"
    assert shifted["loadingPlaces"][0] == {
        "earliestLoadingDate": "2026-12-14",
        "latestLoadingDate": "2026-12-15",
    }
    assert shifted["loadingPlaces"][1] == {"earliestLoadingDate": "morgen", "startTime": "08:00"}
    assert offer["creationDateTime"] == "2026-12-06T23:30:00Z"  # the input stays untouched
    assert shift_offer_dates(offer, 0) == offer


def test_shift_leaves_unparseable_or_naive_creation_times() -> None:
    for value in ("gestern", "2026-12-06T10:00:00", 17):
        assert (
            shift_offer_dates(offer_json("MOCK-1", creationDateTime=value), 3)["creationDateTime"]
            == value
        )


async def test_factory_builds_the_mock_shifted_to_today(
    settings_factory: Callable[..., Settings], freight_profile: Profile
) -> None:
    today = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
    search = build_freight_search(settings_factory(exchange_provider="mock"), FixedClock(today))
    assert isinstance(search, MockFreightSearch)
    raw = await search.lookup_offer("MOCK-0001")
    assert raw is not None
    assert raw.payload["loadingPlaces"][0]["earliestLoadingDate"] == "2026-12-11"


def test_factory_refuses_the_official_client_before_stage_4(
    settings_factory: Callable[..., Settings],
) -> None:
    with pytest.raises(NotConfiguredError, match="approval"):
        build_freight_search(settings_factory(exchange_provider="official"), FixedClock(D0))


async def test_search_without_a_loading_date_returns_everything(freight_profile: Profile) -> None:
    mock = MockFreightSearch(FixedClock(D0), FIXTURES)
    page = await mock.find_offers(freight_profile(loading_date=None), page=0)
    assert sorted(offer.public_id for offer in page.offers) == ALL_IDS
