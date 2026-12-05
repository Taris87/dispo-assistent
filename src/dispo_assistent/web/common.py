"""What every page of the web app needs: the signed-in person, forms with CSRF check, templates
and the page layout (ARCHITECTURE 24; SECURITY 4.12; RULES.md rules 13 and 14).

Every page except the sign-in page needs a valid session (`SignedIn`). Forms are parsed as
application/x-www-form-urlencoded with a size limit, without a multipart parser (I69); every
form of a signed-in person carries a CSRF token bound to the session. Templates escape every
value. A database that does not answer becomes a page with a reload symbol (J70).
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any
from urllib.parse import parse_qsl

import jinja2
from fastapi import Depends, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.datastructures import ImmutableMultiDict

from dispo_assistent.core.clock import Clock
from dispo_assistent.core.logging import get_logger
from dispo_assistent.web import auth, pages
from dispo_assistent.web.auth import Principal, SessionLimits
from dispo_assistent.web.security import (
    CSRF_FIELD,
    CSRF_SESSION,
    SESSION_COOKIE,
    csrf_token,
    csrf_valid,
)

HERE = Path(__file__).parent
log = get_logger("dispo_assistent.web")
MAX_FORM_BYTES = 8 * 1024
MAX_FORM_FIELDS = 20
SIGN_IN_PATH = "/anmelden"
DATABASE_ERRORS = (SQLAlchemyError, OSError)


class LoginRequired(Exception):  # noqa: N818 - a signal for the redirect, not an error
    """No valid session: the answer is a redirect to the sign-in page."""


class FormRejected(Exception):  # noqa: N818 - a signal for the 403 answer, not an error
    """Missing or wrong CSRF token or an unacceptable form: the answer is 403."""


class DataUnavailable(Exception):  # noqa: N818 - a signal for the 503 page, not an error
    """The database does not answer: the page explains it and offers a reload (J70)."""


def reload_href(path: str, query: str) -> str:
    """The same page again; always a local path (a path like //host must not leave the site)."""
    local = "/" + path.lstrip("/")
    return f"{local}?{query}" if query else local


def _templates() -> Jinja2Templates:
    environment = jinja2.Environment(
        loader=jinja2.FileSystemLoader(HERE / "templates"),
        autoescape=True,  # every value, above all offer texts, is escaped (rule 13)
        undefined=jinja2.StrictUndefined,
    )
    return Jinja2Templates(env=environment)


TEMPLATES = _templates()


def sessions(request: Request) -> async_sessionmaker[AsyncSession]:
    factory: async_sessionmaker[AsyncSession] = request.app.state.sessions
    return factory


def clock(request: Request) -> Clock:
    value: Clock = request.app.state.clock
    return value


def limits(request: Request) -> SessionLimits:
    value: SessionLimits = request.app.state.limits
    return value


async def current_principal(request: Request) -> Principal | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None  # no database needed to know that there is no session
    try:
        async with sessions(request)() as session, session.begin():
            return await auth.resolve(session, clock(request), limits(request), token)
    except DATABASE_ERRORS as error:
        log.warning("session check without database", error=type(error).__name__)
        raise DataUnavailable from error


async def require_principal(request: Request) -> Principal:
    principal = await current_principal(request)
    if principal is None:
        raise LoginRequired
    return principal


SignedIn = Annotated[Principal, Depends(require_principal)]


async def read_form_data(
    request: Request, *, max_fields: int = MAX_FORM_FIELDS
) -> ImmutableMultiDict[str, str]:
    """The form with every value of a repeated field (checkbox groups)."""
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type != "application/x-www-form-urlencoded":
        raise FormRejected
    body = bytearray()
    async for chunk in request.stream():  # stop at the limit instead of reading everything
        body += chunk
        if len(body) > MAX_FORM_BYTES:
            raise FormRejected
    try:
        pairs = parse_qsl(body.decode("utf-8"), keep_blank_values=True, max_num_fields=max_fields)
    except (UnicodeDecodeError, ValueError) as error:
        raise FormRejected from error
    return ImmutableMultiDict(pairs)


async def read_form(request: Request) -> dict[str, str]:
    return dict(await read_form_data(request))


def check_csrf(principal: Principal, form: ImmutableMultiDict[str, str] | dict[str, str]) -> None:
    """Every form of a signed-in person carries the token of its session (rule 13)."""
    if not csrf_valid(principal.token, CSRF_SESSION, form.get(CSRF_FIELD)):
        raise FormRejected


def redirect(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=303)


def page(
    request: Request,
    template: str,
    principal: Principal,
    *,
    status_code: int = 200,
    **context: Any,
) -> Response:
    """Render a page inside the layout with navigation, user and sign-out form."""
    now = clock(request).now()
    return TEMPLATES.TemplateResponse(
        request,
        template,
        {
            "principal": principal,
            "csrf": csrf_token(principal.token, CSRF_SESSION),
            "nav": pages.NAVIGATION,
            "bar_nav": pages.bar_items(),
            "more_nav": pages.more_items(),
            "path": request.url.path,
            # For the reload symbol of a part that could not be loaded (J70, parts.html).
            "reload_href": reload_href(request.url.path, request.url.query),
            "initials": pages.initials(principal.display_name),
            "date_line": pages.date_line(now),
            "greeting": pages.greeting(now),
            **context,
        },
        status_code=status_code,
    )
