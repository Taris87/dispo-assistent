"""The web app: FastAPI with server-side Jinja2 pages (ARCHITECTURE 3.1, 24; SECURITY 4.12).

It runs on its own port in the same process as bot, worker and internal API (I66), so a
reverse proxy that forwards only this port can never reach the internal API (T8). Rules
(RULES.md 13 and 14): every page except the sign-in page needs a valid session; every form
carries a CSRF token; templates escape everything; CSS, scripts and icons come from the image;
the headers forbid foreign sources and framing. The building blocks of every page are in
`web.common`; the pages of a work package have their own router (vehicles: `web.vehicles`,
tours: `web.tours`, overview and offers: `web.overview`, `web.offers`, settings and accounts:
`web.settings`).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from dispo_assistent.core.clock import Clock, SystemClock
from dispo_assistent.core.config import Settings
from dispo_assistent.db.engine import create_engine
from dispo_assistent.db.session import session_factory
from dispo_assistent.exchange.protocols import FreightSearch
from dispo_assistent.web import auth
from dispo_assistent.web import offers as offer_pages
from dispo_assistent.web import overview as overview_page
from dispo_assistent.web import settings as settings_page
from dispo_assistent.web import tours as tour_pages
from dispo_assistent.web import vehicles as vehicle_pages
from dispo_assistent.web.auth import SessionLimits
from dispo_assistent.web.common import (
    DATABASE_ERRORS,
    HERE,
    SIGN_IN_PATH,
    TEMPLATES,
    DataUnavailable,
    FormRejected,
    LoginRequired,
    SignedIn,
    check_csrf,
    clock,
    current_principal,
    limits,
    log,
    read_form,
    redirect,
    reload_href,
    sessions,
)
from dispo_assistent.web.security import (
    CSRF_FIELD,
    CSRF_LOGIN,
    LOGIN_COOKIE,
    SECURITY_HEADERS,
    SESSION_COOKIE,
    csrf_token,
    csrf_valid,
    new_token,
)

__all__ = ["TEMPLATES", "create_web_app", "reload_href"]

SIGN_IN_FAILED = (
    "Anmeldung nicht möglich. Benutzername oder Passwort ist falsch, oder das Konto ist nach "
    "mehreren Fehlversuchen für einige Minuten gesperrt."
)
# Missing data never breaks a page (OPEN_QUESTIONS J70): a note and a reload symbol instead.
DATABASE_AWAY = "Die Datenbank antwortet gerade nicht. Bitte kurz warten und erneut laden."
UNAVAILABLE_TITLE = "Daten nicht erreichbar"
UNAVAILABLE_TEXT = (
    "Die Daten sind gerade nicht erreichbar, weil die Datenbank nicht antwortet. Meist hilft es, "
    "kurz zu warten und die Seite erneut zu laden."
)
ERROR_TITLE = "Seite nicht verfügbar"
ERROR_TEXT = (
    "Diese Seite konnte gerade nicht angezeigt werden. Der Fehler steht im Log der Anwendung; "
    "erneutes Laden hilft oft."
)

# Last resort if even the error page cannot be rendered.
PLAIN_SERVER_ERROR = (
    '<!doctype html><html lang="de"><meta charset="utf-8"><title>Fehler</title>'
    "<p>Diese Seite konnte gerade nicht angezeigt werden. Bitte erneut laden.</p>"
)


def unavailable_page(title: str, message: str, href: str, status_code: int) -> HTMLResponse:
    """A page in place of one that cannot be built; never with technical details."""
    try:
        html = TEMPLATES.get_template("unavailable.html").render(
            title=title, message=message, reload_href=href
        )
    except Exception:  # the error page must not fail itself
        log.exception("error page failed")
        html = PLAIN_SERVER_ERROR
    return HTMLResponse(html, status_code=status_code)


class SecurityHeaders:
    """Sets the security headers on every response, also on redirects, errors and static files.
    An unexpected error becomes a 500 page with the same headers; the log keeps the traceback
    and the path, never the client address (J63)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        static = str(scope["path"]).startswith("/static/")
        started = False

        async def send_with_headers(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers[name] = value
                headers["Cache-Control"] = "no-cache" if static else "no-store"
            await send(message)

        try:
            await self.app(scope, receive, send_with_headers)
        except Exception:
            log.exception("web request failed", path=scope["path"])
            if started:
                raise
            href = reload_href(str(scope["path"]), scope.get("query_string", b"").decode("latin-1"))
            page = unavailable_page(ERROR_TITLE, ERROR_TEXT, href, 500)
            await page(scope, receive, send_with_headers)


def _set_cookie(response: Response, name: str, value: str, max_age: int | None = None) -> None:
    response.set_cookie(
        name, value, max_age=max_age, path="/", secure=True, httponly=True, samesite="strict"
    )


def _delete_cookie(response: Response, name: str) -> None:
    response.delete_cookie(name, path="/", secure=True, httponly=True, samesite="strict")


router = APIRouter()


@router.get(SIGN_IN_PATH, response_class=HTMLResponse)
async def sign_in_page(request: Request) -> Response:
    try:
        signed_in = await current_principal(request) is not None
    except DataUnavailable:
        signed_in = False  # the form shows anyway; signing in will say what is wrong
    if signed_in:
        return redirect("/")
    return _sign_in_form(request, request.cookies.get(LOGIN_COOKIE) or new_token(), error=None)


def _sign_in_form(
    request: Request,
    login_secret: str,
    *,
    error: str | None,
    offer_reload: bool = False,
    status_code: int = 200,
) -> Response:
    response = TEMPLATES.TemplateResponse(
        request,
        "login.html",
        {
            "csrf": csrf_token(login_secret, CSRF_LOGIN),
            "error": error,
            "offer_reload": offer_reload,
            "reload_href": SIGN_IN_PATH,
        },
        status_code=status_code,
    )
    _set_cookie(response, LOGIN_COOKIE, login_secret)
    return response


@router.post(SIGN_IN_PATH)
async def sign_in(request: Request) -> Response:
    form = await read_form(request)
    login_secret = request.cookies.get(LOGIN_COOKIE)
    if login_secret is None or not csrf_valid(login_secret, CSRF_LOGIN, form.get(CSRF_FIELD)):
        raise FormRejected
    session_limits = limits(request)
    try:
        async with sessions(request)() as session, session.begin():
            token = await auth.sign_in(
                session,
                clock(request),
                session_limits,
                username=form.get("username", ""),
                password=form.get("password", ""),
                previous_token=request.cookies.get(SESSION_COOKIE),
            )
    except DATABASE_ERRORS as error:
        log.warning("sign-in without database", error=type(error).__name__)
        return _sign_in_form(
            request, login_secret, error=DATABASE_AWAY, offer_reload=True, status_code=503
        )
    if token is None:
        return _sign_in_form(request, login_secret, error=SIGN_IN_FAILED)
    response = redirect("/")
    remember = form.get("remember") == "on"
    max_age = int(session_limits.max_age.total_seconds()) if remember else None
    _set_cookie(response, SESSION_COOKIE, token, max_age=max_age)
    _delete_cookie(response, LOGIN_COOKIE)
    return response


@router.post("/abmelden")
async def sign_out(request: Request, principal: SignedIn) -> Response:
    check_csrf(principal, await read_form(request))
    async with sessions(request)() as session, session.begin():
        await auth.sign_out(session, clock(request), principal)
    response = redirect(SIGN_IN_PATH)
    _delete_cookie(response, SESSION_COOKIE)
    return response


async def _login_required(_request: Request, _error: Exception) -> Response:
    return redirect(SIGN_IN_PATH)


async def _data_unavailable(request: Request, _error: Exception) -> Response:
    href = reload_href(request.url.path, request.url.query)
    return unavailable_page(UNAVAILABLE_TITLE, UNAVAILABLE_TEXT, href, 503)


async def _form_rejected(_request: Request, _error: Exception) -> Response:
    return HTMLResponse(
        '<!doctype html><html lang="de"><meta charset="utf-8"><title>Abgelehnt</title>'
        "<p>Die Anfrage wurde abgelehnt. Bitte die Seite neu laden und erneut versuchen.</p>",
        status_code=403,
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    engine = create_engine(app.state.settings)
    app.state.sessions = session_factory(engine)
    try:
        yield
    finally:
        await engine.dispose()


def create_web_app(
    settings: Settings,
    *,
    clock: Clock | None = None,
    freight_search: FreightSearch | None = None,
) -> FastAPI:
    """Build the web app; it opens its own connection pool in its lifespan.

    `freight_search` serves the lookup of an offer number (WP 2.3, read only); without it the
    tour page offers only the form.
    """
    app = FastAPI(
        title="dispo-assistent web",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    app.state.clock = clock if clock is not None else SystemClock()
    app.state.limits = SessionLimits.from_settings(settings)
    app.state.freight_search = freight_search
    app.add_middleware(SecurityHeaders)
    app.add_exception_handler(LoginRequired, _login_required)
    app.add_exception_handler(FormRejected, _form_rejected)
    app.add_exception_handler(DataUnavailable, _data_unavailable)
    app.include_router(router)
    app.include_router(overview_page.router)
    app.include_router(offer_pages.router)
    app.include_router(vehicle_pages.router)
    app.include_router(tour_pages.router)
    app.include_router(settings_page.router)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    return app
