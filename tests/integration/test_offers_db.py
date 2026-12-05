"""Ingest of mock offers into PostgreSQL: offer row, points from the postal-code table, raw
payloads, audit, idempotence and the deletion deadline."""

import copy
import json
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.audit.models import AuditEvent
from dispo_assistent.core.clock import FixedClock
from dispo_assistent.core.errors import InvalidResponse
from dispo_assistent.exchange.mock import MockFreightSearch
from dispo_assistent.exchange.schemas import RawOffer
from dispo_assistent.geo.geonames import parse_geonames
from dispo_assistent.geo.repository import resolve_postal_code, upsert_postal_codes
from dispo_assistent.offers.models import Offer, OfferRawPayload
from dispo_assistent.offers.repository import payload_hash
from dispo_assistent.offers.service import IngestResult, ingest_offer

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "tests" / "fixtures" / "postal_codes" / "DE_sample.txt"
FIXTURES = ROOT / "fixtures" / "exchange" / "freight-offers"
D0 = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)


async def load_sample(session: AsyncSession, *, without: str | None = None) -> None:
    """The postal-code sample, optionally without one postal code."""
    lines = [
        line
        for line in SAMPLE.read_text(encoding="utf-8").splitlines()
        if without is None or line.split("\t")[1] != without
    ]
    await upsert_postal_codes(
        session, parse_geonames(lines), source="test", source_date=date(2026, 12, 1)
    )


async def lookup(public_id: str, at: datetime = D0) -> RawOffer:
    raw = await MockFreightSearch(FixedClock(at), FIXTURES).lookup_offer(public_id)
    assert raw is not None
    return raw


async def ingest(session: AsyncSession, raw: RawOffer, at: datetime = D0) -> IngestResult:
    return await ingest_offer(
        session,
        FixedClock(at),
        raw,
        source=MockFreightSearch(FixedClock(at), FIXTURES).provider,
        deep_link_hosts=frozenset({"mock.exchange.test"}),
    )


async def coordinates(session: AsyncSession, offer_id: uuid.UUID) -> tuple[object, ...]:
    row = (
        await session.execute(
            select(
                func.ST_X(Offer.pickup_point),
                func.ST_Y(Offer.pickup_point),
                func.ST_X(Offer.delivery_point),
                func.ST_Y(Offer.delivery_point),
            ).where(Offer.id == offer_id)
        )
    ).one()
    return tuple(row)


async def count(
    session: AsyncSession, model: type[OfferRawPayload] | type[AuditEvent], offer_id: uuid.UUID
) -> int:
    value = await session.scalar(
        select(func.count()).select_from(model).where(model.offer_id == offer_id)
    )
    return int(value or 0)


async def test_resolve_postal_code_prefers_the_named_city(session: AsyncSession) -> None:
    await load_sample(session)
    hit = await resolve_postal_code(session, "DE", "20095", city="Hamburg Altstadt")
    assert hit is not None
    assert hit.city == "Hamburg Altstadt"
    fallback = await resolve_postal_code(session, "DE", "20095", city="Hamburg")
    assert fallback is not None
    assert fallback.city == "Hamburg Altstadt"
    assert await resolve_postal_code(session, "DE", "99999") is None


async def test_ingest_stores_offer_points_raw_payload_and_audit(session: AsyncSession) -> None:
    await load_sample(session)
    raw = await lookup("MOCK-0002")  # Leipzig -> Nürnberg, both in the sample
    result = await ingest(session, raw)
    assert (result.created, result.content_changed, result.raw_payload_stored) == (True, True, True)

    offer = await session.get(Offer, result.offer_id)
    assert offer is not None
    assert offer.source == "mock"
    assert offer.public_id == "MOCK-0002"
    assert offer.weight_kg == 600
    assert offer.loading_meters == Decimal("2.40")
    assert offer.price_amount == Decimal("420.00")
    assert offer.required_body_types == ["CURTAIN"]
    assert offer.data_quality == ["COMPLETE"]
    assert offer.pickup_location == {
        "country": "DE",
        "postal_code": "04109",
        "city": "Leipzig",
        "precision": "POSTAL_CODE",
    }
    assert offer.pickup_window_start == datetime(2026, 12, 8, 7, 0, tzinfo=UTC)
    assert offer.first_seen_at == offer.last_seen_at == D0
    assert offer.retention_until == datetime(2026, 12, 8, 23, 0, tzinfo=UTC)
    assert offer.deleted_at is None
    assert offer.normalizer_version == result.offer.normalizer_version

    pickup_x, pickup_y, delivery_x, delivery_y = await coordinates(session, result.offer_id)
    assert (pickup_x, pickup_y) == pytest.approx((12.3731, 51.3397))
    assert (delivery_x, delivery_y) == pytest.approx((11.0767, 49.4521))

    payloads = (
        await session.scalars(
            select(OfferRawPayload).where(OfferRawPayload.offer_id == result.offer_id)
        )
    ).all()
    assert len(payloads) == 1
    assert payloads[0].payload == raw.payload
    assert payloads[0].payload_hash == payload_hash(raw.payload)
    assert payloads[0].retention_until == offer.retention_until

    events = (
        await session.scalars(select(AuditEvent).where(AuditEvent.offer_id == result.offer_id))
    ).all()
    assert [(e.event_type, e.actor_type) for e in events] == [("OFFER_SEEN", "SYSTEM")]
    details = json.dumps(events[0].details, ensure_ascii=False)
    assert "TEST" not in details  # no free text, no provider name
    assert "MOCK-0002" not in details  # no public id
    assert events[0].details["created"] is True


