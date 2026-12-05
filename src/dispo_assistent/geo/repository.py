"""Database access for postal codes: bulk upsert and lookups."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.db.base import SRID_WGS84
from dispo_assistent.geo.geonames import PostalCodeRecord
from dispo_assistent.geo.models import PostalCode

BATCH_SIZE = 1000


@dataclass(frozen=True)
class PostalCodeHit:
    country: str
    postal_code: str
    city: str
    latitude: float
    longitude: float


async def upsert_postal_codes(
    session: AsyncSession,
    records: Iterable[PostalCodeRecord],
    *,
    source: str,
    source_date: date,
) -> int:
    """Insert or update records in batches; returns the number of records written."""
    written = 0
    batch: list[dict[str, object]] = []

    async def flush() -> None:
        nonlocal written
        if not batch:
            return
        statement = insert(PostalCode).values(batch)
        statement = statement.on_conflict_do_update(
            index_elements=[PostalCode.country, PostalCode.postal_code, PostalCode.city],
            set_={
                "point": statement.excluded.point,
                "source": statement.excluded.source,
                "source_date": statement.excluded.source_date,
            },
        )
        await session.execute(statement)
        written += len(batch)
        batch.clear()

    for record in records:
        batch.append(
            {
                "country": record.country,
                "postal_code": record.postal_code,
                "city": record.city,
                "point": func.ST_SetSRID(
                    func.ST_MakePoint(record.longitude, record.latitude), SRID_WGS84
                ),
                "source": source,
                "source_date": source_date,
            }
        )
        if len(batch) >= BATCH_SIZE:
            await flush()
    await flush()
    return written


async def find_postal_code(
    session: AsyncSession, country: str, postal_code: str, *, city: str | None = None
) -> list[PostalCodeHit]:
    """All places for a postal code (ordered by city), optionally narrowed to one city."""
    statement = (
        select(
            PostalCode.country,
            PostalCode.postal_code,
            PostalCode.city,
            func.ST_Y(PostalCode.point).label("latitude"),
            func.ST_X(PostalCode.point).label("longitude"),
        )
        .where(PostalCode.country == country, PostalCode.postal_code == postal_code)
        .order_by(PostalCode.city)
    )
    if city is not None:
        statement = statement.where(PostalCode.city == city)
    rows = (await session.execute(statement)).all()
    return [
        PostalCodeHit(
            country=row.country,
            postal_code=row.postal_code,
            city=row.city,
            latitude=float(row.latitude),
            longitude=float(row.longitude),
        )
        for row in rows
    ]


async def resolve_postal_code(
    session: AsyncSession, country: str, postal_code: str, *, city: str | None = None
) -> PostalCodeHit | None:
    """The place for a postal code: the named city if listed there, else the first by name."""
    if city is not None:
        hits = await find_postal_code(session, country, postal_code, city=city)
        if hits:
            return hits[0]
    hits = await find_postal_code(session, country, postal_code)
    return hits[0] if hits else None


async def postal_codes_in_region(session: AsyncSession, country: str, region: str) -> list[str]:
    """Distinct postal codes whose first two digits equal `region` (uses ix_postal_codes_region)."""
    statement = (
        select(PostalCode.postal_code)
        .where(PostalCode.country == country, func.left(PostalCode.postal_code, 2) == region)
        .distinct()
        .order_by(PostalCode.postal_code)
    )
    return list((await session.scalars(statement)).all())


async def count_postal_codes(session: AsyncSession, country: str) -> int:
    value = await session.scalar(
        select(func.count()).select_from(PostalCode).where(PostalCode.country == country)
    )
    return int(value or 0)
