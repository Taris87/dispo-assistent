"""Tables persons and permissions (DATA_MODEL 3.10; until WP 2.1 `telegram_users`, J61)."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from dispo_assistent.db.base import Base, enum_check
from dispo_assistent.persons.schemas import AdminAction, Role


class Person(Base):
    """Someone who acts: over Telegram (`telegram_user_id`), a web account
    (`web_users.person_id`) or both. Every "who acted" field points here."""

    __tablename__ = "persons"
    __table_args__ = (UniqueConstraint("telegram_user_id"), enum_check("role", Role))

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    telegram_user_id: Mapped[int | None] = mapped_column(BigInteger)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deactivated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Permission(Base):
    __tablename__ = "permissions"
    __table_args__ = (enum_check("role", Role), enum_check("action", AdminAction))

    role: Mapped[str] = mapped_column(Text, primary_key=True)
    action: Mapped[str] = mapped_column(Text, primary_key=True)
    allowed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    changed_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("persons.id"))
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
