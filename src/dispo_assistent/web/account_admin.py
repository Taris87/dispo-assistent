"""Use cases behind the accounts on the settings page (WP 2.8; ARCHITECTURE 24.3; DATA_MODEL
3.20; SECURITY 4.12; J83 to J85).

Order like every action of the web app (worker.web_actions): the right of the person, server
side; then the target's state; then the input; then the change with its audit event and an
`admin_actions` row with source WEB in one transaction (rule 8).

- Create (KONTO_ANLEGEN): for a new person, which becomes ADMIN (J52), or for an active admin
  without account, chosen directly or by Telegram id; the Telegram id is optional (J61).
- Deactivate (KONTO_DEAKTIVIEREN): never the own account and never the last active admin
  account (J84); every open session ends at once. The person stays as it is.
- Reset the password (PASSWORT_ZURUECKSETZEN): the admin types a new one twice (J83); every
  session of the account ends and a lock is lifted. Only for active accounts.
- Reactivate (KONTO_ANLEGEN): only with a new password (J85); audit USER_ADDED, "reactivated".

Passwords exist only as Argon2 hash and never reach the audit, `admin_actions` or the log
(RULES.md rule 14). The accounts sit in the web layer, so their use cases live here and use
the rights and audit helpers of the worker.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.audit import service as audit
from dispo_assistent.audit.schemas import ActorType, AuditEventType
from dispo_assistent.core.clock import Clock
from dispo_assistent.persons.models import Person
from dispo_assistent.persons.schemas import AdminAction, Role
from dispo_assistent.telegram.schemas import ActionResult
from dispo_assistent.web import passwords
from dispo_assistent.web.accounts import AccountError, create_account
from dispo_assistent.web.auth import normalize_username, revoke_sessions
from dispo_assistent.web.models import WebSession, WebUser
from dispo_assistent.worker.web_actions import Outcome, allowed, record_action, refuse_state

# Why a target's state refuses the action (`admin_actions.payload.status`).
OWN_ACCOUNT = "EIGENES_KONTO"
LAST_ADMIN = "LETZTES_ADMIN_KONTO"
INACTIVE = "DEAKTIVIERT"
ACTIVE = "AKTIV"
PERSON_INACTIVE = "PERSON_INAKTIV"

MAX_USERNAME = 64
MAX_DISPLAY_NAME = 100
MISMATCH = "Die Passwörter stimmen nicht überein."
NO_PERSON = "Diese Person kann kein Konto bekommen: Sie gibt es nicht, sie ist nicht aktiv, hat schon ein Konto oder ist kein Admin."  # noqa: E501
TELEGRAM_TAKEN = "Zu dieser Telegram-ID gehört eine Person, die kein Konto bekommen kann (kein aktiver Admin oder schon ein Konto)."  # noqa: E501


@dataclass(frozen=True)
class NewAccount:
    username: str
    password: str
    password_repeat: str
    display_name: str = ""
    person_id: uuid.UUID | None = None  # an existing admin without account
    telegram_user_id: int | None = None


@dataclass(frozen=True)
class AccountResult:
    outcome: Outcome
    web_user_id: uuid.UUID | None = None
    username: str | None = None
    errors: Mapping[str, str] = field(default_factory=dict)
    reason: str | None = None  # INVALID_STATE: OWN_ACCOUNT, LAST_ADMIN, INACTIVE, ...
    sessions_ended: int = 0


@dataclass(frozen=True)
class AccountRow:
    id: uuid.UUID
    username: str
    display_name: str
    role: str
    is_active: bool
    is_self: bool
    has_telegram: bool
    locked_until: datetime | None
    last_seen: datetime | None  # newest activity of any session, else None


def _password_errors(password: str, repeat: str) -> dict[str, str]:
    problem = passwords.password_problem(password)
    if problem is not None:
        return {"password": problem}
    if password != repeat:
        return {"password_repeat": MISMATCH}
    return {}


async def _can_get_account(session: AsyncSession, person: Person | None) -> bool:
    if person is None or not person.is_active or person.role != Role.ADMIN.value:
        return False
    return await session.scalar(select(WebUser.id).where(WebUser.person_id == person.id)) is None


async def _input_errors(session: AsyncSession, data: NewAccount) -> dict[str, str]:
    errors: dict[str, str] = {}
    name = normalize_username(data.username)
    if not name:
        errors["username"] = "Der Benutzername darf nicht leer sein."
    elif len(name) > MAX_USERNAME:
        errors["username"] = f"Der Benutzername darf höchstens {MAX_USERNAME} Zeichen haben."
    elif await session.scalar(select(WebUser.id).where(WebUser.username == name)) is not None:
        errors["username"] = f"Den Benutzernamen „{name}“ gibt es schon."
    errors.update(_password_errors(data.password, data.password_repeat))
    if data.person_id is not None:
        if not await _can_get_account(session, await session.get(Person, data.person_id)):
            errors["person"] = NO_PERSON
        return errors
    if data.telegram_user_id is not None:
        known = await session.scalar(
            select(Person).where(Person.telegram_user_id == data.telegram_user_id)
        )
        if known is not None:
            if not await _can_get_account(session, known):
                errors["telegram_user_id"] = TELEGRAM_TAKEN
            return errors
    display_name = data.display_name.strip()
    if not display_name:
        errors["display_name"] = "Für eine neue Person fehlt der Anzeigename."
    elif len(display_name) > MAX_DISPLAY_NAME:
        errors["display_name"] = f"Der Anzeigename darf höchstens {MAX_DISPLAY_NAME} Zeichen haben."
    return errors


async def create(
    session: AsyncSession,
    clock: Clock,
    actor_id: uuid.UUID,
    data: NewAccount,
    errors: Mapping[str, str],
) -> AccountResult:
    """Create an account (`errors`: what the form itself could not read, e.g. the Telegram id)."""
    action = AdminAction.KONTO_ANLEGEN
    if not await allowed(session, clock, actor_id, action):
        return AccountResult(Outcome.DENIED)
    problems = {**await _input_errors(session, data), **errors}
    if problems:
        return AccountResult(Outcome.INVALID, errors=problems)
    try:
        user = await create_account(
            session,
            clock,
            username=data.username,
            password=data.password,
            display_name=data.display_name,
            role=Role.ADMIN,
            telegram_user_id=data.telegram_user_id,
            created_by=actor_id,
            person_id=data.person_id,
        )
    except AccountError as error:  # pragma: no cover - checked above; a race at most
        return AccountResult(Outcome.INVALID, errors={"username": str(error)})
    await record_action(
        session,
        clock,
        actor_id,
        action,
        ActionResult.APPLIED,
        payload={"web_user_id": str(user.id), "person_id": str(user.person_id)},
    )
    return AccountResult(Outcome.SAVED, web_user_id=user.id, username=user.username)


async def _locked_account(session: AsyncSession, web_user_id: uuid.UUID) -> WebUser | None:
    return await session.scalar(select(WebUser).where(WebUser.id == web_user_id).with_for_update())


async def _refuse(
    session: AsyncSession,
    clock: Clock,
    actor_id: uuid.UUID,
    action: AdminAction,
    reason: str,
) -> AccountResult:
    await refuse_state(session, clock, actor_id, action, status=reason)
    return AccountResult(Outcome.INVALID_STATE, reason=reason)


async def _other_active_admins(session: AsyncSession, web_user_id: uuid.UUID) -> int:
    count = await session.scalar(
        select(func.count())
        .select_from(WebUser)
        .join(Person, Person.id == WebUser.person_id)
        .where(
            WebUser.id != web_user_id,
            WebUser.is_active.is_(True),
            Person.is_active.is_(True),
            Person.role == Role.ADMIN.value,
        )
    )
    return int(count or 0)


async def deactivate(
    session: AsyncSession,
    clock: Clock,
    actor_id: uuid.UUID,
    actor_account_id: uuid.UUID,
    web_user_id: uuid.UUID,
) -> AccountResult:
    """Deactivate the account; every open session ends (J84)."""
    action = AdminAction.KONTO_DEAKTIVIEREN
    if not await allowed(session, clock, actor_id, action):
        return AccountResult(Outcome.DENIED)
    # All active accounts in the order of their ids: two admins who deactivate each other at
    # the same moment wait for each other, so one active admin account always stays.
    await session.execute(
        select(WebUser.id).where(WebUser.is_active.is_(True)).order_by(WebUser.id).with_for_update()
    )
    user = await _locked_account(session, web_user_id)
    if user is None:
        return AccountResult(Outcome.NOT_FOUND)
    if user.id == actor_account_id:
        return await _refuse(session, clock, actor_id, action, OWN_ACCOUNT)
    if not user.is_active:
        return await _refuse(session, clock, actor_id, action, INACTIVE)
    person = await session.get(Person, user.person_id)
    is_admin = person is not None and person.is_active and person.role == Role.ADMIN.value
    if is_admin and await _other_active_admins(session, user.id) == 0:
        return await _refuse(session, clock, actor_id, action, LAST_ADMIN)
    now = clock.now()
    user.is_active = False
    user.deactivated_at = now
    ended = await revoke_sessions(session, user.id, now)
    await session.flush()
    await audit.record(
        session,
        clock,
        event_type=AuditEventType.USER_DEACTIVATED,
        actor_type=ActorType.WEB,
        actor_id=actor_id,
        details={
            "web_user_id": str(user.id),
            "person_id": str(user.person_id),
            "sessions_ended": ended,
        },
    )
    await record_action(
        session,
        clock,
        actor_id,
        action,
        ActionResult.APPLIED,
        payload={"web_user_id": str(user.id)},
    )
    return AccountResult(
        Outcome.SAVED, web_user_id=user.id, username=user.username, sessions_ended=ended
    )


def _new_password(user: WebUser, password: str) -> None:
    user.password_hash = passwords.hash_password(password)
    user.failed_logins = 0
    user.locked_until = None


async def reset_password(
    session: AsyncSession,
    clock: Clock,
    actor_id: uuid.UUID,
    web_user_id: uuid.UUID,
    password: str,
    password_repeat: str,
) -> AccountResult:
    """Give an active account the password the admin typed (J83); its sessions end."""
    action = AdminAction.PASSWORT_ZURUECKSETZEN
    if not await allowed(session, clock, actor_id, action):
        return AccountResult(Outcome.DENIED)
    user = await _locked_account(session, web_user_id)
    if user is None:
        return AccountResult(Outcome.NOT_FOUND)
    if not user.is_active:
        return await _refuse(session, clock, actor_id, action, INACTIVE)
    problems = _password_errors(password, password_repeat)
    if problems:
        return AccountResult(Outcome.INVALID, web_user_id=user.id, errors=problems)
    _new_password(user, password)
    ended = await revoke_sessions(session, user.id, clock.now())
    await session.flush()
    await audit.record(
        session,
        clock,
        event_type=AuditEventType.ACTION_APPLIED,
        actor_type=ActorType.WEB,
        actor_id=actor_id,
        details={
            "action": action.value,
            "source": "WEB",
            "web_user_id": str(user.id),
            "sessions_ended": ended,
        },
    )
    await record_action(
        session,
        clock,
        actor_id,
        action,
        ActionResult.APPLIED,
        payload={"web_user_id": str(user.id)},
    )
    return AccountResult(
        Outcome.SAVED, web_user_id=user.id, username=user.username, sessions_ended=ended
    )


async def reactivate(
    session: AsyncSession,
    clock: Clock,
    actor_id: uuid.UUID,
    web_user_id: uuid.UUID,
    password: str,
    password_repeat: str,
) -> AccountResult:
    """Activate a deactivated account again, only with a new password (J85)."""
    action = AdminAction.KONTO_ANLEGEN
    if not await allowed(session, clock, actor_id, action):
        return AccountResult(Outcome.DENIED)
    user = await _locked_account(session, web_user_id)
    if user is None:
        return AccountResult(Outcome.NOT_FOUND)
    if user.is_active:
        return await _refuse(session, clock, actor_id, action, ACTIVE)
    person = await session.get(Person, user.person_id)
    if person is None or not person.is_active:
        return await _refuse(session, clock, actor_id, action, PERSON_INACTIVE)
    problems = _password_errors(password, password_repeat)
    if problems:
        return AccountResult(Outcome.INVALID, web_user_id=user.id, errors=problems)
    _new_password(user, password)
    user.is_active = True
    user.deactivated_at = None
    await session.flush()
    await audit.record(
        session,
        clock,
        event_type=AuditEventType.USER_ADDED,
        actor_type=ActorType.WEB,
        actor_id=actor_id,
        details={
            "web_user_id": str(user.id),
            "person_id": str(user.person_id),
            "role": person.role,
            "reactivated": True,
        },
    )
    await record_action(
        session,
        clock,
        actor_id,
        action,
        ActionResult.APPLIED,
        payload={"web_user_id": str(user.id), "reactivated": True},
    )
    return AccountResult(Outcome.SAVED, web_user_id=user.id, username=user.username)


# --- reading for the page ------------------------------------------------------------------------


async def list_accounts(session: AsyncSession, own_account_id: uuid.UUID) -> list[AccountRow]:
    """Every account: the active ones first, each by username; the own one marked."""
    last_seen = (
        select(WebSession.web_user_id, func.max(WebSession.last_seen_at).label("seen"))
        .group_by(WebSession.web_user_id)
        .subquery()
    )
    rows = (
        await session.execute(
            select(WebUser, Person, last_seen.c.seen)
            .join(Person, Person.id == WebUser.person_id)
            .outerjoin(last_seen, last_seen.c.web_user_id == WebUser.id)
            .order_by(WebUser.is_active.desc(), WebUser.username)
        )
    ).all()
    result: list[AccountRow] = []
    for row in rows:
        user: WebUser = row.WebUser
        person: Person = row.Person
        result.append(
            AccountRow(
                id=user.id,
                username=user.username,
                display_name=person.display_name,
                role=person.role,
                is_active=user.is_active,
                is_self=user.id == own_account_id,
                has_telegram=person.telegram_user_id is not None,
                locked_until=user.locked_until,
                last_seen=row.seen,
            )
        )
    return result


async def persons_without_account(session: AsyncSession) -> list[Person]:
    """Active admins without account, e.g. from Telegram in stage 1 (J61), by name."""
    has_account = select(WebUser.person_id)
    return list(
        (
            await session.scalars(
                select(Person)
                .where(
                    Person.is_active.is_(True),
                    Person.role == Role.ADMIN.value,
                    Person.id.not_in(has_account),
                )
                .order_by(Person.display_name, Person.id)
            )
        ).all()
    )
