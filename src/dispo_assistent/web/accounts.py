"""Web accounts and the command that creates the first one on the server (ARCHITECTURE 24.3).

    python -m dispo_assistent.web.accounts --username admin --display-name "Admin"
    python -m dispo_assistent.web.accounts --username admin --telegram-user-id 123 --password-stdin

The password comes from a prompt (twice, not shown) or with --password-stdin from the first
line of stdin; never as an argument, so it appears in no shell history or process list
(RULES.md rule 14). With --telegram-user-id the account belongs to the person with that
Telegram id, who is created if unknown; without it a new person without Telegram is created
(J61). In stage 2 only admins get an account (J52). Further accounts, their deactivation, a new
password and the reactivation come from the web app (WP 2.8, `web.account_admin`).
"""

from __future__ import annotations

import argparse
import getpass
import sys
import uuid
from collections.abc import Callable, Sequence
from typing import TextIO

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent import registry  # noqa: F401 - loads every model, so all FK targets resolve
from dispo_assistent.audit import service as audit
from dispo_assistent.audit.schemas import ActorType, AuditEventType
from dispo_assistent.core.clock import Clock, SystemClock
from dispo_assistent.core.config import Settings
from dispo_assistent.core.ids import new_id
from dispo_assistent.core.logging import configure_logging, get_logger
from dispo_assistent.core.runtime import run_async
from dispo_assistent.db.engine import create_engine
from dispo_assistent.db.session import session_factory
from dispo_assistent.persons.models import Person
from dispo_assistent.persons.schemas import Role
from dispo_assistent.web import passwords
from dispo_assistent.web.auth import normalize_username
from dispo_assistent.web.models import WebUser


class AccountError(ValueError):
    """The account cannot be created; the message is German and shown to the operator."""


async def create_account(
    session: AsyncSession,
    clock: Clock,
    *,
    username: str,
    password: str,
    display_name: str,
    role: Role,
    telegram_user_id: int | None = None,
    created_by: uuid.UUID | None = None,
    person_id: uuid.UUID | None = None,
) -> WebUser:
    """Create the account and, if needed, its person; no commit. With `person_id` the account
    belongs to that existing person (WP 2.8)."""
    name = normalize_username(username)
    if not name:
        raise AccountError("Der Benutzername darf nicht leer sein.")
    problem = passwords.password_problem(password)
    if problem is not None:
        raise AccountError(problem)
    if await session.scalar(select(WebUser.id).where(WebUser.username == name)) is not None:
        raise AccountError(f"Den Benutzernamen „{name}“ gibt es schon.")
    now = clock.now()
    person = None
    if person_id is not None:
        person = await session.get(Person, person_id)
        if person is None:
            raise AccountError("Diese Person gibt es nicht.")
    elif telegram_user_id is not None:
        person = await session.scalar(
            select(Person).where(Person.telegram_user_id == telegram_user_id)
        )
    if person is None:
        if not display_name.strip():
            raise AccountError("Für eine neue Person fehlt der Anzeigename.")
        person = Person(
            id=new_id(),
            telegram_user_id=telegram_user_id,
            display_name=display_name.strip(),
            role=role.value,
            is_active=True,
            created_at=now,
        )
        session.add(person)
        await session.flush()
    elif await session.scalar(select(WebUser.id).where(WebUser.person_id == person.id)):
        raise AccountError("Diese Person hat schon ein Konto.")
    user = WebUser(
        id=new_id(),
        username=name,
        person_id=person.id,
        password_hash=passwords.hash_password(password),
        is_active=True,
        failed_logins=0,
        created_at=now,
        created_by=created_by,
    )
    session.add(user)
    await session.flush()
    await audit.record(
        session,
        clock,
        event_type=AuditEventType.USER_ADDED,
        actor_type=ActorType.SYSTEM if created_by is None else ActorType.WEB,
        actor_id=person.id if created_by is None else created_by,
        details={"web_user_id": str(user.id), "person_id": str(person.id), "role": person.role},
    )
    return user


def read_password(
    *, from_stdin: bool, stdin: TextIO, prompt: Callable[[str], str] = getpass.getpass
) -> str:
    if from_stdin:
        return stdin.readline().rstrip("\r\n")
    first = prompt("Passwort: ")
    if prompt("Passwort wiederholen: ") != first:
        raise AccountError("Die Passwörter stimmen nicht überein.")
    return first


async def run(args: argparse.Namespace, password: str) -> uuid.UUID:
    settings = Settings()
    configure_logging(settings.log_level)
    engine = create_engine(settings)
    try:
        async with session_factory(engine)() as session, session.begin():
            user = await create_account(
                session,
                SystemClock(),
                username=args.username,
                password=password,
                display_name=args.display_name,
                role=Role.ADMIN,
                telegram_user_id=args.telegram_user_id,
            )
            user_id = user.id
    finally:
        await engine.dispose()
    get_logger("dispo_assistent.web.accounts").info("web account created", web_user_id=str(user_id))
    return user_id


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Create a web account for an admin (the password is never an argument)."
    )
    parser.add_argument("--username", required=True)
    parser.add_argument("--display-name", default="", help="name of a newly created person")
    parser.add_argument("--telegram-user-id", type=int, default=None)
    parser.add_argument(
        "--password-stdin", action="store_true", help="read the password from stdin"
    )
    return parser


def main(argv: Sequence[str] | None = None, *, stdin: TextIO = sys.stdin) -> int:
    args = build_parser().parse_args(argv)
    try:
        password = read_password(from_stdin=args.password_stdin, stdin=stdin)
        run_async(run(args, password))
    except AccountError as error:
        sys.stderr.write(f"{error}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
