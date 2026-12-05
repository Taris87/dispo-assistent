"""ORS client against recorded and synthetic answers, without network (ARCHITECTURE 18).

Recorded answers in `tests/fixtures/ors/` come from the manual run against the real ORS
(`ORS_RECORD=1`, see the scenario test); the synthetic ones here cover what a recording cannot
provoke on purpose (errors, limits, broken answers).
"""

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic import SecretStr

from dispo_assistent.core.config import Settings
from dispo_assistent.core.errors import InvalidResponse
from dispo_assistent.core.schemas import GeoPoint
from dispo_assistent.routing.factory import build_routing_provider, close_routing_provider
from dispo_assistent.routing.mock import NoRoutingProvider
from dispo_assistent.routing.ors import (
    DEFAULT_BASE_URL,
    ORS_PROVIDER,
    OrsProvider,
    error_code,
    parse_route,
    request_body,
    request_path,
)
from dispo_assistent.routing.protocols import RoutingProvider
from dispo_assistent.routing.schemas import (
    ProfileKind,
    Route,
    RouteLeg,
    RouteUnavailable,
    RoutingProfile,
    UnavailableReason,
)

KOELN = GeoPoint(longitude=6.9542, latitude=50.9381)
DORTMUND = GeoPoint(longitude=7.4653, latitude=51.5136)
HAMBURG = GeoPoint(longitude=9.9931, latitude=53.5503)
VAN = RoutingProfile(kind=ProfileKind.VAN)
TRUCK = RoutingProfile(kind=ProfileKind.TRUCK, weight_kg=7490)
KEY = SecretStr("test-ors-key")
RECORDINGS = Path(__file__).resolve().parents[1] / "fixtures" / "ors"


def answer(*segments: tuple[float, float], coordinates: list[list[float]] | None = None) -> Any:
    """An ORS GeoJSON directions answer with the given (distance, duration) segments."""
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {
                    "summary": {
                        "distance": sum(d for d, _ in segments),
                        "duration": sum(s for _, s in segments),
                    },
                    "segments": [{"distance": d, "duration": s} for d, s in segments],
                    "way_points": [0, 1],
                },
                "geometry": {
                    "type": "LineString",
                    "coordinates": coordinates
                    if coordinates is not None
                    else [[6.9542, 50.9381, 50.0], [9.9931, 53.5503, 10.0]],
                },
            }
        ],
    }


class Recorder:
    """Collects the requests and answers with the queued responses (or raises them)."""

    def __init__(self, *responses: httpx2.Response | Exception) -> None:
        self.responses = list(responses)
        self.requests: list[httpx2.Request] = []
        self.sleeps: list[float] = []

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)

    def provider(self) -> OrsProvider:
        client = httpx2.AsyncClient(
            base_url="https://ors.test", transport=httpx2.MockTransport(self.handler)
        )
        return OrsProvider(client=client, api_key=KEY, sleep=self.sleep)


def ok(*segments: tuple[float, float], **kwargs: Any) -> httpx2.Response:
    return httpx2.Response(200, json=answer(*segments, **kwargs))


def failed(status: int, error: object) -> httpx2.Response:
    return httpx2.Response(status, json={"error": error, "info": {"timestamp": 0}})


# --- request ---


async def test_a_van_routes_as_car_with_only_coordinates_and_the_key_in_the_header() -> None:
    recorder = Recorder(ok((420_000.4, 15_000.6)))
    provider = recorder.provider()
    assert isinstance(provider, RoutingProvider)
    route = await provider.route([KOELN, HAMBURG], VAN)
    (request,) = recorder.requests
    assert request.method == "POST"
    assert request.url.path == "/v2/directions/driving-car/geojson"
    assert request.headers["Authorization"] == "test-ors-key"
    assert json.loads(request.content) == {
        "coordinates": [[6.9542, 50.9381], [9.9931, 53.5503]],
        "instructions": False,
    }
    assert route == Route(
        provider=ORS_PROVIDER,
        distance_m=420_000,
        duration_s=15_001,
        legs=(RouteLeg(distance_m=420_000, duration_s=15_001),),
        line=(KOELN, HAMBURG),
    )
    await provider.aclose()


