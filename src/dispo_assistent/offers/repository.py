"""Database access for offers and raw payloads (DATA_MODEL 3.6, 3.7, 7)."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.core.errors import InvalidResponse
from dispo_assistent.core.ids import new_id
from dispo_assistent.db.base import SRID_WGS84
from dispo_assistent.exchange.schemas import RawOffer
from dispo_assistent.geo.repository import PostalCodeHit
from dispo_assistent.offers.models import Offer, OfferRawPayload
from dispo_assistent.offers.schemas import NormalizedOffer


@dataclass(frozen=True)
class UpsertResult:
    offer_id: uuid.UUID
    created: bool
    content_changed: bool
    frozen: bool = False  # an order: the content stayed as it was taken (J72)


# Whether the offer with this id is frozen; the worker knows the orders (J58, J72).
FrozenCheck = Callable[[AsyncSession, uuid.UUID], Awaitable[bool]]


def payload_hash(payload: dict[str, Any]) -> str:
    """SHA-256 of the payload as canonical, strict JSON (no NaN or Infinity)."""
    try:
        canonical = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
    except ValueError as error:
        raise InvalidResponse("the offer payload is not strict JSON") from error
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _point(hit: PostalCodeHit | None) -> Any:
    if hit is None:
        return None
    return func.ST_SetSRID(func.ST_MakePoint(hit.longitude, hit.latitude), SRID_WGS84)


def _content_columns(
    offer: NormalizedOffer, pickup: PostalCodeHit | None, delivery: PostalCodeHit | None
) -> dict[str, Any]:
    """Every column that the source may change; identity and first sighting stay as they are."""
    return {
        "public_id": offer.public_id,
        "deep_link": offer.deep_link,
        "content_hash": offer.content_hash,
        "pickup_location": (
            offer.pickup_location.model_dump(mode="json") if offer.pickup_location else None
        ),
        "delivery_location": (
            offer.delivery_location.model_dump(mode="json") if offer.delivery_location else None
        ),
        "pickup_point": _point(pickup),
        "delivery_point": _point(delivery),
        "pickup_window_start": offer.pickup_window_start,
        "pickup_window_end": offer.pickup_window_end,
        "delivery_window_start": offer.delivery_window_start,
        "delivery_window_end": offer.delivery_window_end,
        "weight_kg": offer.weight_kg,
        "loading_meters": offer.loading_meters,
        "length_cm": offer.length_cm,
        "width_cm": offer.width_cm,
        "height_cm": offer.height_cm,
        "pallets": offer.pallets,
        "pieces": offer.pieces,
        "required_body_types": list(offer.required_body_types),
        "required_equipment": list(offer.required_equipment),
        "dangerous_goods": offer.dangerous_goods,
        "price_amount": offer.price_amount,
        "price_currency": offer.price_currency,
        "provider_company_ref": offer.provider_company_ref,
        "free_text": offer.free_text,
        "data_quality": [flag.value for flag in offer.data_quality],
        "retention_until": offer.retention_until,
        "deleted_at": None,
        "normalizer_version": offer.normalizer_version,
    }


async def upsert_offer(
    session: AsyncSession,
    offer: NormalizedOffer,
    *,
    pickup: PostalCodeHit | None,
    delivery: PostalCodeHit | None,
    frozen: FrozenCheck | None = None,
) -> UpsertResult:
    """Insert the offer or refresh its content; safe against a concurrent insert of the same offer.

    The content counts as changed when the content hash differs or the content had already been
    deleted (an offer seen again after its loading day). A frozen offer (an order, J72: `frozen`
    says so for its id) keeps the content it had when it was taken; only `last_seen_at` moves.
    """
    columns = _content_columns(offer, pickup, delivery)
    inserted = await session.scalar(
        insert(Offer)
        .values(
            id=new_id(),
            source=offer.source.value,
            public_id_hash=offer.public_id_hash,
            first_seen_at=offer.fetched_at,
            last_seen_at=offer.fetched_at,
            **columns,
        )
        .on_conflict_do_nothing(index_elements=[Offer.source, Offer.public_id_hash])
        .returning(Offer.id)
    )
    if inserted is not None:
        return UpsertResult(offer_id=inserted, created=True, content_changed=True)

    existing = await session.scalar(
        select(Offer)
        .where(Offer.source == offer.source.value, Offer.public_id_hash == offer.public_id_hash)
        .with_for_update()
    )
    if existing is None:  # pragma: no cover - the conflict above guarantees the row
        raise RuntimeError("offer vanished between insert and select")
    if frozen is not None and await frozen(session, existing.id):
        existing.last_seen_at = max(existing.last_seen_at, offer.fetched_at)
        await session.flush()
        return UpsertResult(offer_id=existing.id, created=False, content_changed=False, frozen=True)
    changed = existing.content_hash != offer.content_hash or existing.deleted_at is not None
    for name, value in columns.items():
        setattr(existing, name, value)
    existing.last_seen_at = max(existing.last_seen_at, offer.fetched_at)
    await session.flush()
    return UpsertResult(offer_id=existing.id, created=False, content_changed=changed)


async def store_raw_payload(
    session: AsyncSession, offer_id: uuid.UUID, raw: RawOffer, *, retention_until: datetime
) -> bool:
    """Keep the unchanged payload once per distinct content; returns whether a row was added."""
    digest = payload_hash(raw.payload)
    known = await session.scalar(
        select(OfferRawPayload.id)
        .where(OfferRawPayload.offer_id == offer_id, OfferRawPayload.payload_hash == digest)
        .limit(1)
    )
    if known is not None:
        return False
    session.add(
        OfferRawPayload(
            id=new_id(),
            offer_id=offer_id,
            fetched_at=raw.fetched_at,
            payload=raw.payload,
            payload_hash=digest,
            retention_until=retention_until,
        )
    )
    await session.flush()
    return True
