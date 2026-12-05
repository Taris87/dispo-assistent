"""Rule matrix for the check stages of ARCHITECTURE 8 (WP 1.6, "Fertig wenn").

Every rule has a case where it is met, one where it is violated and one where a value is
unknown. Times are UTC; D0 is Monday 07.12.2026, the reference day of the fixtures.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from dispo_assistent.core.schemas import GeoPoint, Location
from dispo_assistent.exchange.schemas import Provider
from dispo_assistent.matching.evaluate import ENGINE_VERSION, assess, conclude
from dispo_assistent.matching.reasons import CheckStage, ReasonCode
from dispo_assistent.matching.rules import weight_light
from dispo_assistent.matching.schemas import (
    Assessment,
    CandidateOutcome,
    CorridorPosition,
    Evaluation,
    OfferForMatching,
    RouteRequest,
    RuleSettings,
    WeightLight,
)
from dispo_assistent.offers.schemas import DataQualityFlag, NormalizedOffer
from dispo_assistent.routing.schemas import (
    Route,
    RouteLeg,
    RouteResult,
    RouteUnavailable,
    UnavailableReason,
)
from dispo_assistent.tours.schemas import GapPlan, GapStatus, GapType
from dispo_assistent.vehicles.schemas import BodyType, Equipment, VehicleProfile

C = ReasonCode
NOW = datetime(2026, 12, 7, 5, 0, tzinfo=UTC)  # D0 06:00 Berlin
D1 = datetime(2026, 12, 8, tzinfo=UTC)
KOELN = GeoPoint(longitude=6.9542, latitude=50.9381)
HAMBURG = GeoPoint(longitude=9.9931, latitude=53.5503)
DORTMUND = GeoPoint(longitude=7.4653, latitude=51.5136)
BREMEN = GeoPoint(longitude=8.8072, latitude=53.0758)
HASH = "0" * 64

RULES = RuleSettings(
    corridor_max_distance_km=30,
    detour_max_km=100,
    detour_max_percent=25,
    pickup_buffer=timedelta(minutes=60),
    delivery_buffer=timedelta(minutes=60),
    exclude_dangerous_goods=True,
    height_check_cm=200,
    workday=timedelta(hours=8),
    min_remaining=timedelta(hours=4),
)
INSIDE = CorridorPosition(
    pickup_distance_m=5_000, delivery_distance_m=8_000, pickup_fraction=0.2, delivery_fraction=0.7
)


def location(postal_code: str, city: str, country: str = "DE") -> Location:
    return Location(country=country, postal_code=postal_code, city=city)


def offer(**changes: Any) -> NormalizedOffer:
    """A complete offer Dortmund -> Bremen on D1 (MOCK-0001 in fixed units)."""
    values: dict[str, Any] = {
        "source": Provider.MOCK,
        "public_id": "MOCK-0001",
        "public_id_hash": HASH,
        "deep_link": None,
        "content_hash": HASH,
        "pickup_location": location("44135", "Dortmund"),
        "delivery_location": location("28195", "Bremen"),
        "pickup_window_start": D1 + timedelta(hours=5),  # 06:00 Berlin
        "pickup_window_end": D1 + timedelta(hours=17),  # 18:00 Berlin
        "delivery_window_start": D1 + timedelta(hours=7),
        "delivery_window_end": D1 + timedelta(hours=19),
        "weight_kg": 800,
        "loading_meters": Decimal("3.20"),
        "required_body_types": ("BOX", "CURTAIN"),
        "required_equipment": (),
        "dangerous_goods": None,
        "price_amount": Decimal("380.00"),
        "price_currency": "EUR",
        "free_text": "TEST",
        "data_quality": (DataQualityFlag.COMPLETE,),
        "unparseable_fields": (),
        "fetched_at": NOW,
        "retention_until": D1 + timedelta(days=1),
        "normalizer_version": "exchange-v3/1",
    }
    values.update(changes)
    return NormalizedOffer(**values)


def item(
    *, pickup: GeoPoint | None = DORTMUND, delivery: GeoPoint | None = BREMEN, **changes: Any
) -> OfferForMatching:
    return OfferForMatching(
        offer_id=uuid.UUID(int=1),
        offer=offer(**changes),
        pickup_point=pickup,
        delivery_point=delivery,
    )


def gap(**changes: Any) -> GapPlan:
    """RUECKFAHRT Köln -> Hamburg from D0 15:30 Berlin, home without deadline, full capacity."""
    values: dict[str, Any] = {
        "id": uuid.UUID(int=2),
        "tour_id": uuid.UUID(int=3),
        "vehicle_id": uuid.UUID(int=4),
        "gap_type": GapType.RUECKFAHRT,
        "status": GapStatus.OFFEN,
        "start_location": location("50667", "Köln"),
        "end_location": location("20095", "Hamburg"),
        "start_point": KOELN,
        "end_point": HAMBURG,
        "earliest_start": NOW + timedelta(hours=9, minutes=30),
        "latest_end": None,
        "free_kg": 1100,
        "free_ldm": Decimal("4.20"),
    }
    values.update(changes)
    return GapPlan(**values)


def vehicle(**changes: Any) -> VehicleProfile:
    """Like TEST-01: box van, 3.5 t, tail lift yes, ADR no."""
    values: dict[str, Any] = {
        "id": uuid.UUID(int=4),
        "plate": "XX-TS 001",
        "body_type": BodyType.BOX,
        "tzgm_kg": 3500,
        "payload_kg": 1100,
        "loading_meters": Decimal("4.20"),
        "cargo_length_cm": 420,
        "cargo_width_cm": 210,
        "cargo_height_cm": 220,
        "equipment": (Equipment.TAIL_LIFT, Equipment.STRAPS),
        "has_tail_lift": True,
        "has_loading_crane": False,
        "adr_equipped": False,
        "countries": ("DE",),
        "home_location": location("20095", "Hamburg"),
        "home_point": HAMBURG,
    }
    values.update(changes)
    return VehicleProfile(**values)


def run_assess(
    candidate: OfferForMatching | None = None,
    *,
    position: CorridorPosition | None = INSIDE,
    rules: RuleSettings = RULES,
    **context: Any,
) -> Assessment:
    return assess(
        candidate if candidate is not None else item(),
        gap=context.get("the_gap", gap()),
        vehicle=context.get("the_vehicle", vehicle()),
        rules=rules,
        position=position,
        now=context.get("now", NOW),
    )


def codes(result: Assessment | Evaluation) -> set[ReasonCode]:
    return {found.code for found in result.reasons}


# --- stage 1: completeness ------------------------------------------------------------------


def test_a_complete_offer_has_no_findings_and_goes_to_routing() -> None:
    result = run_assess()
    assert result.reasons == ()
    assert result.discarded_at is None
    assert result.route_request == RouteRequest(
        base=(KOELN, HAMBURG), via=(KOELN, DORTMUND, BREMEN, HAMBURG)
    )


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"weight_kg": None}, C.DATA_MISSING_WEIGHT),
        ({"loading_meters": None}, C.DATA_MISSING_LOADING_METERS),
        ({"price_amount": None, "price_currency": None}, C.DATA_MISSING_PRICE),
        ({"price_currency": None}, C.DATA_MISSING_PRICE),
        ({"pickup_window_start": None, "pickup_window_end": None}, C.DATA_MISSING_DATES),
        ({"delivery_window_start": None, "delivery_window_end": None}, C.DATA_MISSING_DATES),
        ({"delivery_location": None}, C.DATA_MISSING_LOCATION),
        ({"data_quality": (DataQualityFlag.CONTRADICTORY,)}, C.DATA_CONTRADICTORY),
        (
            {"required_body_types": (), "unparseable_fields": ("vehicleProperties",)},
            C.DATA_MISSING_EQUIPMENT_INFO,
        ),
        (
            {"required_body_types": (), "unparseable_fields": ("vehicleProperties.body",)},
            C.DATA_MISSING_EQUIPMENT_INFO,
        ),
    ],
)
def test_missing_offer_data_is_a_review_case(changes: dict[str, Any], expected: ReasonCode) -> None:
    result = run_assess(item(**changes))
    assert expected in codes(result)
    assert result.discarded_at is None


def test_an_undocumented_body_value_alone_is_not_missing_information() -> None:
    result = run_assess(
        item(required_body_types=("BOX", "OTHER"), unparseable_fields=("vehicleProperties.body",))
    )
    assert C.DATA_MISSING_EQUIPMENT_INFO not in codes(result)


def test_an_unknown_point_is_a_review_case_without_corridor_or_routing() -> None:
    result = run_assess(item(pickup=None), position=None)
    assert codes(result) == {C.DATA_MISSING_LOCATION, C.ROUTE_UNAVAILABLE}
    assert result.route_request is None
    assert result.corridor_distance_m is None


# --- stage 2: corridor ----------------------------------------------------------------------


def test_inside_the_corridor_the_largest_distance_is_kept() -> None:
    assert run_assess().corridor_distance_m == 8_000


@pytest.mark.parametrize(
    "position",
    [
        INSIDE.model_copy(update={"pickup_distance_m": 30_001}),
        INSIDE.model_copy(update={"delivery_distance_m": 45_000}),
    ],
)
def test_too_far_from_the_gap_line_is_discarded(position: CorridorPosition) -> None:
    result = run_assess(position=position)
    assert codes(result) == {C.CORRIDOR_DISTANCE_EXCEEDED}
    assert result.discarded_at is CheckStage.CORRIDOR
    assert result.route_request is None


def test_exactly_at_the_corridor_limit_is_inside() -> None:
    result = run_assess(position=INSIDE.model_copy(update={"pickup_distance_m": 30_000}))
    assert result.reasons == ()


@pytest.mark.parametrize("delivery_fraction", [0.1, 0.2])
def test_unloading_not_behind_loading_is_the_wrong_direction(delivery_fraction: float) -> None:
    result = run_assess(position=INSIDE.model_copy(update={"delivery_fraction": delivery_fraction}))
    assert codes(result) == {C.CORRIDOR_WRONG_DIRECTION}
    assert result.discarded_at is CheckStage.CORRIDOR


def test_a_corridor_exclusion_skips_the_hard_rules() -> None:
    result = run_assess(
        item(weight_kg=5000, price_amount=None, price_currency=None),
        position=INSIDE.model_copy(update={"delivery_distance_m": 90_000}),
    )
    assert codes(result) == {C.DATA_MISSING_PRICE, C.CORRIDOR_DISTANCE_EXCEEDED}


# --- stage 3: hard rules without routing ------------------------------------------------------


def stage3(candidate: OfferForMatching | None = None, **context: Any) -> set[ReasonCode]:
    return codes(run_assess(candidate, **context))


@pytest.mark.parametrize(
    ("offer_changes", "gap_changes", "expected"),
    [
        ({"weight_kg": 1100}, {}, set()),
        ({"weight_kg": 1101}, {}, {C.VEH_PAYLOAD_EXCEEDED}),
        ({}, {"free_kg": None}, {C.DATA_MISSING_VEHICLE_PAYLOAD}),
        ({"weight_kg": None}, {"free_kg": None}, {C.DATA_MISSING_WEIGHT}),
        ({"loading_meters": Decimal("4.20")}, {}, set()),
        ({"loading_meters": Decimal("4.21")}, {}, {C.VEH_LOADING_METERS_EXCEEDED}),
        ({}, {"free_ldm": None}, {C.DATA_MISSING_VEHICLE_DIMENSIONS}),
        ({"loading_meters": None}, {"free_ldm": None}, {C.DATA_MISSING_LOADING_METERS}),
    ],
)
def test_capacity_of_the_gap(
    offer_changes: dict[str, Any], gap_changes: dict[str, Any], expected: set[ReasonCode]
) -> None:
    assert stage3(item(**offer_changes), the_gap=gap(**gap_changes)) == expected


@pytest.mark.parametrize(
    ("field", "vehicle_field", "too_big", "code"),
    [
        ("length_cm", "cargo_length_cm", 421, C.VEH_LENGTH_EXCEEDED),
        ("width_cm", "cargo_width_cm", 211, C.VEH_WIDTH_EXCEEDED),
        ("height_cm", "cargo_height_cm", 221, C.VEH_HEIGHT_EXCEEDED),
    ],
)
def test_dimensions(field: str, vehicle_field: str, too_big: int, code: ReasonCode) -> None:
    fits: dict[str, Any] = {field: 150}
    assert stage3(item(**fits)) == set()
    too_large: dict[str, Any] = {field: too_big}
    assert stage3(item(**too_large)) == {code}
    assert stage3(item(**fits), the_vehicle=vehicle(**{vehicle_field: None})) == {
        C.DATA_MISSING_VEHICLE_DIMENSIONS
    }
    # The API does not deliver dimensions (I24): unknown on the offer side is no finding.
    assert stage3(item(**{field: None}), the_vehicle=vehicle(**{vehicle_field: None})) == set()


def test_height_in_the_check_range_is_a_review_case() -> None:
    assert stage3(item(height_cm=199)) == set()
    assert stage3(item(height_cm=200)) == {C.HEIGHT_REQUIRES_CHECK}
    assert stage3(item(height_cm=221)) == {C.VEH_HEIGHT_EXCEEDED}
    unknown_vehicle = vehicle(cargo_height_cm=None)
    assert stage3(item(height_cm=210), the_vehicle=unknown_vehicle) == {
        C.DATA_MISSING_VEHICLE_DIMENSIONS,
        C.HEIGHT_REQUIRES_CHECK,
    }


@pytest.mark.parametrize(
    ("required", "body", "expected"),
    [
        ((), BodyType.BOX, set()),
        ((), None, set()),
        (("BOX", "CURTAIN"), BodyType.CURTAIN, set()),
        (("OTHER",), BodyType.BOX, {C.VEH_BODY_TYPE_MISMATCH}),
        (("BOX",), None, {C.DATA_MISSING_VEHICLE_EQUIPMENT}),
        (("OTHER",), BodyType.OTHER, {C.REQUIREMENT_UNCLEAR}),
        (("BOX", "OTHER"), BodyType.OTHER, {C.REQUIREMENT_UNCLEAR}),
    ],
)
def test_body_type(required: tuple[str, ...], body: BodyType | None, expected: set[C]) -> None:
    assert (
        stage3(item(required_body_types=required), the_vehicle=vehicle(body_type=body)) == expected
    )


@pytest.mark.parametrize(
    ("required", "vehicle_changes", "expected"),
    [
        (("TAIL_LIFT",), {}, set()),
        (("TAIL_LIFT",), {"has_tail_lift": False}, {C.VEH_EQUIPMENT_MISSING}),
        (
            ("TAIL_LIFT",),
            {"has_tail_lift": None, "equipment": ()},
            {C.DATA_MISSING_VEHICLE_EQUIPMENT},
        ),
        (("TAIL_LIFT",), {"has_tail_lift": None}, set()),  # listed in `equipment`
        (("TAIL_LIFT",), {"has_tail_lift": False}, {C.VEH_EQUIPMENT_MISSING}),  # column wins
        (("LOADING_CRANE",), {}, {C.VEH_EQUIPMENT_MISSING}),
        (("LOADING_CRANE",), {"has_loading_crane": True}, set()),
        (("STRAPS",), {}, set()),
        (("RAMP",), {}, {C.DATA_MISSING_VEHICLE_EQUIPMENT}),  # not listed: unknown, not false
        (("SECOND_DRIVER",), {}, {C.DATA_MISSING_VEHICLE_EQUIPMENT}),  # outside our catalogue
        (
            ("LOADING_CRANE", "RAMP"),
            {},
            {C.VEH_EQUIPMENT_MISSING, C.DATA_MISSING_VEHICLE_EQUIPMENT},
        ),
    ],
)
def test_equipment(
    required: tuple[str, ...], vehicle_changes: dict[str, Any], expected: set[ReasonCode]
) -> None:
    assert (
        stage3(item(required_equipment=required), the_vehicle=vehicle(**vehicle_changes))
        == expected
    )


def test_equipment_findings_name_every_item_once() -> None:
    result = run_assess(item(required_equipment=("RAMP", "SECOND_DRIVER")))
    (found,) = result.reasons
    assert found.values == {"equipment": ["RAMP", "SECOND_DRIVER"]}


def test_an_unreadable_equipment_requirement_is_unclear() -> None:
    changes: dict[str, Any] = {"unparseable_fields": ("vehicleProperties.equipment",)}
    assert stage3(item(**changes)) == {C.REQUIREMENT_UNCLEAR}


@pytest.mark.parametrize(
    ("dangerous", "exclude", "expected"),
    [
        (True, True, {C.OFFER_EXCLUDED_BY_RULE}),
        (True, False, set()),
        (False, True, set()),
        (None, True, set()),  # decided 01.12.2026: unknown is no review case (I25)
    ],
)
def test_dangerous_goods(dangerous: bool | None, exclude: bool, expected: set[ReasonCode]) -> None:
    rules = RULES.model_copy(update={"exclude_dangerous_goods": exclude})
    assert stage3(item(dangerous_goods=dangerous), rules=rules) == expected


@pytest.mark.parametrize(
    ("pickup", "delivery", "expected"),
    [
        (location("44135", "Dortmund"), location("28195", "Bremen"), set()),
        (location("1010", "Wien", "AT"), location("28195", "Bremen"), {C.VEH_COUNTRY_NOT_ALLOWED}),
        (
            location("44135", "Dortmund"),
            location("7511", "Enschede", "NL"),
            {C.VEH_COUNTRY_NOT_ALLOWED},
        ),
    ],
)
def test_countries(pickup: Location, delivery: Location, expected: set[ReasonCode]) -> None:
    assert stage3(item(pickup_location=pickup, delivery_location=delivery)) == expected


def test_country_findings_name_the_countries() -> None:
    result = run_assess(
        item(
            pickup_location=location("1010", "Wien", "AT"),
            delivery_location=location("7511", "Enschede", "NL"),
        )
    )
    (found,) = result.reasons
    assert found.values == {"countries": ["AT", "NL"], "allowed": ["DE"]}


def test_an_offer_whose_loading_window_is_over_has_expired() -> None:
    window_end = offer().pickup_window_end
    assert window_end is not None
    assert stage3(now=window_end - timedelta(seconds=1)) == set()
    assert stage3(now=window_end) == {C.OFFER_EXPIRED}


def test_hard_rule_exclusions_are_collected_and_stop_before_routing() -> None:
    result = run_assess(item(weight_kg=2400, required_body_types=("OTHER",)))
    assert codes(result) == {C.VEH_PAYLOAD_EXCEEDED, C.VEH_BODY_TYPE_MISMATCH}
    assert result.discarded_at is CheckStage.HARD_RULES
    assert result.route_request is None


def test_finding_values_hold_limits_not_offer_content() -> None:
    (found,) = run_assess(item(weight_kg=2400)).reasons
    assert found.values == {"free_kg": 1100}
    (found,) = run_assess(position=INSIDE.model_copy(update={"pickup_distance_m": 45_500})).reasons
    assert found.values == {"distance_km": 45.5, "limit_km": 30.0}


def test_unknown_permissible_total_mass_means_no_routing() -> None:
    result = run_assess(the_vehicle=vehicle(tzgm_kg=None))
    assert codes(result) == {C.DATA_MISSING_VEHICLE_TZGM}
    assert result.route_request is None


# --- stage 4: routing --------------------------------------------------------------------------


def route(*legs: tuple[int, int], provider: str = "ors") -> Route:
    """A route from (distance_m, duration_s) legs."""
    return Route(
        provider=provider,
        distance_m=sum(d for d, _ in legs),
        duration_s=sum(s for _, s in legs),
        legs=tuple(RouteLeg(distance_m=d, duration_s=s) for d, s in legs),
        line=(KOELN, HAMBURG),
    )


BASE = route((420_000, 15_000))
# Köln -> Dortmund 1 h, Dortmund -> Bremen 3 h, Bremen -> Hamburg 1.5 h; 60 km detour.
VIA = route((90_000, 3_600), (240_000, 10_800), (150_000, 5_400))


def finish(
    candidate: OfferForMatching | None = None,
    *,
    base: RouteResult = BASE,
    via: RouteResult = VIA,
    rules: RuleSettings = RULES,
    **context: Any,
) -> Evaluation | None:
    candidate = candidate if candidate is not None else item()
    the_gap = context.get("the_gap", gap())
    now = context.get("now", NOW)
    assessment = assess(
        candidate,
        gap=the_gap,
        vehicle=context.get("the_vehicle", vehicle()),
        rules=rules,
        position=INSIDE,
        now=now,
    )
    return conclude(
        assessment,
        item=candidate,
        gap=the_gap,
        rules=rules,
        now=now,
        routes=(base, via),
        day_starts=context.get("day_starts", {}),
    )


def evaluated(*args: Any, **kwargs: Any) -> Evaluation:
    result = finish(*args, **kwargs)
    assert result is not None
    return result


def test_a_hit_carries_detour_loaded_distance_revenue_slack_and_rank() -> None:
    result = evaluated()
    assert result.outcome is CandidateOutcome.TREFFER
    assert result.reasons == ()
    assert result.discarded_at is None
    assert result.corridor_distance_m == 8_000
    assert result.detour_m == 60_000
    assert result.detour_s == 4_800
    assert result.loaded_m == 240_000
    assert result.revenue_per_km_eur == Decimal("1.583")
    # Arrival in Bremen D1 09:00 Berlin (loading from 06:00), window ends 20:00.
    assert result.time_slack_s == 11 * 3600
    assert result.rank_score == Decimal("0.0164")
    assert result.routing_provider == "ors"
    assert ENGINE_VERSION


def test_rank_prefers_the_smaller_detour_and_ignores_a_negative_one() -> None:
    small = evaluated(via=route((90_000, 3_600), (240_000, 10_800), (100_000, 5_400)))
    shorter_than_direct = evaluated(via=route((90_000, 3_600), (240_000, 10_800), (80_000, 600)))
    assert small.rank_score is not None and small.rank_score == Decimal("0.0909")
    assert shorter_than_direct.detour_m == -10_000
    assert shorter_than_direct.rank_score == Decimal("1.0000")


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"price_currency": "PLN"}, None),
        ({"price_amount": None, "price_currency": None}, None),
    ],
)
def test_revenue_per_km_only_for_a_known_euro_price(
    changes: dict[str, Any], expected: Decimal | None
) -> None:
    assert evaluated(item(**changes)).revenue_per_km_eur == expected


def test_no_revenue_per_km_without_a_loaded_distance() -> None:
    result = evaluated(via=route((90_000, 3_600), (0, 0), (330_000, 11_000)))
    assert result.loaded_m == 0
    assert result.revenue_per_km_eur is None


def test_no_revenue_per_km_beyond_the_column_range() -> None:
    """Same postal code for loading and unloading: 380 EUR over 3 m does not fit numeric(8,3)."""
    result = evaluated(via=route((90_000, 3_600), (3, 1), (330_000, 11_000)))
    assert result.revenue_per_km_eur is None
    assert evaluated(
        via=route((90_000, 3_600), (3_800, 1), (330_000, 11_000))
    ).revenue_per_km_eur == (Decimal("100.000"))


@pytest.mark.parametrize(
    ("via", "rules", "outcome"),
    [
        (route((90_000, 3_600), (240_000, 10_800), (190_000, 5_400)), RULES, "TREFFER"),
        (route((90_000, 3_600), (240_000, 10_800), (190_001, 5_400)), RULES, "VERWORFEN"),
        (
            VIA,
            RULES.model_copy(update={"detour_max_percent": 14}),
            "VERWORFEN",
        ),  # 60 km of 420 km = 14.3 %
    ],
)
def test_detour_limits_in_km_and_percent(via: Route, rules: RuleSettings, outcome: str) -> None:
    result = evaluated(via=via, rules=rules)
    assert result.outcome is CandidateOutcome(outcome)
    assert (C.DETOUR_EXCEEDED in codes(result)) is (outcome == "VERWORFEN")
    assert result.rank_score is None or outcome == "TREFFER"


def test_without_a_direct_distance_only_the_km_limit_applies() -> None:
    base = route((0, 0))
    assert evaluated(base=base, via=route((50_000, 1), (40_000, 1), (10_000, 1))).reasons == ()
    found = evaluated(base=base, via=route((50_000, 1), (40_000, 1), (10_001, 1)))
    assert codes(found) == {C.DETOUR_EXCEEDED}
    assert found.reasons[0].values == {"detour_km": 100.0, "limit_km": 100.0, "limit_percent": 25.0}


def test_the_approach_is_the_leg_from_the_unloading_place_to_the_new_loading_place() -> None:
    """J47: distance from the gap start (last unloading place) to the offer's loading place."""
    result = evaluated()
    assert (result.approach_m, result.approach_s) == (90_000, 3_600)
    missing = RouteUnavailable(provider="ors", reason=UnavailableReason.NO_ROUTE)
    assert evaluated(via=missing).approach_m is None
    assert evaluated(via=missing).approach_s is None
    discarded = run_assess(item(weight_kg=5000))
    unrouted = conclude(
        discarded, item=item(), gap=gap(), rules=RULES, now=NOW, routes=None, day_starts={}
    )
    assert unrouted is not None and unrouted.approach_m is None


