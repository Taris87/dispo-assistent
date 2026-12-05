"""Tables `candidates`, `exclusions` and `rejection_stats` (DATA_MODEL 3.8, 3.9, 3.17). Table
definitions only; the module's logic stays pure."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from dispo_assistent.db.base import Base, enum_check
from dispo_assistent.matching.schemas import (
    CandidateOutcome,
    CandidateStatus,
    ExclusionScope,
    RejectionReason,
    RejectionScope,
)
from dispo_assistent.tours.schemas import GapType


class Candidate(Base):
    __tablename__ = "candidates"
    __table_args__ = (
        UniqueConstraint("offer_id", "gap_id"),
        enum_check("status", CandidateStatus),
        enum_check("outcome", CandidateOutcome),
        Index("ix_candidates_vehicle_id_status", "vehicle_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    offer_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("offers.id"), nullable=False)
    gap_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("gaps.id"), nullable=False, index=True
    )
    vehicle_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("vehicles.id"), nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    outcome: Mapped[str] = mapped_column(Text, nullable=False)
    reason_codes: Mapped[list[Any]] = mapped_column(JSONB, nullable=False)
    corridor_distance_m: Mapped[int | None] = mapped_column(Integer)
    detour_m: Mapped[int | None] = mapped_column(Integer)
    detour_s: Mapped[int | None] = mapped_column(Integer)
    # J47: from the gap start (last unloading place) to the loading place (Migration 0004)
    approach_m: Mapped[int | None] = mapped_column(Integer)
    approach_s: Mapped[int | None] = mapped_column(Integer)  # Migration 0005
    loaded_m: Mapped[int | None] = mapped_column(Integer)
    revenue_per_km_eur: Mapped[Decimal | None] = mapped_column(Numeric(8, 3))
    time_slack_s: Mapped[int | None] = mapped_column(Integer)
    rank_score: Mapped[Decimal | None] = mapped_column(Numeric(6, 4))
    routing_provider: Mapped[str | None] = mapped_column(Text)
    settings_version: Mapped[int] = mapped_column(Integer, nullable=False)
    offer_content_hash: Mapped[str] = mapped_column(Text, nullable=False)
    evaluated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    engine_version: Mapped[str] = mapped_column(Text, nullable=False)


class Exclusion(Base):
    """An offer excluded by the admin for one main tour or for all vehicles (J30, J75). It holds
    as long as its offer: the deletion job removes it with the offer (DATA_MODEL 6, I100)."""

    __tablename__ = "exclusions"
    __table_args__ = (
        enum_check("scope", ExclusionScope),
        CheckConstraint("(scope = 'TOUR') = (tour_id IS NOT NULL)", name="tour_matches_scope"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    offer_public_id_hash: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    tour_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("tours.id"))
    created_by: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("persons.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class RejectionStat(Base):
    """One rejection for the statistics (J78), kept without limit: no offer content, no offer id
    and no candidate id, so it never leads back to an offer (DATA_MODEL 3.17)."""

    __tablename__ = "rejection_stats"
    __table_args__ = (
        enum_check("gap_type", GapType),
        enum_check("reason", RejectionReason),
        enum_check("scope", RejectionScope),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    day: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    vehicle_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("vehicles.id"), nullable=False)
    gap_type: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
