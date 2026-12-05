"""Sign-in, sessions and sign-out of the web app (ARCHITECTURE 24.3; SECURITY T19, T20).

Every failure gets the same answer, whether the account is unknown, locked, deactivated or the
password wrong, and costs the same hashing time. Wrong passwords count; at the limit the account
is locked for a while (technical values from the environment). A sign-in always starts a new
session and ends the one the browser presented (no session fixation). A session ends after
inactivity, after its maximum age, on sign-out and when the account or person is deactivated;
deactivating the account or resetting its password also revokes every open session (WP 2.8).
Audit: WEB_LOGIN, WEB_LOGIN_FAILED (reason only, never the typed name or password),
WEB_USER_LOCKED, WEB_LOGOUT. No IP addresses or device data anywhere (J63).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.audit import service as audit
from dispo_assistent.audit.schemas import ActorType, AuditEventType
from dispo_assistent.core.clock import Clock
from dispo_assistent.core.config import Settings
from dispo_assistent.persons.models import Person
from dispo_assistent.web import passwords
from dispo_assistent.web.models import WebSession, WebUser
from dispo_assistent.web.security import new_token, token_hash

# A page view moves `last_seen_at` only when the last move is this old: fewer writes.
TOUCH_INTERVAL = timedelta(seconds=60)


class FailureReason(StrEnum):
    UNKNOWN_USER = "UNKNOWN_USER"
    LOCKED = "LOCKED"
    INACTIVE = "INACTIVE"
    WRONG_PASSWORD = "WRONG_PASSWORD"  # noqa: S105 - a reason code, not a password


@dataclass(frozen=True)
class SessionLimits:
    idle: timedelta
    max_age: timedelta
    max_failures: int
    lock: timedelta

    @classmethod
    def from_settings(cls, settings: Settings) -> SessionLimits:
        return cls(
            idle=timedelta(minutes=settings.web_session_idle_minutes),
            max_age=timedelta(hours=settings.web_session_max_hours),
            max_failures=settings.web_login_max_failures,
            lock=timedelta(minutes=settings.web_login_lock_minutes),
        )


@dataclass(frozen=True)
class Principal:
    """The signed-in person behind a valid session. `token` is the session id from the cookie;
    it stays in memory for the CSRF tokens of this request and is never stored or logged."""

    person_id: uuid.UUID
    web_user_id: uuid.UUID
    display_name: str
    role: str
    token: str


def normalize_username(username: str) -> str:
    return username.strip().lower()


async def sign_in(
    session: AsyncSession,
    clock: Clock,
    limits: SessionLimits,
    *,
    username: str,
    password: str,
    previous_token: str | None,
) -> str | None:
    """A new session id on success, None on any failure (one answer for all failures)."""
    now = clock.now()
    user = await session.scalar(
        select(WebUser).where(WebUser.username == normalize_username(username)).with_for_update()
    )
    if user is None:
        passwords.spend_verification_time(password)
        await _failed(session, clock, FailureReason.UNKNOWN_USER, person_id=None)
        return None
    if user.locked_until is not None and user.locked_until > now:
        passwords.spend_verification_time(password)
        await _failed(session, clock, FailureReason.LOCKED, person_id=user.person_id)
        return None
    person = await session.get(Person, user.person_id)
    if not user.is_active or person is None or not person.is_active:
        passwords.spend_verification_time(password)
        await _failed(session, clock, FailureReason.INACTIVE, person_id=user.person_id)
        return None
    if not passwords.verify_password(user.password_hash, password):
        user.failed_logins += 1
        await _failed(
            session,
            clock,
            FailureReason.WRONG_PASSWORD,
            person_id=user.person_id,
            failed_logins=user.failed_logins,
        )
        if user.failed_logins >= limits.max_failures:
            user.locked_until = now + limits.lock
            user.failed_logins = 0  # after the lock, the full number of attempts again
            await _event(
                session,
                clock,
                AuditEventType.WEB_USER_LOCKED,
                person_id=user.person_id,
                details={"locked_until": user.locked_until.isoformat()},
            )
        return None
    if passwords.needs_rehash(user.password_hash):
        user.password_hash = passwords.hash_password(password)
    user.failed_logins = 0
    user.locked_until = None
    user.last_login_at = now
    if previous_token is not None:
        await _revoke(session, previous_token, now)
    token = new_token()
    session.add(
        WebSession(
            id_hash=token_hash(token),
            web_user_id=user.id,
            created_at=now,
            last_seen_at=now,
            expires_at=now + limits.max_age,
        )
    )
    await session.flush()
    await _event(session, clock, AuditEventType.WEB_LOGIN, person_id=user.person_id, details={})
    return token


async def resolve(
    session: AsyncSession, clock: Clock, limits: SessionLimits, token: str
) -> Principal | None:
    """The person behind the session id from the cookie, or None. Moves the idle limit of a
    valid session. Without a cookie the caller does not ask (no database needed for that)."""
    now = clock.now()
    row = (
        await session.execute(
            select(WebSession, WebUser, Person)
            .join(WebUser, WebUser.id == WebSession.web_user_id)
            .join(Person, Person.id == WebUser.person_id)
            .where(WebSession.id_hash == token_hash(token))
        )
    ).one_or_none()
    if row is None:
        return None
    web_session, user, person = row
    if not _valid(web_session, now, limits) or not user.is_active or not person.is_active:
        return None
    if now - web_session.last_seen_at >= TOUCH_INTERVAL:
        web_session.last_seen_at = now
    return Principal(
        person_id=person.id,
        web_user_id=user.id,
        display_name=person.display_name,
        role=person.role,
        token=token,
    )


def _valid(web_session: WebSession, now: datetime, limits: SessionLimits) -> bool:
    return (
        web_session.revoked_at is None
        and now < web_session.expires_at
        and now < web_session.last_seen_at + limits.idle
    )


async def sign_out(session: AsyncSession, clock: Clock, principal: Principal) -> None:
    await _revoke(session, principal.token, clock.now())
    await _event(
        session, clock, AuditEventType.WEB_LOGOUT, person_id=principal.person_id, details={}
    )


async def revoke_sessions(session: AsyncSession, web_user_id: uuid.UUID, now: datetime) -> int:
    """End every open session of the account (deactivated, password reset; J83, J84) and return
    how many were open. Ended sessions keep their end time."""
    ended = await session.execute(
        update(WebSession)
        .where(WebSession.web_user_id == web_user_id, WebSession.revoked_at.is_(None))
        .values(revoked_at=now)
        .returning(WebSession.id_hash)
        .execution_options(synchronize_session=False)
    )
    return len(ended.all())


async def _revoke(session: AsyncSession, token: str, now: datetime) -> None:
    web_session = await session.get(WebSession, token_hash(token))
    if web_session is not None and web_session.revoked_at is None:
        web_session.revoked_at = now


async def _failed(
    session: AsyncSession,
    clock: Clock,
    reason: FailureReason,
    *,
    person_id: uuid.UUID | None,
    failed_logins: int | None = None,
) -> None:
    details: dict[str, Any] = {"reason": reason.value}
    if failed_logins is not None:
        details["failed_logins"] = failed_logins
    await _event(
        session, clock, AuditEventType.WEB_LOGIN_FAILED, person_id=person_id, details=details
    )


async def _event(
    session: AsyncSession,
    clock: Clock,
    event_type: AuditEventType,
    *,
    person_id: uuid.UUID | None,
    details: dict[str, Any],
) -> None:
    await audit.record(
        session,
        clock,
        event_type=event_type,
        actor_type=ActorType.WEB,
        actor_id=person_id,
        details=details,
    )