def test_no_route_from_the_provider_is_a_review_case() -> None:
    missing = RouteUnavailable(provider="ors", reason=UnavailableReason.NO_ROUTE)
    for base, via in ((missing, VIA), (BASE, missing)):
        result = evaluated(base=base, via=via)
        assert result.outcome is CandidateOutcome.PRUEFFALL
        assert codes(result) == {C.ROUTE_UNAVAILABLE}
        assert result.detour_m is None and result.loaded_m is None
        assert result.routing_provider == "ors"


@pytest.mark.parametrize(
    "reason", [UnavailableReason.PROVIDER_ERROR, UnavailableReason.NOT_CONFIGURED]
)
def test_a_provider_failure_defers_the_offer_to_the_next_takt(reason: UnavailableReason) -> None:
    failed = RouteUnavailable(provider="ors", reason=reason)
    assert finish(base=failed) is None
    assert finish(via=failed) is None


def test_routes_are_required_exactly_when_requested() -> None:
    assessment = run_assess()
    with pytest.raises(ValueError, match="routes"):
        conclude(
            assessment, item=item(), gap=gap(), rules=RULES, now=NOW, routes=None, day_starts={}
        )
    discarded = run_assess(item(weight_kg=5000))
    with pytest.raises(ValueError, match="routes"):
        conclude(
            discarded,
            item=item(),
            gap=gap(),
            rules=RULES,
            now=NOW,
            routes=(BASE, VIA),
            day_starts={},
        )


