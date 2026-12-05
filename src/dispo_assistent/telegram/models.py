"""Tables notifications and admin_actions (DATA_MODEL 3.11, 3.12); persons and permissions
live in `dispo_assistent.persons` since WP 2.1 (J61)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from dispo_assistent.db.base import Base, enum_check
from dispo_assistent.persons.schemas import AdminAction
from dispo_assistent.telegram.schemas import (
    ActionResult,
    ActionSource,
    NotificationKind,
    NotificationStatus,
)


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        enum_check("kind", NotificationKind),
        enum_check("status", NotificationStatus),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    candidate_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("candidates.id"), index=True
    )
    tour_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("tours.id"), index=True)
    vehicle_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("vehicles.id"), nullable=False)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    topic_id: Mapped[int | None] = mapped_column(BigInteger)
    message_id: Mapped[int | None] = mapped_column(BigInteger)
    reply_to_message_id: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    offer_content_hash: Mapped[str | None] = mapped_column(Text)
    fields_sent: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)


class AdminActionRecord(Base):
    """One received button click, command or web action. References carry no FK so history
    outlives the referenced rows (same reasoning as `audit_events`, I21). `telegram_user_id`
    is set exactly for `source = TELEGRAM`, also for unknown senders; `person_id` whenever the
    acting person is known (J61)."""

    __tablename__ = "admin_actions"
    __table_args__ = (
        UniqueConstraint("callback_id"),
        enum_check("action", AdminAction),
        enum_check("result", ActionResult),
        enum_check("source", ActionSource),
        CheckConstraint(
            "(source = 'TELEGRAM') = (telegram_user_id IS NOT NULL)",
            name="telegram_user_id_matches_source",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    callback_id: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    telegram_user_id: Mapped[int | None] = mapped_column(BigInteger)
    person_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    candidate_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    tour_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    vehicle_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    result: Mapped[str] = mapped_column(Text, nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
