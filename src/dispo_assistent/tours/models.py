"""Tables `tours`, `tour_stops`, `gaps` (DATA_MODEL 3.2 to 3.4). Table definitions only: the
domain logic of this module stays pure and never touches a session."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from geoalchemy2 import Geometry
from geoalchemy2.elements import WKBElement
from sqlalchemy import (
    BigInteger,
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
from dispo_assistent.tours.schemas import (
    GapStatus,
    GapType,
    ReturnChoice,
    StartChoice,
    StopOrigin,
    StopType,
    TourSource,
    TourStatus,
)


class Tour(Base):
    __tablename__ = "tours"
    __table_args__ = (
        enum_check("status", TourStatus),
        enum_check("source", TourSource),
        enum_check("return_choice", ReturnChoice),
        Index("ix_tours_next_search_at", "next_search_at"),
        Index("ix_tours_route_line", "route_line", postgresql_using="gist"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    vehicle_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("vehicles.id"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    source_ref: Mapped[str | None] = mapped_column(Text)
    route_line: Mapped[WKBElement | None] = mapped_column(
        Geometry(geometry_type="LINESTRING", srid=SRID_WGS84, spatial_index=False)
    )
    route_provider: Mapped[str | None] = mapped_column(Text)
    route_computed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    gap_types: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    # J43: how the way back is planned; NULL = not chosen yet, searched like KOMPLETT.
    return_choice: Mapped[str | None] = mapped_column(Text)
    search_interval_min: Mapped[int | None] = mapped_column(Integer)
    next_search_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    telegram_message_id: Mapped[int | None] = mapped_column(BigInteger)
    created_by: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("persons.id"), nullable=False)
    confirmed_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("persons.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TourStop(Base):
    __tablename__ = "tour_stops"
    __table_args__ = (
        UniqueConstraint("tour_id", "sequence"),
        enum_check("stop_type", StopType),
        enum_check("origin", StopOrigin),
        Index("ix_tour_stops_point", "point", postgresql_using="gist"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    tour_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("tours.id"), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    stop_type: Mapped[str] = mapped_column(Text, nullable=False)
    origin: Mapped[str] = mapped_column(Text, nullable=False)
    candidate_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("candidates.id", use_alter=True)
    )
    location: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    point: Mapped[WKBElement | None] = mapped_column(
        Geometry(geometry_type="POINT", srid=SRID_WGS84, spatial_index=False)
    )
    window_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    window_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    load_change_kg: Mapped[int | None] = mapped_column(Integer)
    load_change_ldm: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    load_change_pallets: Mapped[int | None] = mapped_column(Integer)


class Gap(Base):
    __tablename__ = "gaps"
    __table_args__ = (
        enum_check("gap_type", GapType),
        enum_check("status", GapStatus),
        enum_check("start_choice", StartChoice),
        Index("ix_gaps_start_point", "start_point", postgresql_using="gist"),
        Index("ix_gaps_end_point", "end_point", postgresql_using="gist"),
        Index("ix_gaps_line", "line", postgresql_using="gist"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    tour_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("tours.id"), index=True)
    vehicle_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("vehicles.id"), nullable=False, index=True
    )
    gap_type: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    start_location: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    end_location: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    start_point: Mapped[WKBElement] = mapped_column(
        Geometry(geometry_type="POINT", srid=SRID_WGS84, spatial_index=False), nullable=False
    )
    end_point: Mapped[WKBElement] = mapped_column(
        Geometry(geometry_type="POINT", srid=SRID_WGS84, spatial_index=False), nullable=False
    )
    line: Mapped[WKBElement | None] = mapped_column(
        Geometry(geometry_type="LINESTRING", srid=SRID_WGS84, spatial_index=False)
    )
    earliest_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    latest_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    free_kg: Mapped[int | None] = mapped_column(Integer)
    free_ldm: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    start_choice: Mapped[str | None] = mapped_column(Text)
    requested_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("persons.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # J43: the admin stopped the search for this gap until its end point; NULL = searching.
    search_stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    search_stopped_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("persons.id"))