def test_a_via_route_needs_three_legs() -> None:
    with pytest.raises(ValueError, match="three legs"):
        finish(via=route((1, 1), (1, 1)))


# --- stage 4: time windows -----------------------------------------------------------------------


def at(hours: float) -> datetime:
    """D1 at `hours` UTC."""
    return D1 + timedelta(hours=hours)


@pytest.mark.parametrize(
    ("window_end", "expected", "outcome", "slack_h"),
    [
        # Window open since D0 04:00 UTC: loading on arrival D0 15:30 UTC, Bremen at 18:30.
        (at(12), set(), "TREFFER", 20.5),
        (at(-8), {C.TIME_TIGHT}, "PRUEFFALL", 0.5),  # ends 16:00, buffer 60 min
        (at(-8.75), {C.TIME_PICKUP_UNREACHABLE}, "VERWORFEN", -0.25),
    ],
)
def test_pickup_window(
    window_end: datetime, expected: set[ReasonCode], outcome: str, slack_h: float
) -> None:
    result = evaluated(item(pickup_window_start=at(-20), pickup_window_end=window_end))
    assert codes(result) == expected
    assert result.outcome is CandidateOutcome(outcome)
    assert result.time_slack_s == round(slack_h * 3600)


def test_an_unreachable_pickup_window_is_discarded_at_the_routing_stage() -> None:
    result = evaluated(item(pickup_window_start=at(-20), pickup_window_end=at(-8.75)))
    assert result.discarded_at is CheckStage.ROUTING
    assert result.reasons[0].values == {"slack_min": -15}


