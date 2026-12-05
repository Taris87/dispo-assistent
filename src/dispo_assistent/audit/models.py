"""Table `audit_events`, append-only (DATA_MODEL 3.18, SECURITY 7). References carry no FK so
the trail outlives the rows it refers to; the app role may only INSERT and SELECT."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Index, Text, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from dispo_assistent.audit.schemas import ActorType, AuditEventType
from dispo_assistent.db.base import Base, enum_check


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        enum_check("event_type", AuditEventType),
        enum_check("actor_type", ActorType),
        Index("ix_audit_events_occurred_at", "occurred_at"),
        Index("ix_audit_events_candidate_id", "candidate_id"),
        Index("ix_audit_events_tour_id", "tour_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    actor_type: Mapped[str] = mapped_column(Text, nullable=False)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    vehicle_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    tour_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    gap_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    candidate_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    offer_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    status_before: Mapped[str | None] = mapped_column(Text)
    status_after: Mapped[str | None] = mapped_column(Text)
    reason_codes: Mapped[list[Any] | None] = mapped_column(JSONB)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
