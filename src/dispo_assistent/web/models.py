"""Tables web_users and web_sessions (DATA_MODEL 3.20; J61, J63)."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from dispo_assistent.db.base import Base


class WebUser(Base):
    """The web account of one person; it acts with the rights of the person's role. The
    password exists only as Argon2 hash (RULES.md rule 14)."""

    __tablename__ = "web_users"
    __table_args__ = (UniqueConstraint("username"), UniqueConstraint("person_id"))

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    username: Mapped[str] = mapped_column(Text, nullable=False)
    person_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("persons.id"), nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    failed_logins: Mapped[int] = mapped_column(Integer, nullable=False)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # NULL: created by the command on the server, not by a person in the web app.
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("persons.id"))
    deactivated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WebSession(Base):
    """A server-side session. Only the hash of the session id is stored; the id itself lives
    only in the cookie. No IP addresses, no device data (J63)."""

    __tablename__ = "web_sessions"

    id_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    web_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("web_users.id"), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