@pytest.mark.parametrize(
    ("window_end", "expected", "outcome"),
    [
        (at(9), set(), "TREFFER"),  # arrival 08:00 UTC, buffer 60 min ends 08:00
        (at(8.5), {C.TIME_TIGHT}, "PRUEFFALL"),
        (at(7.99), {C.TIME_DELIVERY_UNREACHABLE}, "VERWORFEN"),
    ],
)
def test_delivery_window(window_end: datetime, expected: set[ReasonCode], outcome: str) -> None:
    result = evaluated(item(delivery_window_start=at(6), delivery_window_end=window_end))
    assert codes(result) == expected
    assert result.outcome is CandidateOutcome(outcome)


def test_waiting_for_the_delivery_window_to_open() -> None:
    # Arrival 08:00 UTC, unloading from 10:00; last leg 1.5 h -> 11:30 at the gap end, which is
    # the next tour's loading start minus its buffer (I35): reachable, exactly the buffer left.
    result = evaluated(
        item(delivery_window_start=at(10), delivery_window_end=at(20)),
        the_gap=gap(latest_end=at(11.5)),
    )
    assert codes(result) == set()
    assert result.time_slack_s == 3600


@pytest.mark.parametrize(
    ("latest_end", "expected", "outcome"),
    [
        (None, set(), "TREFFER"),  # home: no deadline (I35)
        (at(9.5), set(), "TREFFER"),  # arrival 09:30 UTC at the gap end
        (at(9), {C.TIME_TIGHT}, "PRUEFFALL"),  # within the next tour's pickup buffer
        (at(8.49), {C.TIME_NEXT_STOP_UNREACHABLE}, "VERWORFEN"),
    ],
)
def test_next_fixed_stop(
    latest_end: datetime | None, expected: set[ReasonCode], outcome: str
) -> None:
    result = evaluated(the_gap=gap(latest_end=latest_end))
    assert codes(result) == expected
    assert result.outcome is CandidateOutcome(outcome)