def test_a_truck_routes_as_hgv_with_its_weight_in_tonnes() -> None:
    assert request_path(TRUCK) == "/v2/directions/driving-hgv/geojson"
    assert request_body([KOELN, HAMBURG], TRUCK)["options"] == {
        "vehicle_type": "hgv",
        "profile_params": {"restrictions": {"weight": 7.49}},
    }
    assert request_body([KOELN, HAMBURG], RoutingProfile(kind=ProfileKind.TRUCK))["options"] == {
        "vehicle_type": "hgv"
    }


async def test_legs_follow_the_waypoints() -> None:
    """ORS returns segments only with instructions, so they are asked for beyond two points."""
    recorder = Recorder(ok((90_000, 3_600), (330_000, 11_000)))
    route = await recorder.provider().route([KOELN, DORTMUND, HAMBURG], VAN)
    assert isinstance(route, Route)
    assert [leg.distance_m for leg in route.legs] == [90_000, 330_000]
    assert route.distance_m == 420_000
    assert json.loads(recorder.requests[0].content)["instructions"] is True


def test_without_segments_two_waypoints_have_the_whole_route_as_their_leg() -> None:
    data = answer((424_824.8, 13_558.8))
    del data["features"][0]["properties"]["segments"]
    route = parse_route(data, waypoints=2)
    assert route.legs == (RouteLeg(distance_m=424_825, duration_s=13_559),)
    with pytest.raises(InvalidResponse, match="legs"):
        parse_route(data, waypoints=3)


# --- answers ---


def test_zero_values_left_out_by_ors_count_as_zero_and_a_point_becomes_a_line() -> None:
    data = answer((0, 0), coordinates=[[6.9542, 50.9381]])
    data["features"][0]["properties"] = {"segments": [{}], "summary": {}}
    route = parse_route(data, waypoints=2)
    assert route.distance_m == 0
    assert route.legs == (RouteLeg(distance_m=0, duration_s=0),)
    assert route.line == (KOELN, KOELN)


@pytest.mark.parametrize(
    "breakage",
    [
        lambda data: data.pop("features"),
        lambda data: data["features"][0].pop("properties"),
        lambda data: data["features"][0]["properties"].update(segments={}),
        lambda data: data["features"][0]["properties"]["segments"].append({}),
        lambda data: data["features"][0]["geometry"].update(coordinates=[]),
        lambda data: data["features"][0]["geometry"].update(coordinates=[["x", 1]]),
        lambda data: data["features"][0]["geometry"].update(coordinates=[[1]]),
        lambda data: data["features"][0]["properties"]["summary"].update(distance=-1),
        lambda data: data["features"][0]["properties"]["summary"].update(distance="12"),
        lambda data: data["features"][0]["properties"]["summary"].update(duration=True),
        lambda data: data["features"][0]["properties"].update(segments=[None]),
    ],
)
async def test_an_unreadable_answer_is_a_provider_error(breakage: Callable[[Any], Any]) -> None:
    data = answer((420_000, 15_000))
    breakage(data)
    recorder = Recorder(httpx2.Response(200, json=data))
    result = await recorder.provider().route([KOELN, HAMBURG], VAN)
    assert result == RouteUnavailable(provider="ors", reason=UnavailableReason.PROVIDER_ERROR)


async def test_an_answer_that_is_not_json_is_a_provider_error() -> None:
    recorder = Recorder(httpx2.Response(200, content=b"<html>"))
    result = await recorder.provider().route([KOELN, HAMBURG], VAN)
    assert isinstance(result, RouteUnavailable)
    assert result.reason is UnavailableReason.PROVIDER_ERROR


# --- errors ---


@pytest.mark.parametrize("code", [2004, 2009, 2010, 2017])
async def test_ors_saying_no_route_is_no_route(code: int) -> None:
    recorder = Recorder(failed(404, {"code": code, "message": "no route"}))
    result = await recorder.provider().route([KOELN, HAMBURG], VAN)
    assert result == RouteUnavailable(provider="ors", reason=UnavailableReason.NO_ROUTE)
    assert len(recorder.requests) == 1


@pytest.mark.parametrize(
    "response",
    [
        failed(429, "Rate Limit Exceeded"),
        failed(403, "Access to this API has been disallowed"),
        failed(401, {"message": "unauthorized"}),
        failed(400, {"code": 2003, "message": "invalid value"}),
        httpx2.Response(404, content=b"not json"),
    ],
)
async def test_client_errors_and_call_limits_are_not_retried(response: httpx2.Response) -> None:
    recorder = Recorder(response)
    result = await recorder.provider().route([KOELN, HAMBURG], VAN)
    assert result == RouteUnavailable(provider="ors", reason=UnavailableReason.PROVIDER_ERROR)
    assert len(recorder.requests) == 1
    assert recorder.sleeps == []


