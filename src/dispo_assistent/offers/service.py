"""Ingest of raw offers: normalise, resolve postal codes to points, store, audit (DATA_MODEL 3.6).

Runs inside the caller's transaction (one per search run and gap, ARCHITECTURE 16). The audit
event names the offer only by its id: no offer content, no public id (DATA_MODEL 3.18).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.audit import service as audit
from dispo_assistent.audit.schemas import ActorType, AuditEventType
from dispo_assistent.core.clock import Clock
from dispo_assistent.core.schemas import GeoPoint, Location, LocationPrecision
from dispo_assistent.exchange.schemas import Provider, RawOffer
from dispo_assistent.geo.repository import PostalCodeHit, resolve_postal_code
from dispo_assistent.offers import repository
from dispo_assistent.offers.normalize import mark_unknown_postal_codes, normalize_offer
from dispo_assistent.offers.schemas import NormalizedOffer


@dataclass(frozen=True)
class IngestResult:
    offer_id: uuid.UUID
    offer: NormalizedOffer
    created: bool
    content_changed: bool
    raw_payload_stored: bool
    pickup_point: GeoPoint | None
    delivery_point: GeoPoint | None
    frozen: bool = False  # an order (J72): content and raw data stayed as they were taken


async def _resolve(session: AsyncSession, location: Location | None) -> PostalCodeHit | None:
    """Point for a full postal code; areas are too coarse for a point (DATA_MODEL 4.1)."""
    if location is None or location.precision is not LocationPrecision.POSTAL_CODE:
        return None
    return await resolve_postal_code(
        session, location.country, location.postal_code, city=location.city
    )


def _point(hit: PostalCodeHit | None) -> GeoPoint | None:
    return GeoPoint(longitude=hit.longitude, latitude=hit.latitude) if hit is not None else None


def _unknown(location: Location | None, hit: PostalCodeHit | None) -> bool:
    return (
        location is not None and location.precision is LocationPrecision.POSTAL_CODE and hit is None
    )


async def ingest_offer(
    session: AsyncSession,
    clock: Clock,
    raw: RawOffer,
    *,
    source: Provider,
    deep_link_hosts: frozenset[str],
    frozen: repository.FrozenCheck | None = None,
) -> IngestResult:
    """Store one raw offer; idempotent for unchanged content (no new raw row, no new audit).

    An offer that `frozen` names (an order, J72) keeps its content and raw data: a later sighting
    with changed content does not overwrite the archive (J58).
    """
    offer = normalize_offer(raw, source=source, deep_link_hosts=deep_link_hosts)
    pickup = await _resolve(session, offer.pickup_location)
    delivery = await _resolve(session, offer.delivery_location)
    offer = mark_unknown_postal_codes(
        offer,
        pickup=_unknown(offer.pickup_location, pickup),
        delivery=_unknown(offer.delivery_location, delivery),
    )
    stored = await repository.upsert_offer(
        session, offer, pickup=pickup, delivery=delivery, frozen=frozen
    )
    raw_stored = not stored.frozen and await repository.store_raw_payload(
        session, stored.offer_id, raw, retention_until=offer.retention_until
    )
    if stored.content_changed:
        await audit.record(
            session,
            clock,
            event_type=AuditEventType.OFFER_SEEN,
            actor_type=ActorType.SYSTEM,
            offer_id=stored.offer_id,
            details={
                "source": source.value,
                "created": stored.created,
                "content_hash": offer.content_hash,
                "data_quality": [flag.value for flag in offer.data_quality],
                "unparseable_fields": list(offer.unparseable_fields),
                "normalizer_version": offer.normalizer_version,
            },
        )
    return IngestResult(
        offer_id=stored.offer_id,
        offer=offer,
        created=stored.created,
        content_changed=stored.content_changed,
        raw_payload_stored=raw_stored,
        pickup_point=_point(pickup),
        delivery_point=_point(delivery),
        frozen=stored.frozen,
    )
