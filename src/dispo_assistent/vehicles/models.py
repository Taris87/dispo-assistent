"""Table `vehicles` (DATA_MODEL 3.1)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from geoalchemy2 import Geometry
from geoalchemy2.elements import WKBElement
from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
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
from dispo_assistent.vehicles.schemas import BodyType, VehicleClass


class Vehicle(Base):
    __tablename__ = "vehicles"
    __table_args__ = (
        UniqueConstraint("plate"),
        enum_check("vehicle_class", VehicleClass),
        enum_check("body_type", BodyType),
        Index("ix_vehicles_home_point", "home_point", postgresql_using="gist"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    plate: Mapped[str] = mapped_column(Text, nullable=False)
    label: Mapped[str | None] = mapped_column(Text)
    vehicle_class: Mapped[str] = mapped_column(Text, nullable=False)
    body_type: Mapped[str | None] = mapped_column(Text)
    tzgm_kg: Mapped[int | None] = mapped_column(Integer)
    zgg_kg: Mapped[int | None] = mapped_column(Integer)
    curb_weight_kg: Mapped[int | None] = mapped_column(Integer)
    payload_kg: Mapped[int | None] = mapped_column(Integer)
    cargo_length_cm: Mapped[int | None] = mapped_column(Integer)
    cargo_width_cm: Mapped[int | None] = mapped_column(Integer)
    cargo_height_cm: Mapped[int | None] = mapped_column(Integer)
    loading_meters: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    pallet_capacity_euro: Mapped[int | None] = mapped_column(Integer)
    has_tail_lift: Mapped[bool | None] = mapped_column(Boolean)
    tail_lift_capacity_kg: Mapped[int | None] = mapped_column(Integer)
    side_loading: Mapped[bool | None] = mapped_column(Boolean)
    has_loading_crane: Mapped[bool | None] = mapped_column(Boolean)
    adr_equipped: Mapped[bool | None] = mapped_column(Boolean)
    equipment: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    home_location: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    home_point: Mapped[WKBElement | None] = mapped_column(
        Geometry(geometry_type="POINT", srid=SRID_WGS84, spatial_index=False)
    )
    countries: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    working_days: Mapped[list[int] | None] = mapped_column(ARRAY(Integer))
    telegram_topic_id: Mapped[int | None] = mapped_column(BigInteger)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    data_sources: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