def test_time_tight_names_every_tight_window_once() -> None:
    result = evaluated(
        item(delivery_window_start=at(6), delivery_window_end=at(8.5)),
        the_gap=gap(latest_end=at(9)),
    )
    (found,) = result.reasons
    assert found.code is C.TIME_TIGHT
    assert found.values == {"windows": ["delivery", "next_stop"], "slack_min": 30}


def test_departure_is_not_before_now() -> None:
    late = NOW + timedelta(days=1, hours=3)  # D1 08:00 UTC, gap started long ago
    result = evaluated(
        item(pickup_window_start=at(0), pickup_window_end=at(20)),
        now=late,
    )
    # Dortmund at 09:00, Bremen at 12:00; delivery window ends 19:00.
    assert result.time_slack_s == 7 * 3600


def test_unknown_offer_windows_are_not_checked() -> None:
    result = evaluated(
        item(
            pickup_window_start=None,
            pickup_window_end=None,
            delivery_window_start=None,
            delivery_window_end=None,
        )
    )
    assert codes(result) == {C.DATA_MISSING_DATES}
    assert result.time_slack_s is None


def test_windows_of_a_contradictory_offer_are_not_checked() -> None:
    """Unloading before loading (MOCK-0010): the windows are as good as unknown, review case."""
    result = evaluated(
        item(
            delivery_window_start=at(-20),
            delivery_window_end=at(-18),
            data_quality=(DataQualityFlag.CONTRADICTORY,),
        )
    )
    assert codes(result) == {C.DATA_CONTRADICTORY}
    assert result.outcome is CandidateOutcome.PRUEFFALL
    assert result.time_slack_s is None


