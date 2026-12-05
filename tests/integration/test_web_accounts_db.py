"""Web accounts and the command that creates the first one (ARCHITECTURE 24.3; J61; RULES.md
rule 14: the password never as an argument)."""

from __future__ import annotations

import asyncio
import io
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from dispo_assistent.audit.models import AuditEvent
from dispo_assistent.core.clock import FixedClock
from dispo_assistent.core.ids import new_id
from dispo_assistent.db.session import session_factory
from dispo_assistent.persons.models import Person
from dispo_assistent.persons.schemas import Role
from dispo_assistent.web import accounts, passwords
from dispo_assistent.web.accounts import AccountError, create_account
from dispo_assistent.web.models import WebUser

PASSWORD = "richtig-langes-Passwort-1"
CLOCK = FixedClock(datetime(2026, 12, 3, 7, 0, tzinfo=UTC))


async def test_account_for_a_new_person_without_telegram(committed_engine: AsyncEngine) -> None:
    async with session_factory(committed_engine)() as session, session.begin():
        user = await create_account(
            session,
            CLOCK,
            username=" Buchhaltung ",
            password=PASSWORD,
            display_name="Buchhaltung TEST",
            role=Role.ADMIN,
        )
        person = await session.get(Person, user.person_id)
        event = await session.scalar(
            select(AuditEvent).where(AuditEvent.event_type == "USER_ADDED")
        )

    assert user.username == "buchhaltung"
    assert passwords.verify_password(user.password_hash, PASSWORD)
    assert (user.is_active, user.failed_logins, user.created_by) == (True, 0, None)
    assert person is not None
    assert (person.telegram_user_id, person.role, person.display_name) == (
        None,
        "ADMIN",
        "Buchhaltung TEST",
    )
    assert event is not None
    assert (event.actor_type, event.actor_id) == ("SYSTEM", person.id)
    assert PASSWORD not in str(event.details)


async def test_account_joins_the_existing_person_with_that_telegram_id(
    committed_engine: AsyncEngine,
) -> None:
    sessions = session_factory(committed_engine)
    async with sessions() as session, session.begin():
        person = Person(
            id=new_id(),
            telegram_user_id=700000001,
            display_name="Admin Telegram TEST",
            role="ADMIN",
            is_active=True,
            created_at=CLOCK.now(),
        )
        session.add(person)
    async with sessions() as session, session.begin():
        user = await create_account(
            session,
            CLOCK,
            username="admin",
            password=PASSWORD,
            display_name="",
            role=Role.ADMIN,
            telegram_user_id=700000001,
        )
        persons = await session.scalar(select(func.count()).select_from(Person))
    assert user.person_id == person.id
    assert persons == 1

    async with sessions() as session:
        with pytest.raises(AccountError, match="schon ein Konto"):
            await create_account(
                session,
                CLOCK,
                username="zweites-konto",
                password=PASSWORD,
                display_name="",
                role=Role.ADMIN,
                telegram_user_id=700000001,
            )


@pytest.mark.parametrize(
    ("username", "password", "display_name", "message"),
    [
        ("admin", PASSWORD, "Admin TEST", "gibt es schon"),
        ("   ", PASSWORD, "Admin TEST", "nicht leer"),
        ("neu", "zu-kurz", "Admin TEST", "mindestens 12 Zeichen"),
        ("neu", PASSWORD, "  ", "Anzeigename"),
    ],
)
async def test_invalid_accounts_are_refused(
    committed_engine: AsyncEngine, username: str, password: str, display_name: str, message: str
) -> None:
    sessions = session_factory(committed_engine)
    async with sessions() as session, session.begin():
        await create_account(
            session,
            CLOCK,
            username="admin",
            password=PASSWORD,
            display_name="Admin TEST",
            role=Role.ADMIN,
        )
    async with sessions() as session:
        with pytest.raises(AccountError, match=message):
            await create_account(
                session,
                CLOCK,
                username=username,
                password=password,
                display_name=display_name,
                role=Role.ADMIN,
            )


def test_the_command_takes_no_password_argument() -> None:
    with pytest.raises(SystemExit):
        accounts.build_parser().parse_args(["--username", "admin", "--password", PASSWORD])


def test_password_from_stdin_or_a_repeated_prompt() -> None:
    assert accounts.read_password(from_stdin=True, stdin=io.StringIO(PASSWORD + "\r\n")) == PASSWORD
    answers = iter([PASSWORD, PASSWORD])
    assert (
        accounts.read_password(
            from_stdin=False, stdin=io.StringIO(), prompt=lambda _text: next(answers)
        )
        == PASSWORD
    )
    different = iter([PASSWORD, "anderes-Passwort-1"])
    with pytest.raises(AccountError, match="stimmen nicht"):
        accounts.read_password(
            from_stdin=False, stdin=io.StringIO(), prompt=lambda _text: next(different)
        )


async def test_command_creates_the_first_admin_account(
    committed_engine: AsyncEngine,
    database_url: str,
    clean_env: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    clean_env.chdir(tmp_path)  # no local .env
    clean_env.setenv("DATABASE_URL", database_url)
    clean_env.setenv("BOT_ENABLED", "false")
    argv = ["--username", "admin", "--display-name", "Admin TEST", "--password-stdin"]

    # The command runs its own event loop, as on the server.
    first = await asyncio.to_thread(accounts.main, argv, stdin=io.StringIO(PASSWORD + "\n"))
    again = await asyncio.to_thread(accounts.main, argv, stdin=io.StringIO(PASSWORD + "\n"))

    assert (first, again) == (0, 1)  # the second time the name is taken

    captured = capsys.readouterr()
    assert "gibt es schon" in captured.err
    assert PASSWORD not in captured.out + captured.err
    async with session_factory(committed_engine)() as session:
        users = (await session.scalars(select(WebUser))).all()
    assert [user.username for user in users] == ["admin"]
