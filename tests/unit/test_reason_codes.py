"""Reason-code catalogue (DATA_MODEL 4.4): codes, severities, German texts and the generated doc."""

from pathlib import Path

import pytest

import generate_reason_codes
from dispo_assistent.matching.reasons import (
    CheckStage,
    Reason,
    ReasonCode,
    ReasonSeverity,
    catalogue_markdown,
    reason,
)

ROOT = Path(__file__).resolve().parents[2]

EXCLUSION = {
    "EXCLUDED_BY_ADMIN",
    "ALREADY_NOTIFIED_UNCHANGED",
    "ALREADY_TAKEN",
    "CORRIDOR_DISTANCE_EXCEEDED",
    "CORRIDOR_WRONG_DIRECTION",
    "VEH_PAYLOAD_EXCEEDED",
    "VEH_TOTAL_WEIGHT_EXCEEDED",
    "VEH_LOADING_METERS_EXCEEDED",
    "VEH_LENGTH_EXCEEDED",
    "VEH_WIDTH_EXCEEDED",
    "VEH_HEIGHT_EXCEEDED",
    "VEH_BODY_TYPE_MISMATCH",
    "VEH_EQUIPMENT_MISSING",
    "VEH_LOADING_METHOD_UNSUPPORTED",
    "VEH_COUNTRY_NOT_ALLOWED",
    "OFFER_EXPIRED",
    "OFFER_EXCLUDED_BY_RULE",
    "DETOUR_EXCEEDED",
    "TIME_PICKUP_UNREACHABLE",
    "TIME_DELIVERY_UNREACHABLE",
    "TIME_NEXT_STOP_UNREACHABLE",
}
REVIEW = {
    "DATA_MISSING_WEIGHT",
    "DATA_MISSING_LOADING_METERS",
    "DATA_MISSING_DIMENSIONS",
    "DATA_MISSING_LOCATION",
    "DATA_MISSING_DATES",
    "DATA_MISSING_PRICE",
    "DATA_MISSING_EQUIPMENT_INFO",
    "DATA_MISSING_VEHICLE_PAYLOAD",
    "DATA_MISSING_VEHICLE_DIMENSIONS",
    "DATA_MISSING_VEHICLE_EQUIPMENT",
    "DATA_MISSING_VEHICLE_TZGM",
    "DATA_CONTRADICTORY",
    "REQUIREMENT_UNCLEAR",
    "HEIGHT_REQUIRES_CHECK",
    "ROUTE_UNAVAILABLE",
    "TIME_TIGHT",
    "TIME_WORKDAY_EXCEEDED",
    "TIME_WORKDAY_SHORT",
    "PRICE_IMPLAUSIBLE",
    "SYSTEM_ERROR",
}


def test_catalogue_matches_data_model_exactly() -> None:
    assert {code.value for code in ReasonCode} == EXCLUSION | REVIEW


@pytest.mark.parametrize("code", list(ReasonCode))
def test_severity_follows_the_data_model(code: ReasonCode) -> None:
    expected = ReasonSeverity.EXCLUSION if code.value in EXCLUSION else ReasonSeverity.REVIEW
    assert code.severity is expected


@pytest.mark.parametrize("code", list(ReasonCode))
def test_every_code_explains_itself_in_german(code: ReasonCode) -> None:
    assert code.message_de.strip()
    assert code.message_de[0].isupper()
    assert not code.message_de.endswith(".")


def test_stages_follow_architecture_8() -> None:
    assert ReasonCode.ALREADY_NOTIFIED_UNCHANGED.stage is CheckStage.EXCLUSION
    assert ReasonCode.DATA_MISSING_PRICE.stage is CheckStage.COMPLETENESS
    assert ReasonCode.CORRIDOR_WRONG_DIRECTION.stage is CheckStage.CORRIDOR
    assert ReasonCode.VEH_PAYLOAD_EXCEEDED.stage is CheckStage.HARD_RULES
    assert ReasonCode.DATA_MISSING_VEHICLE_PAYLOAD.stage is CheckStage.HARD_RULES
    assert ReasonCode.DETOUR_EXCEEDED.stage is CheckStage.ROUTING
    assert ReasonCode.TIME_TIGHT.stage is CheckStage.ROUTING
    assert ReasonCode.SYSTEM_ERROR.stage is None


def test_reason_carries_code_severity_text_and_values() -> None:
    found = reason(ReasonCode.VEH_PAYLOAD_EXCEEDED, free_kg=1100)
    assert found == Reason(
        code=ReasonCode.VEH_PAYLOAD_EXCEEDED,
        severity=ReasonSeverity.EXCLUSION,
        message_de=ReasonCode.VEH_PAYLOAD_EXCEEDED.message_de,
        values={"free_kg": 1100},
    )
    assert found.model_dump(mode="json") == {
        "code": "VEH_PAYLOAD_EXCEEDED",
        "severity": "exclusion",
        "message_de": ReasonCode.VEH_PAYLOAD_EXCEEDED.message_de,
        "values": {"free_kg": 1100},
    }


def test_reason_without_values() -> None:
    assert reason(ReasonCode.TIME_TIGHT).values == {}


def test_markdown_lists_every_code_once() -> None:
    text = catalogue_markdown()
    assert text.startswith("# Reason Codes")
    for code in ReasonCode:
        assert text.count(f"| `{code.value}` |") == 1
    assert text.endswith("\n")


def test_generated_doc_is_up_to_date() -> None:
    """docs/REASON_CODES.md is generated; regenerate with scripts/generate_reason_codes.py."""
    current = (ROOT / "docs" / "REASON_CODES.md").read_text(encoding="utf-8")
    assert current == catalogue_markdown()


def test_generator_writes_and_checks(tmp_path: Path) -> None:
    target = tmp_path / "REASON_CODES.md"
    lines: list[str] = []
    assert generate_reason_codes.main(["--output", str(target), "--check"], out=lines.append) == 1
    assert generate_reason_codes.main(["--output", str(target)], out=lines.append) == 0
    assert target.read_bytes() == catalogue_markdown().encode("utf-8")
    assert generate_reason_codes.main(["--output", str(target), "--check"], out=lines.append) == 0
    target.write_text("stale\n", encoding="utf-8", newline="\n")
    assert generate_reason_codes.main(["--output", str(target), "--check"], out=lines.append) == 1
    assert any("out of date" in line for line in lines)
