"""Table `route_cache` (DATA_MODEL 3.15, plus `legs` from OPEN_QUESTIONS I45)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from geoalchemy2 import Geometry
from geoalchemy2.elements import WKBElement
from sqlalchemy import Boolean, DateTime, Index, Integer, Text, UniqueConstraint, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from dispo_assistent.db.base import SRID_WGS84, Base


class RouteCache(Base):
    __tablename__ = "route_cache"
    __table_args__ = (
        UniqueConstraint("waypoints_hash", "profile_hash", "provider"),
        Index("ix_route_cache_expires_at", "expires_at"),
        Index("ix_route_cache_line", "line", postgresql_using="gist"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    waypoints_hash: Mapped[str] = mapped_column(Text, nullable=False)
    waypoints: Mapped[list[Any]] = mapped_column(JSONB, nullable=False)
    profile_hash: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    distance_m: Mapped[int | None] = mapped_column(Integer)
    duration_s: Mapped[int | None] = mapped_column(Integer)
    # [{distance_m, duration_s}] per leg; NULL for a cached "no route" (OPEN_QUESTIONS I45)
    legs: Mapped[list[Any] | None] = mapped_column(JSONB)
    line: Mapped[WKBElement | None] = mapped_column(
        Geometry(geometry_type="LINESTRING", srid=SRID_WGS84, spatial_index=False)
    )
    profile_supported: Mapped[bool] = mapped_column(Boolean, nullable=False)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
