"""Account administration as use cases (WP 2.8): create, deactivate, reset the password and
reactivate, each with the right of the person, `admin_actions` and audit; the password never in
plain text (RULES.md rule 14; J83, J84, J85)."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from dispo_assistent.audit.models import AuditEvent
from dispo_assistent.bootstrap import bootstrap
from dispo_assistent.core.clock import FixedClock
from dispo_assistent.core.ids import new_id
from dispo_assistent.db.session import session_factory
from dispo_assistent.persons.models import Permission, Person
from dispo_assistent.persons.schemas import Role
from dispo_assistent.telegram.models import AdminActionRecord
from dispo_assistent.web import account_admin as accounts
from dispo_assistent.web import auth
from dispo_assistent.web.account_admin import NewAccount
from dispo_assistent.web.accounts import create_account
from dispo_assistent.web.auth import SessionLimits
from dispo_assistent.web.models import WebSession, WebUser
from dispo_assistent.worker.web_actions import Outcome

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
PASSWORD = "richtig-langes-Passwort-1"
NEW_PASSWORD = "neues-langes-Passwort-2"  # gitleaks:allow - invented test value
LIMITS = SessionLimits(
    idle=timedelta(minutes=60),
    max_age=timedelta(hours=12),
    max_failures=5,
    lock=timedelta(minutes=15),
)


@dataclass
class World:
    sessions: async_sessionmaker[AsyncSession]
    clock: FixedClock
    admin: WebUser  # signs in, acts
    second: WebUser  # another admin
    member: WebUser  # an account without rights (role MITGLIED)


@pytest.fixture
async def world(committed_engine: AsyncEngine) -> AsyncIterator[World]:
    clock = FixedClock(datetime(2026, 12, 4, 15, 0, tzinfo=UTC))
    sessions = session_factory(committed_engine)
    async with sessions() as session, session.begin():
        await bootstrap(session, clock=clock, defaults_path=ROOT / "config" / "defaults.yaml")
        made = [
            await create_account(
                session,
                clock,
                username=name,
                password=PASSWORD,
                display_name=f"TEST {name}",
                role=role,
            )
            for name, role in (
                ("admin", Role.ADMIN),
                ("zweit", Role.ADMIN),
                ("mitglied", Role.MITGLIED),
            )
        ]
    yield World(sessions, clock, *made)


async def _sign_in(world: World, username: str, password: str = PASSWORD) -> str | None:
    async with world.sessions() as session, session.begin():
        return await auth.sign_in(
            session,
            world.clock,
            LIMITS,
            username=username,
            password=password,
            previous_token=None,
        )


async def _actions(world: World) -> list[AdminActionRecord]:
    async with world.sessions() as session:
        return list(
            (
                await session.scalars(
                    select(AdminActionRecord).order_by(
                        AdminActionRecord.received_at, AdminActionRecord.id
                    )
                )
            ).all()
        )


async def _events(world: World, event_type: str) -> list[AuditEvent]:
    async with world.sessions() as session:
        return list(
            (
                await session.scalars(
                    select(AuditEvent)
                    .where(AuditEvent.event_type == event_type)
                    .order_by(AuditEvent.occurred_at, AuditEvent.id)
                )
            ).all()
        )


async def _user(world: World, user_id: uuid.UUID) -> WebUser:
    async with world.sessions() as session:
        user = await session.get(WebUser, user_id)
        assert user is not None
        return user


async def _run(world: World, call: Any, *args: Any, **kwargs: Any) -> accounts.AccountResult:
    async with world.sessions() as session, session.begin():
        result: accounts.AccountResult = await call(session, world.clock, *args, **kwargs)
        return result


def _everything(text_parts: list[str]) -> str:
    return " ".join(text_parts)


async def _no_password_anywhere(world: World, *secrets: str) -> None:
    async with world.sessions() as session:
        stored = [str(e.details) for e in (await session.scalars(select(AuditEvent))).all()]
        stored += [str(a.payload) for a in (await session.scalars(select(AdminActionRecord))).all()]
    for secret in secrets:
        assert secret not in _everything(stored)


# --- create --------------------------------------------------------------------------------


async def test_an_admin_creates_an_account_for_a_new_person(world: World) -> None:
    result = await _run(
        world,
        accounts.create,
        world.admin.person_id,
        NewAccount(
            username="Disposition",
            password=NEW_PASSWORD,
            password_repeat=NEW_PASSWORD,
            display_name="TEST Disposition",
            telegram_user_id=100000777,
        ),
        {},
    )
    assert result.outcome is Outcome.SAVED
    assert result.username == "disposition"
    assert result.web_user_id is not None
    user = await _user(world, result.web_user_id)
    assert user.created_by == world.admin.person_id
    async with world.sessions() as session:
        person = await session.get(Person, user.person_id)
    assert person is not None
    assert (person.role, person.telegram_user_id) == ("ADMIN", 100000777)
    (added,) = [e for e in await _events(world, "USER_ADDED") if e.actor_type == "WEB"]
    assert added.actor_id == world.admin.person_id
    (action,) = await _actions(world)
    assert (action.action, action.result, action.source) == ("KONTO_ANLEGEN", "APPLIED", "WEB")
    assert action.payload == {"web_user_id": str(user.id), "person_id": str(person.id)}
    assert await _sign_in(world, "disposition", NEW_PASSWORD) is not None
    await _no_password_anywhere(world, NEW_PASSWORD)


async def test_an_account_for_an_existing_admin_without_account(world: World) -> None:
    async with world.sessions() as session, session.begin():
        person = Person(
            id=new_id(),
            telegram_user_id=100000888,
            display_name="TEST Telegram-Admin",
            role="ADMIN",
            is_active=True,
            created_at=world.clock.now(),
        )
        session.add(person)
    async with world.sessions() as session:
        offered = await accounts.persons_without_account(session)
    assert [p.id for p in offered] == [person.id]

    result = await _run(
        world,
        accounts.create,
        world.admin.person_id,
        NewAccount(
            username="telegram-admin",
            password=NEW_PASSWORD,
            password_repeat=NEW_PASSWORD,
            person_id=person.id,
        ),
        {},
    )
    assert result.outcome is Outcome.SAVED
    assert result.web_user_id is not None
    assert (await _user(world, result.web_user_id)).person_id == person.id


@pytest.mark.parametrize(
    ("changes", "errors"),
    [
        ({"username": "  "}, {"username": "Der Benutzername darf nicht leer sein."}),
        ({"username": "x" * 65}, {"username": "Der Benutzername darf höchstens 64 Zeichen haben."}),
        ({"username": "ZWEIT"}, {"username": "Den Benutzernamen „zweit“ gibt es schon."}),
        (
            {"password": "kurz", "password_repeat": "kurz"},
            {"password": "Das Passwort braucht mindestens 12 Zeichen."},
        ),
        (
            {"password_repeat": "anders-als-oben-1"},
            {"password_repeat": "Die Passwörter stimmen nicht überein."},
        ),
        ({"display_name": " "}, {"display_name": "Für eine neue Person fehlt der Anzeigename."}),
        (
            {"display_name": "x" * 101},
            {"display_name": "Der Anzeigename darf höchstens 100 Zeichen haben."},
        ),
    ],
)
async def test_wrong_input_creates_nothing(
    world: World, changes: dict[str, Any], errors: dict[str, str]
) -> None:
    values: dict[str, Any] = {
        "username": "neu",
        "password": NEW_PASSWORD,
        "password_repeat": NEW_PASSWORD,
        "display_name": "TEST Neu",
    }
    values.update(changes)
    result = await _run(world, accounts.create, world.admin.person_id, NewAccount(**values), {})
    assert result.outcome is Outcome.INVALID
    assert result.errors == errors
    assert await _actions(world) == []
    async with world.sessions() as session:
        assert len((await session.scalars(select(WebUser))).all()) == 3


async def test_only_an_active_admin_without_account_gets_one(world: World) -> None:
    async with world.sessions() as session, session.begin():
        member = await session.get(Person, world.member.person_id)
        assert member is not None
        telegram_member = Person(
            id=new_id(),
            telegram_user_id=100000999,
            display_name="TEST Mitglied",
            role="MITGLIED",
            is_active=True,
            created_at=world.clock.now(),
        )
        session.add(telegram_member)
    for data, field in (
        (NewAccount("a1", NEW_PASSWORD, NEW_PASSWORD, person_id=world.second.person_id), "person"),
        (NewAccount("a2", NEW_PASSWORD, NEW_PASSWORD, person_id=uuid.uuid4()), "person"),
        (NewAccount("a3", NEW_PASSWORD, NEW_PASSWORD, person_id=telegram_member.id), "person"),
        (
            NewAccount("a4", NEW_PASSWORD, NEW_PASSWORD, telegram_user_id=100000999),
            "telegram_user_id",
        ),
    ):
        result = await _run(world, accounts.create, world.admin.person_id, data, {})
        assert result.outcome is Outcome.INVALID, data
        assert set(result.errors) == {field}, data


async def test_creating_needs_the_right(world: World) -> None:
    data = NewAccount("neu", NEW_PASSWORD, NEW_PASSWORD, display_name="TEST Neu")
    result = await _run(world, accounts.create, world.member.person_id, data, {})
    assert result.outcome is Outcome.DENIED
    (action,) = await _actions(world)
    assert (action.action, action.result) == ("KONTO_ANLEGEN", "DENIED")
    (denied,) = await _events(world, "ACTION_DENIED")
    assert denied.actor_id == world.member.person_id


# --- deactivate ----------------------------------------------------------------------------


async def test_deactivating_ends_every_session_and_the_sign_in(world: World) -> None:
    assert await _sign_in(world, "zweit") is not None
    assert await _sign_in(world, "zweit") is not None
    world.clock.advance(minutes=1)

    result = await _run(
        world, accounts.deactivate, world.admin.person_id, world.admin.id, world.second.id
    )

    assert result.outcome is Outcome.SAVED
    assert result.sessions_ended == 2
    user = await _user(world, world.second.id)
    assert (user.is_active, user.deactivated_at) == (False, world.clock.now())
    async with world.sessions() as session:
        ended = (
            await session.scalars(
                select(WebSession.revoked_at).where(WebSession.web_user_id == user.id)
            )
        ).all()
    assert ended == [world.clock.now()] * 2
    (event,) = await _events(world, "USER_DEACTIVATED")
    assert (event.actor_type, event.actor_id) == ("WEB", world.admin.person_id)
    assert event.details["web_user_id"] == str(user.id)
    (action,) = await _actions(world)
    assert (action.action, action.result) == ("KONTO_DEAKTIVIEREN", "APPLIED")
    assert await _sign_in(world, "zweit") is None


async def test_the_own_account_cannot_be_deactivated(world: World) -> None:
    result = await _run(
        world, accounts.deactivate, world.admin.person_id, world.admin.id, world.admin.id
    )
    assert (result.outcome, result.reason) == (Outcome.INVALID_STATE, accounts.OWN_ACCOUNT)
    assert (await _user(world, world.admin.id)).is_active
    (action,) = await _actions(world)
    assert (action.action, action.result, action.payload) == (
        "KONTO_DEAKTIVIEREN",
        "INVALID_STATE",
        {"status": accounts.OWN_ACCOUNT},
    )
    assert len(await _events(world, "ACTION_INVALID_STATE")) == 1


async def test_the_last_active_admin_account_cannot_be_deactivated(world: World) -> None:
    # Only if someone else than an admin holds the right; give it to the member for this test.
    async with world.sessions() as session, session.begin():
        await session.execute(
            update(Permission)
            .where(Permission.role == "MITGLIED", Permission.action == "KONTO_DEAKTIVIEREN")
            .values(allowed=True)
        )
    first = await _run(
        world, accounts.deactivate, world.member.person_id, world.member.id, world.second.id
    )
    assert first.outcome is Outcome.SAVED
    last = await _run(
        world, accounts.deactivate, world.member.person_id, world.member.id, world.admin.id
    )
    assert (last.outcome, last.reason) == (Outcome.INVALID_STATE, accounts.LAST_ADMIN)
    assert (await _user(world, world.admin.id)).is_active


async def test_deactivating_twice_or_an_unknown_account_changes_nothing(world: World) -> None:
    await _run(world, accounts.deactivate, world.admin.person_id, world.admin.id, world.second.id)
    again = await _run(
        world, accounts.deactivate, world.admin.person_id, world.admin.id, world.second.id
    )
    assert (again.outcome, again.reason) == (Outcome.INVALID_STATE, accounts.INACTIVE)
    unknown = await _run(
        world, accounts.deactivate, world.admin.person_id, world.admin.id, uuid.uuid4()
    )
    assert unknown.outcome is Outcome.NOT_FOUND


async def test_deactivating_needs_the_right(world: World) -> None:
    result = await _run(
        world, accounts.deactivate, world.member.person_id, world.member.id, world.second.id
    )
    assert result.outcome is Outcome.DENIED
    assert (await _user(world, world.second.id)).is_active
    assert [(a.action, a.result) for a in await _actions(world)] == [
        ("KONTO_DEAKTIVIEREN", "DENIED")
    ]


# --- reset the password --------------------------------------------------------------------


async def test_a_reset_password_replaces_the_old_one_and_ends_the_sessions(world: World) -> None:
    assert await _sign_in(world, "zweit") is not None
    async with world.sessions() as session, session.begin():
        await session.execute(
            update(WebUser)
            .where(WebUser.id == world.second.id)
            .values(failed_logins=3, locked_until=world.clock.now() + timedelta(minutes=10))
        )

    result = await _run(
        world,
        accounts.reset_password,
        world.admin.person_id,
        world.second.id,
        NEW_PASSWORD,
        NEW_PASSWORD,
    )

    assert (result.outcome, result.sessions_ended) == (Outcome.SAVED, 1)
    user = await _user(world, world.second.id)
    assert (user.failed_logins, user.locked_until) == (0, None)
    assert await _sign_in(world, "zweit") is None
    assert await _sign_in(world, "zweit", NEW_PASSWORD) is not None
    applied = [
        e
        for e in await _events(world, "ACTION_APPLIED")
        if e.details.get("action") == "PASSWORT_ZURUECKSETZEN"
    ]
    assert len(applied) == 1
    assert applied[0].details["web_user_id"] == str(user.id)
    (action,) = await _actions(world)
    assert (action.action, action.result, action.payload) == (
        "PASSWORT_ZURUECKSETZEN",
        "APPLIED",
        {"web_user_id": str(user.id)},
    )
    await _no_password_anywhere(world, NEW_PASSWORD, PASSWORD)


async def test_a_reset_needs_a_good_password_an_active_account_and_the_right(
    world: World,
) -> None:
    mismatch = await _run(
        world, accounts.reset_password, world.admin.person_id, world.second.id, NEW_PASSWORD, "x"
    )
    assert mismatch.errors == {"password_repeat": "Die Passwörter stimmen nicht überein."}
    short = await _run(
        world, accounts.reset_password, world.admin.person_id, world.second.id, "kurz", "kurz"
    )
    assert short.errors == {"password": "Das Passwort braucht mindestens 12 Zeichen."}
    denied = await _run(
        world,
        accounts.reset_password,
        world.member.person_id,
        world.second.id,
        NEW_PASSWORD,
        NEW_PASSWORD,
    )
    assert denied.outcome is Outcome.DENIED
    await _run(world, accounts.deactivate, world.admin.person_id, world.admin.id, world.second.id)
    inactive = await _run(
        world,
        accounts.reset_password,
        world.admin.person_id,
        world.second.id,
        NEW_PASSWORD,
        NEW_PASSWORD,
    )
    assert (inactive.outcome, inactive.reason) == (Outcome.INVALID_STATE, accounts.INACTIVE)
    assert await _sign_in(world, "admin") is not None, "the own password was never touched"


# --- reactivate ----------------------------------------------------------------------------


async def test_a_deactivated_account_returns_only_with_a_new_password(world: World) -> None:
    await _run(world, accounts.deactivate, world.admin.person_id, world.admin.id, world.second.id)
    world.clock.advance(minutes=5)

    result = await _run(
        world,
        accounts.reactivate,
        world.admin.person_id,
        world.second.id,
        NEW_PASSWORD,
        NEW_PASSWORD,
    )

    assert result.outcome is Outcome.SAVED
    user = await _user(world, world.second.id)
    assert (user.is_active, user.deactivated_at) == (True, None)
    assert await _sign_in(world, "zweit") is None
    assert await _sign_in(world, "zweit", NEW_PASSWORD) is not None
    (event,) = [e for e in await _events(world, "USER_ADDED") if e.actor_type == "WEB"]
    assert event.details["reactivated"] is True
    assert [(a.action, a.result) for a in await _actions(world)][-1] == (
        "KONTO_ANLEGEN",
        "APPLIED",
    )
    await _no_password_anywhere(world, NEW_PASSWORD)


async def test_reactivating_an_active_account_or_without_right_is_refused(world: World) -> None:
    active = await _run(
        world,
        accounts.reactivate,
        world.admin.person_id,
        world.second.id,
        NEW_PASSWORD,
        NEW_PASSWORD,
    )
    assert (active.outcome, active.reason) == (Outcome.INVALID_STATE, accounts.ACTIVE)
    await _run(world, accounts.deactivate, world.admin.person_id, world.admin.id, world.second.id)
    denied = await _run(
        world,
        accounts.reactivate,
        world.member.person_id,
        world.second.id,
        NEW_PASSWORD,
        NEW_PASSWORD,
    )
    assert denied.outcome is Outcome.DENIED
    unknown = await _run(
        world, accounts.reactivate, world.admin.person_id, uuid.uuid4(), NEW_PASSWORD, NEW_PASSWORD
    )
    assert unknown.outcome is Outcome.NOT_FOUND
    mismatch = await _run(
        world, accounts.reactivate, world.admin.person_id, world.second.id, NEW_PASSWORD, "x"
    )
    assert mismatch.outcome is Outcome.INVALID
    assert not (await _user(world, world.second.id)).is_active


async def test_the_list_shows_every_account_and_marks_the_own(world: World) -> None:
    assert await _sign_in(world, "zweit") is not None
    world.clock.advance(minutes=3)
    await _run(world, accounts.deactivate, world.admin.person_id, world.admin.id, world.member.id)
    async with world.sessions() as session:
        rows = await accounts.list_accounts(session, world.admin.id)
    assert [(row.username, row.is_active, row.is_self) for row in rows] == [
        ("admin", True, True),
        ("zweit", True, False),
        ("mitglied", False, False),
    ]
    assert rows[1].last_seen == world.clock.now() - timedelta(minutes=3)
    assert rows[0].last_seen is None
    assert rows[2].role == "MITGLIED"