def test_an_unknown_gap_start_is_a_review_case_without_time_checks() -> None:
    result = evaluated(item(delivery_window_end=at(1)), the_gap=gap(earliest_start=None))
    assert codes(result) == {C.DATA_MISSING_DATES}
    assert result.reasons[0].values == {"missing": ["gap_start"]}
    assert result.time_slack_s is None


def test_exclusions_from_routing_keep_earlier_review_findings() -> None:
    result = evaluated(
        item(price_amount=None, price_currency=None),
        via=route((90_000, 3_600), (240_000, 10_800), (300_000, 5_400)),
    )
    assert codes(result) == {C.DATA_MISSING_PRICE, C.DETOUR_EXCEEDED}
    assert result.outcome is CandidateOutcome.VERWORFEN


# --- outcomes without routing ------------------------------------------------------------------


def test_outcome_without_routing() -> None:
    discarded = run_assess(item(weight_kg=5000))
    result = conclude(
        discarded, item=item(), gap=gap(), rules=RULES, now=NOW, routes=None, day_starts={}
    )
    assert result is not None
    assert result.outcome is CandidateOutcome.VERWORFEN
    assert result.discarded_at is CheckStage.HARD_RULES

    review = run_assess(the_vehicle=vehicle(tzgm_kg=None))
    result = conclude(
        review, item=item(), gap=gap(), rules=RULES, now=NOW, routes=None, day_starts={}
    )
    assert result is not None
    assert result.outcome is CandidateOutcome.PRUEFFALL
    assert result.rank_score is None
    assert result.routing_provider is None


