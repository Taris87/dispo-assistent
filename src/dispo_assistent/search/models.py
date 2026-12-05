"""Table `search_runs` (DATA_MODEL 3.5). Table definition only; the module's logic stays pure."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Integer, Text, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from dispo_assistent.db.base import Base, enum_check
from dispo_assistent.exchange.schemas import Provider
from dispo_assistent.search.schemas import ProfileType, SearchTrigger


class SearchRun(Base):
    __tablename__ = "search_runs"
    __table_args__ = (
        enum_check("trigger", SearchTrigger),
        enum_check("profile_type", ProfileType),
        enum_check("provider", Provider),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    gap_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("gaps.id"), nullable=False, index=True
    )
    trigger: Mapped[str] = mapped_column(Text, nullable=False)
    profile_type: Mapped[str] = mapped_column(Text, nullable=False)
    filter: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    settings_version: Mapped[int] = mapped_column(Integer, nullable=False)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pages: Mapped[int] = mapped_column(Integer, nullable=False)
    offers_found: Mapped[int] = mapped_column(Integer, nullable=False)
    candidates_new: Mapped[int] = mapped_column(Integer, nullable=False)
    notified: Mapped[int] = mapped_column(Integer, nullable=False)
    counts_by_stage: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
