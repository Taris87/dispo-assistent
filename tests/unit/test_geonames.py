"""Parsing of GeoNames postal-code rows (tab separated, twelve columns)."""

from pathlib import Path

import pytest

from dispo_assistent.geo.geonames import PostalCodeRecord, parse_geonames

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "tests" / "fixtures" / "postal_codes" / "DE_sample.txt"

HAMBURG = (
    "DE\t20095\tHamburg Altstadt\tHamburg\tHH\t\t00\tHamburg, Freie und Hansestadt\t02000"
    "\t53.5503\t9.9931\t6"
)


def test_parses_a_row_into_a_record() -> None:
    (record,) = list(parse_geonames([HAMBURG]))
    assert record == PostalCodeRecord(
        country="DE",
        postal_code="20095",
        city="Hamburg Altstadt",
        latitude=53.5503,
        longitude=9.9931,
    )


def test_blank_and_malformed_rows_are_skipped() -> None:
    rows = [
        "",
        "   ",
        "DE\t20095\tonly three columns",
        HAMBURG,
        "DE\t80331\tMünchen\t\t\t\t\t\t\tabc\t11.5\t4",
    ]
    records = list(parse_geonames(rows))
    assert [r.postal_code for r in records] == ["20095"]


def test_other_countries_are_filtered_out() -> None:
    austria = HAMBURG.replace("DE\t20095\tHamburg Altstadt", "AT\t1010\tWien")
    assert list(parse_geonames([austria, HAMBURG], country="DE")) == list(parse_geonames([HAMBURG]))
    assert [r.country for r in parse_geonames([austria], country="AT")] == ["AT"]


def test_sample_file_holds_only_large_german_cities_with_coordinates() -> None:
    records = list(parse_geonames(SAMPLE.read_text(encoding="utf-8").splitlines()))
    assert len(records) >= 5
    assert {r.postal_code for r in records} >= {"20095", "80331", "10115", "50667", "60311"}
    for record in records:
        assert record.country == "DE"
        assert 47.0 < record.latitude < 55.1
        assert 5.8 < record.longitude < 15.1


@pytest.mark.parametrize("prefix", ["20", "80", "10"])
def test_region_is_the_first_two_digits(prefix: str) -> None:
    records = list(parse_geonames(SAMPLE.read_text(encoding="utf-8").splitlines()))
    assert any(r.region == prefix for r in records)
    for record in records:
        assert record.region == record.postal_code[:2]