# --- J48, J49, J73: working day (C17, C18) ------------------------------------------------------
# Overtime is possible: the working day never discards an offer, it only marks a review case,
# and the dispatcher decides (J73). RULES: working day 8 h, minimum remainder 4 h.

D0_DAY = date(2026, 12, 7)
D1_DAY = date(2026, 12, 8)
# Loads on arrival at D0 15:30 UTC and unloads on arrival in Bremen at D0 18:30 UTC.
SAME_DAY_LOAD: dict[str, Any] = {
    "pickup_window_start": at(-20),
    "pickup_window_end": at(12),
    "delivery_window_start": at(-20),
    "delivery_window_end": at(12),
}


@pytest.mark.parametrize(
    ("day_starts", "changes", "expected"),
    [
        # Main tour from D0 05:00 UTC: day ends 13:00, the gap starts 14:30, Bremen at 18:30.
        (
            {D0_DAY: NOW},
            SAME_DAY_LOAD,
            {
                C.TIME_WORKDAY_EXCEEDED: {"overtime_min": 330, "workday_min": 480},
                C.TIME_WORKDAY_SHORT: {"remaining_min": 0, "min_remaining_min": 240},
            },
        ),
        # Day from D0 12:00 UTC: ends 20:00, 5.5 h left at the gap start, Bremen at 18:30.
        ({D0_DAY: at(-12)}, SAME_DAY_LOAD, {}),
        # Loading on D1 starts a new working day: from 05:00 to 13:00, Bremen at 08:00.
        ({D0_DAY: NOW}, {}, {}),
        # Without known stops the loading starts the day.
        ({}, SAME_DAY_LOAD, {}),
        # A stop of the vehicle at D1 00:00 Berlin starts D1: ends 07:00 UTC, Bremen at 08:00.
        (
            {D0_DAY: NOW, D1_DAY: at(-1)},
            {},
            {C.TIME_WORKDAY_EXCEEDED: {"overtime_min": 60, "workday_min": 480}},
        ),
        # Waiting for the unloading window counts: unloading from D1 10:00.
        (
            {D1_DAY: at(-1)},
            {"delivery_window_start": at(10), "delivery_window_end": at(20)},
            {C.TIME_WORKDAY_EXCEEDED: {"overtime_min": 180, "workday_min": 480}},
        ),
    ],
)
def test_working_day_matrix(
    day_starts: dict[date, datetime],
    changes: dict[str, Any],
    expected: dict[ReasonCode, dict[str, int]],
) -> None:
    result = evaluated(item(**changes), day_starts=day_starts)
    found = {r.code: r.values for r in result.reasons}
    assert found == expected
    assert result.discarded_at is None
    assert result.outcome is (CandidateOutcome.PRUEFFALL if expected else CandidateOutcome.TREFFER)


