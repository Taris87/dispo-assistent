"""Tables `offers` and `offer_raw_payloads` (DATA_MODEL 3.6, 3.7)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from geoalchemy2 import Geometry
from geoalchemy2.elements import WKBElement
from sqlalchemy import (
    CHAR,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from dispo_assistent.db.base import SRID_WGS84, Base, enum_check
from dispo_assistent.exchange.schemas import Provider


class Offer(Base):
    __tablename__ = "offers"
    __table_args__ = (
        UniqueConstraint("source", "public_id_hash"),
        enum_check("source", Provider),
        Index("ix_offers_retention_until", "retention_until"),
        Index("ix_offers_pickup_point", "pickup_point", postgresql_using="gist"),
        Index("ix_offers_delivery_point", "delivery_point", postgresql_using="gist"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    public_id: Mapped[str | None] = mapped_column(Text)
    public_id_hash: Mapped[str] = mapped_column(Text, nullable=False)
    deep_link: Mapped[str | None] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(Text, nullable=False)
    pickup_location: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    delivery_location: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    pickup_point: Mapped[WKBElement | None] = mapped_column(
        Geometry(geometry_type="POINT", srid=SRID_WGS84, spatial_index=False)
    )
    delivery_point: Mapped[WKBElement | None] = mapped_column(
        Geometry(geometry_type="POINT", srid=SRID_WGS84, spatial_index=False)
    )
    pickup_window_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pickup_window_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivery_window_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivery_window_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    weight_kg: Mapped[int | None] = mapped_column(Integer)
    loading_meters: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    length_cm: Mapped[int | None] = mapped_column(Integer)
    width_cm: Mapped[int | None] = mapped_column(Integer)
    height_cm: Mapped[int | None] = mapped_column(Integer)
    pallets: Mapped[int | None] = mapped_column(Integer)
    pieces: Mapped[int | None] = mapped_column(Integer)
    required_body_types: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    required_equipment: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    dangerous_goods: Mapped[bool | None] = mapped_column(Boolean)
    price_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    price_currency: Mapped[str | None] = mapped_column(CHAR(3))
    provider_company_ref: Mapped[str | None] = mapped_column(Text)
    free_text: Mapped[str | None] = mapped_column(Text)
    data_quality: Mapped[list[Any]] = mapped_column(JSONB, nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    retention_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    normalizer_version: Mapped[str] = mapped_column(Text, nullable=False)


class OfferRawPayload(Base):
    __tablename__ = "offer_raw_payloads"
    __table_args__ = (Index("ix_offer_raw_payloads_retention_until", "retention_until"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    offer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("offers.id"), nullable=False, index=True
    )
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    payload_hash: Mapped[str] = mapped_column(Text, nullable=False)
    retention_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