async def test_server_errors_are_retried_with_backoff() -> None:
    recorder = Recorder(
        failed(503, "maintenance"), failed(500, {"code": 2099}), ok((420_000, 15_000))
    )
    result = await recorder.provider().route([KOELN, HAMBURG], VAN)
    assert isinstance(result, Route)
    assert recorder.sleeps == [0.5, 1.0]


async def test_an_unreachable_provider_is_a_provider_error_after_the_retries() -> None:
    request = httpx2.Request("POST", "https://ors.test")
    recorder = Recorder(
        httpx2.ConnectError("refused", request=request),
        httpx2.ReadTimeout("slow", request=request),
        httpx2.ConnectError("refused", request=request),
    )
    result = await recorder.provider().route([KOELN, HAMBURG], VAN)
    assert result == RouteUnavailable(provider="ors", reason=UnavailableReason.PROVIDER_ERROR)
    assert len(recorder.requests) == 3
    assert recorder.sleeps == [0.5, 1.0]


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"error": {"code": 2010}}, 2010),
        ({"error": {"code": True}}, None),
        ({"error": {"code": "2010"}}, None),
        ({"error": "Rate Limit Exceeded"}, None),
        ([1, 2], None),
    ],
)
def test_error_codes(body: object, expected: int | None) -> None:
    assert error_code(httpx2.Response(404, json=body)) == expected


async def test_a_route_needs_two_waypoints() -> None:
    with pytest.raises(ValueError, match="two waypoints"):
        await Recorder().provider().route([KOELN], VAN)


# --- configuration ---


async def test_the_factory_builds_ors_from_the_key_and_closes_it(
    settings_factory: Callable[..., Settings],
) -> None:
    provider = build_routing_provider(
        settings_factory(ors_api_key="test-ors-key", ors_base_url="https://ors.example.test/")
    )
    assert isinstance(provider, OrsProvider)
    assert provider.name == "ors"
    await close_routing_provider(provider)
    await close_routing_provider(NoRoutingProvider())


def test_the_base_url_must_use_https(settings_factory: Callable[..., Settings]) -> None:
    assert settings_factory().ors_base_url == DEFAULT_BASE_URL
    assert DEFAULT_BASE_URL == "https://api.heigit.org/openrouteservice"
    assert settings_factory(ors_base_url="https://ors.test/").ors_base_url == "https://ors.test"
    with pytest.raises(ValueError, match="https"):
        settings_factory(ors_base_url="http://ors.test")


# --- recorded answers ---


async def test_every_recorded_answer_is_read(ors_transport: httpx2.AsyncBaseTransport) -> None:
    """Replays each recording of the manual run through the client (no network in CI)."""
    if os.environ.get("ORS_RECORD") == "1":
        pytest.skip("recording run: the scenario test records, this test replays")
    recordings = sorted(RECORDINGS.glob("*.json"))
    assert recordings, "no recorded ORS answers in tests/fixtures/ors"
    client = httpx2.AsyncClient(base_url=DEFAULT_BASE_URL, transport=ors_transport)
    provider = OrsProvider(client=client, api_key=KEY)
    for path in recordings:
        recorded = json.loads(path.read_text(encoding="utf-8"))
        body = recorded["request"]["body"]
        assert set(body) <= {"coordinates", "instructions", "options"}, path.name
        waypoints = [GeoPoint(longitude=x, latitude=y) for x, y in body["coordinates"]]
        profile = VAN
        if "options" in body:
            weight_t = (
                body["options"].get("profile_params", {}).get("restrictions", {}).get("weight")
            )
            weight_kg = round(weight_t * 1000) if weight_t is not None else None
            profile = RoutingProfile(kind=ProfileKind.TRUCK, weight_kg=weight_kg)
        result = await provider.route(waypoints, profile)
        if recorded["status"] == 200:
            assert isinstance(result, Route), path.name
            assert len(result.legs) == len(waypoints) - 1
            assert result.distance_m > 0
        else:
            assert isinstance(result, RouteUnavailable), path.name
    await provider.aclose()