def test_a_short_remainder_with_an_order_that_still_fits_is_a_review_case() -> None:
    # Day from D0 08:00 UTC ends 16:00; the gap starts 14:30: 90 min left. A short order
    # (Dortmund at 14:40, Bremen at 15:00) ends within the day.
    result = evaluated(
        item(**SAME_DAY_LOAD),
        via=route((10_000, 600), (20_000, 1_200), (400_000, 13_200)),
        day_starts={D0_DAY: at(-16)},
    )
    found = {r.code: r.values for r in result.reasons}
    assert found == {C.TIME_WORKDAY_SHORT: {"remaining_min": 90, "min_remaining_min": 240}}
    assert result.outcome is CandidateOutcome.PRUEFFALL


def test_the_remainder_counts_from_now_when_the_gap_started_before() -> None:
    # Day from D0 12:00 UTC ends 20:00. At 14:30 5.5 h are left, at 17:00 only 3 h.
    late = at(-7)  # D0 17:00 UTC
    result = evaluated(
        item(**SAME_DAY_LOAD),
        via=route((10_000, 600), (20_000, 1_200), (400_000, 13_200)),
        day_starts={D0_DAY: at(-12)},
        now=late,
    )
    found = {r.code: r.values for r in result.reasons}
    assert found == {C.TIME_WORKDAY_SHORT: {"remaining_min": 180, "min_remaining_min": 240}}


def test_unknown_gap_start_checks_no_working_day() -> None:
    result = evaluated(the_gap=gap(earliest_start=None), day_starts={D0_DAY: NOW})
    assert codes(result) == {C.DATA_MISSING_DATES}


# --- J49, J74: total weight as a traffic light ---------------------------------------------------


@pytest.mark.parametrize(
    ("weight", "free_kg", "vehicle_changes", "light", "total"),
    [
        (800, 1100, {"curb_weight_kg": 2300}, WeightLight.GRUEN, 3100),
        (800, 1100, {"curb_weight_kg": 2700}, WeightLight.GRUEN, 3500),  # exactly F.1
        (800, 1100, {"curb_weight_kg": 2800}, WeightLight.ROT, 3600),
        (800, 1100, {}, WeightLight.GRUEN, 3200),  # empty weight = F.1 - payload
        (400, 500, {"curb_weight_kg": 2300}, WeightLight.GRUEN, 3300),  # 600 kg on board
        (400, 500, {"curb_weight_kg": 2600}, WeightLight.ROT, 3600),
        (None, 1100, {"curb_weight_kg": 2300}, WeightLight.UNBEKANNT, None),
        (800, 1100, {"tzgm_kg": None, "curb_weight_kg": 2300}, WeightLight.UNBEKANNT, None),
        (800, None, {"curb_weight_kg": 2300}, WeightLight.UNBEKANNT, None),
        (800, 1100, {"payload_kg": None, "curb_weight_kg": 2300}, WeightLight.UNBEKANNT, None),
        (800, 1100, {"payload_kg": None}, WeightLight.UNBEKANNT, None),
    ],
)
def test_weight_light_matrix(
    weight: int | None,
    free_kg: int | None,
    vehicle_changes: dict[str, Any],
    light: WeightLight,
    total: int | None,
) -> None:
    check = weight_light(weight_kg=weight, free_kg=free_kg, vehicle=vehicle(**vehicle_changes))
    assert (check.light, check.total_kg) == (light, total)
    expected_limit = vehicle_changes.get("tzgm_kg", 3500)
    assert check.limit_kg == expected_limit


def test_a_red_light_discards_the_offer_before_routing() -> None:
    result = run_assess(the_vehicle=vehicle(curb_weight_kg=2800))
    assert codes(result) == {C.VEH_TOTAL_WEIGHT_EXCEEDED}
    assert result.reasons[0].values == {"total_kg": 3600, "limit_kg": 3500}
    assert result.discarded_at is CheckStage.HARD_RULES
    assert result.route_request is None


def test_a_green_light_adds_nothing() -> None:
    assert run_assess(the_vehicle=vehicle(curb_weight_kg=2300)).reasons == ()


def test_too_heavy_for_the_payload_is_named_once() -> None:
    result = run_assess(item(weight_kg=1200))
    assert codes(result) == {C.VEH_PAYLOAD_EXCEEDED}


@pytest.mark.parametrize(
    ("candidate", "the_vehicle", "expected"),
    [
        (item(weight_kg=None), vehicle(curb_weight_kg=2300), C.DATA_MISSING_WEIGHT),
        (item(), vehicle(tzgm_kg=None), C.DATA_MISSING_VEHICLE_TZGM),
        (item(), vehicle(payload_kg=None, curb_weight_kg=2300), C.DATA_MISSING_VEHICLE_PAYLOAD),
    ],
)
def test_an_unknown_light_is_a_review_case_through_the_missing_value(
    candidate: OfferForMatching, the_vehicle: VehicleProfile, expected: ReasonCode
) -> None:
    # A gap of a vehicle without payload has no free payload either (tours.gaps).
    free_kg = the_vehicle.payload_kg
    result = run_assess(candidate, the_vehicle=the_vehicle, the_gap=gap(free_kg=free_kg))
    assert expected in codes(result)
    assert C.VEH_TOTAL_WEIGHT_EXCEEDED not in codes(result)
    assert result.discarded_at is None
