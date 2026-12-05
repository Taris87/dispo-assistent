"""Postal codes against PostGIS: upsert, lookup, region prefix, indexes."""

from datetime import date
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.geo.geonames import parse_geonames
from dispo_assistent.geo.repository import (
    count_postal_codes,
    find_postal_code,
    postal_codes_in_region,
    upsert_postal_codes,
)

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "tests" / "fixtures" / "postal_codes" / "DE_sample.txt"


def sample_records() -> list:  # type: ignore[type-arg]
    return list(parse_geonames(SAMPLE.read_text(encoding="utf-8").splitlines()))


async def test_upsert_is_idempotent_and_lookups_work(session: AsyncSession) -> None:
    records = sample_records()
    written = await upsert_postal_codes(
        session, records, source="test", source_date=date(2026, 12, 1)
    )
    assert written == len(records)
    assert await upsert_postal_codes(
        session, records, source="test", source_date=date(2026, 12, 2)
    ) == len(records)
    assert await count_postal_codes(session, "DE") >= len(records)

    hits = await find_postal_code(session, "DE", "20095")
    assert [hit.city for hit in hits] == ["Hamburg Altstadt"]
    assert abs(hits[0].latitude - 53.5503) < 1e-4
    assert abs(hits[0].longitude - 9.9931) < 1e-4

    assert await find_postal_code(session, "DE", "20095", city="Nirgendwo") == []
    assert await find_postal_code(session, "DE", "99999") == []

    assert await postal_codes_in_region(session, "DE", "20") == ["20095", "20457"]
    assert await postal_codes_in_region(session, "DE", "04") == ["04109"]


async def test_region_and_spatial_indexes_exist(session: AsyncSession) -> None:
    names = set(
        (
            await session.scalars(
                text("SELECT indexname FROM pg_indexes WHERE tablename = 'postal_codes'")
            )
        ).all()
    )
    assert {"ix_postal_codes_region", "ix_postal_codes_point", "pk_postal_codes"} <= names