async def test_unchanged_offer_is_idempotent(session: AsyncSession) -> None:
    await load_sample(session)
    first = await ingest(session, await lookup("MOCK-0002"))
    later = datetime(2026, 12, 7, 9, 30, tzinfo=UTC)
    second = await ingest(session, await lookup("MOCK-0002", at=later), at=later)

    assert second.offer_id == first.offer_id
    assert (second.created, second.content_changed, second.raw_payload_stored) == (
        False,
        False,
        False,
    )
    offer = await session.get(Offer, first.offer_id)
    assert offer is not None
    await session.refresh(offer)
    assert (offer.first_seen_at, offer.last_seen_at) == (D0, later)
    assert await count(session, OfferRawPayload, first.offer_id) == 1
    assert await count(session, AuditEvent, first.offer_id) == 1


async def test_changed_content_is_stored_and_audited_again(session: AsyncSession) -> None:
    await load_sample(session)
    raw = await lookup("MOCK-0002")
    first = await ingest(session, raw)

    changed = copy.deepcopy(raw.payload)
    changed["price"]["amount"] = 455
    second = await ingest(session, RawOffer.from_payload(changed, D0))
    assert (second.created, second.content_changed, second.raw_payload_stored) == (
        False,
        True,
        True,
    )
    assert second.offer.content_hash != first.offer.content_hash
    offer = await session.get(Offer, first.offer_id)
    assert offer is not None
    await session.refresh(offer)
    assert offer.price_amount == Decimal("455.00")
    assert offer.content_hash == second.offer.content_hash
    assert await count(session, OfferRawPayload, first.offer_id) == 2
    assert await count(session, AuditEvent, first.offer_id) == 2


async def test_postal_code_missing_from_the_table_leaves_the_point_unknown(
    session: AsyncSession,
) -> None:
    await load_sample(session, without="44135")
    result = await ingest(session, await lookup("MOCK-0001"))  # Dortmund is left out
    offer = await session.get(Offer, result.offer_id)
    assert offer is not None
    assert offer.data_quality == ["POSTAL_CODE_UNKNOWN"]
    pickup_x, pickup_y, delivery_x, delivery_y = await coordinates(session, result.offer_id)
    assert (pickup_x, pickup_y) == (None, None)
    assert (delivery_x, delivery_y) == pytest.approx((8.8072, 53.0758))  # Bremen


async def test_postal_area_gets_no_point_and_no_lookup(session: AsyncSession) -> None:
    await load_sample(session)
    data = copy.deepcopy((await lookup("MOCK-0002")).payload)
    data["loadingPlaces"][0]["address"]["postalCode"] = "04"
    result = await ingest(session, RawOffer.from_payload(data, D0))
    offer = await session.get(Offer, result.offer_id)
    assert offer is not None
    assert offer.data_quality == ["POSTAL_CODE_PARTIAL"]
    assert offer.pickup_point is None
    assert offer.delivery_point is not None


async def test_offer_seen_again_after_deletion_is_filled_again(session: AsyncSession) -> None:
    await load_sample(session)
    first = await ingest(session, await lookup("MOCK-0002"))
    offer = await session.get(Offer, first.offer_id)
    assert offer is not None
    offer.deleted_at = datetime(2026, 12, 8, 23, 0, tzinfo=UTC)
    await session.flush()

    again = await ingest(session, await lookup("MOCK-0002"))
    assert (again.created, again.content_changed) == (False, True)
    await session.refresh(offer)
    assert offer.deleted_at is None


async def test_payloads_that_are_not_strict_json_are_refused(session: AsyncSession) -> None:
    await load_sample(session)
    data = copy.deepcopy((await lookup("MOCK-0002")).payload)
    data["weight_t"] = float("nan")
    with pytest.raises(InvalidResponse, match="strict JSON"):
        await ingest(session, RawOffer.from_payload(data, D0))
