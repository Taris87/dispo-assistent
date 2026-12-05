"""Table `settings` (DATA_MODEL 3.13): one row per key, scope, scope id and version.

The documented primary key (key, scope, scope_id, version) cannot be a PostgreSQL primary key
because scope_id is NULL for GLOBAL rows. A surrogate id plus a unique constraint with
NULLS NOT DISTINCT keeps the same guarantee (OPEN_QUESTIONS I16).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Sequence,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from dispo_assistent.db.base import Base, enum_check
from dispo_assistent.settings.schemas import SettingScope

SETTINGS_VERSION_SEQUENCE = Sequence("settings_version_seq", metadata=Base.metadata)


class Setting(Base):
    __tablename__ = "settings"
    __table_args__ = (
        UniqueConstraint("key", "scope", "scope_id", "version", postgresql_nulls_not_distinct=True),
        CheckConstraint("(scope = 'GLOBAL') = (scope_id IS NULL)", name="scope_id_matches_scope"),
        enum_check("scope", SettingScope),
        Index("ix_settings_lookup", "key", "scope", "scope_id", "version"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    key: Mapped[str] = mapped_column(Text, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    scope_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    value: Mapped[Any] = mapped_column(JSONB, nullable=False)
    version: Mapped[int] = mapped_column(Integer, SETTINGS_VERSION_SEQUENCE, nullable=False)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    changed_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("persons.id"))
    comment: Mapped[str | None] = mapped_column(Text)
