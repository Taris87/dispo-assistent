"""The tour pages of the web app (WP 2.3; mockup "Touren"; ARCHITECTURE 24.2).

    GET  /touren                    tours (planned; ?alle=1 also finished), detail of ?tour=<id>
    GET  /touren/neu                the same page with "Neue Haupttour": offer number or form
    POST /touren/abruf              look up an offer number (mock), then check the filled form
    POST /touren                    confirm a new tour; the search starts right away
    GET  /touren/{id}/aendern       the form of one tour
    POST /touren/{id}               change it: gaps derived again, old ones ERSETZT
    POST /touren/{id}/luecken       the gap types searched for this tour
    POST /touren/{id}/rueckfahrt    how the way back is planned (J43, WP 2.5)
    POST /touren/{id}/stornieren    cancel it: the search stops
    POST /touren/{id}/steuerung     "Weiter suchen", "Voll", "Wieder im Takt suchen",
                                    "Mehr anzeigen" (WP 2.7; J22, J79, J81)
    POST /touren/{id}/luecken/{gap}/suche
                                    stop or resume the search of an open gap (J43, J45)

The page needs one of TOUR_ANLEGEN, TOUR_AENDERN or TOUR_STORNIEREN; every action its own right;
a refusal is audited (worker.tour_actions). After a change the browser is sent back to the page
(post/redirect/get) with a short note like in the mockup. List, detail and vehicles load as
separate parts: if one fails, the page shows a note with a reload symbol there (J70).

The controls of WP 2.7 run through the use case Telegram uses for its head message
(`worker.tour_control`). Like the decisions on the offers page, each of their forms carries a
one-time action token made for its tour or gap and its control when the page was drawn: a token
used twice changes nothing, one of another session or target is refused with audit (T4, T5).
The mockup has none of these controls; they follow the look of the tour actions.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.exchange.protocols import FreightSearch
from dispo_assistent.persons.permissions import check_person_permission
from dispo_assistent.persons.schemas import AdminAction
from dispo_assistent.telegram.schemas import ActionResult
from dispo_assistent.tours import control
from dispo_assistent.tours.control import TourControl
from dispo_assistent.tours.schemas import TOUR_GAP_TYPES, GapType
from dispo_assistent.web.auth import Principal
from dispo_assistent.web.common import (
    DATABASE_ERRORS,
    DataUnavailable,
    FormRejected,
    SignedIn,
    check_csrf,
    clock,
    log,
    page,
    read_form_data,
    redirect,
    sessions,
)
from dispo_assistent.web.sections import Section, load_section
from dispo_assistent.web.security import action_token, action_token_key
from dispo_assistent.web.tour_form import (
    EMPTY_FORM,
    form_from_offer,
    parse_tour_form,
    submitted_values,
)
from dispo_assistent.web.tour_view import (
    RETURN_CHOICES,
    SOURCE,
    form_from_tour,
    gap_choice,
    gap_view,
    hit_view,
    place,
    return_choice,
    steps,
    tour_card,
    tour_map,
    vehicle_options,
    vehicle_type,
    window,
)
from dispo_assistent.worker import tour_actions, tour_control, tour_views
from dispo_assistent.worker.decisions import TARGET
from dispo_assistent.worker.tour_views import TourDetail, TourRow, VehicleChoice
from dispo_assistent.worker.web_actions import Outcome, may_open

LIST_PATH = "/touren"
FORM_FIELDS = 30  # csrf and the 17 fields of the tour form
CONTROLS = {
    "weiter-suchen": TourControl.WEITER_SUCHEN,
    "voll": TourControl.VOLL,
    "takt": TourControl.TAKT_FORTSETZEN,
    "mehr": TourControl.MEHR_ANZEIGEN,
}
GAP_CONTROLS = {
    "abbrechen": TourControl.SUCHE_ABBRECHEN,
    "fortsetzen": TourControl.SUCHE_FORTSETZEN,
}
CONTROL_APPLIED = {
    TourControl.WEITER_SUCHEN: "weiter-suchen",
    TourControl.VOLL: "voll",
    TourControl.TAKT_FORTSETZEN: "takt",
    TourControl.MEHR_ANZEIGEN: "mehr",
    TourControl.SUCHE_ABBRECHEN: "abgebrochen",
    TourControl.SUCHE_FORTSETZEN: "fortgesetzt",
}
CONTROL_INVALID = {
    control.SEARCH_PENDING: "suche-wartet",
    control.ALREADY_FULL: "schon-voll",
    control.NOT_FULL: "nicht-voll",
    control.TOUR_NOT_PLANNED: "tour-beendet",
    control.VEHICLE_INACTIVE: "fahrzeug-inaktiv",
    control.NOTHING_HELD: "nichts-zurueckgestellt",
    control.GAP_NOT_OPEN: "luecke-zu",
    control.ALREADY_STOPPED: "schon-erledigt",
    control.NOT_STOPPED: "schon-erledigt",
}
TOASTS = {
    "neu": "Haupttour gespeichert · Suche entlang der Route gestartet",
    "gespeichert": "Haupttour geändert · Lücken neu berechnet, Suche läuft neu",
    "luecken": "Lückenauswahl gespeichert · Lücken neu berechnet",
    "rueckfahrt": "Rückfahrt-Wahl gespeichert · Lücken neu berechnet",
    "unveraendert": "Keine Änderung",
    "storniert": "Haupttour storniert · Suche beendet",
    "weiter-suchen": "Suchlauf angestoßen · Er startet beim nächsten Durchlauf des Workers, "
    "neue Treffer erscheinen danach",
    "voll": "Als voll gemeldet · Kein Suchlauf im Takt mehr; „Weiter suchen“ bleibt möglich",
    "takt": "Suche läuft wieder im Takt · Der erste Suchlauf startet gleich",
    "mehr": "Weitere Treffer angezeigt · Sie warten jetzt auf Entscheidung",
    "abgebrochen": "Suche für diesen Abschnitt beendet · bis zu seinem Endpunkt",
    "fortgesetzt": "Suche für diesen Abschnitt läuft wieder",
    "doppelt": "Bereits erledigt – die Aktion war schon gespeichert",
    "suche-wartet": "Ein Suchlauf ist schon angestoßen und startet gleich",
    "schon-voll": "Nicht mehr möglich: Die Haupttour ist schon als voll gemeldet",
    "nicht-voll": "Nicht mehr möglich: Die Suche läuft schon im Takt",
    "tour-beendet": "Nicht möglich: Die Haupttour ist abgeschlossen oder storniert",
    "fahrzeug-inaktiv": "Nicht möglich: Das Fahrzeug ist inaktiv und wird nicht gesucht",
    "nichts-zurueckgestellt": "Nicht mehr möglich: Es sind keine weiteren Treffer zurückgestellt",
    "luecke-zu": "Nicht mehr möglich: Der Abschnitt ist belegt, ersetzt oder abgelaufen",
    "schon-erledigt": "Bereits erledigt – die Suche dieses Abschnitts stand schon so",
}
DENIED_TITLE = "Nicht berechtigt"
DENIED_TEXT = (
    "Für diese Seite fehlt deinem Konto das Recht. Der Admin kann es in der Rechtetabelle vergeben."
)
NOT_FOUND_TITLE = "Haupttour nicht gefunden"
NOT_FOUND_TEXT = "Diese Haupttour gibt es nicht (mehr)."
STATE_TITLE = "Nicht mehr möglich"
STATE_TEXT = "Diese Haupttour ist storniert oder abgeschlossen und lässt sich nicht mehr ändern."
FOREIGN_TITLE = "Aktion abgelehnt"
FOREIGN_TEXT = (
    "Diese Aktion gehört nicht zu dieser Seite oder Sitzung und wurde nicht ausgeführt. "
    "Bitte die Seite neu laden und erneut versuchen."
)
INVALID_FORM = "Bitte die markierten Felder prüfen."
LOOKUP_TEXTS = {
    Outcome.NOT_FOUND: "Zu dieser Angebotsnummer gibt es kein Angebot. Bitte die Nummer prüfen "
    "oder die Tour ohne Angebotsnummer erfassen.",
    Outcome.UNAVAILABLE: "Der Einzelabruf antwortet gerade nicht. Bitte später erneut versuchen "
    "oder die Tour ohne Angebotsnummer erfassen.",
}
GAP_ERROR = "Bitte mindestens einen Lückentyp wählen oder den Standard aus den Einstellungen."
NO_LOOKUP = "Der Einzelabruf ist hier nicht eingerichtet. Bitte die Tour im Formular erfassen."

router = APIRouter()


@dataclass(frozen=True)
class Rights:
    create: bool
    change: bool
    cancel: bool
    return_choice: bool = False  # RUECKFAHRT_WAEHLEN (J43)
    search_now: bool = False  # WEITER_SUCHEN
    full: bool = False  # VOLL
    takt: bool = False  # TAKT_FORTSETZEN (J81)
    more: bool = False  # MEHR_ANZEIGEN (J79)
    stop: bool = False  # SUCHE_ABBRECHEN (J43, J45)
    resume: bool = False  # SUCHE_FORTSETZEN


@dataclass(frozen=True)
class OfferSummary:
    """What the looked-up offer says, to check the stops against (escaped in the template)."""

    number: str
    pickup: str | None
    delivery: str | None
    pickup_window: str | None
    delivery_window: str | None
    free_text: str | None


@dataclass(frozen=True)
class NewPanel:
    step: str  # "nummer" (offer number) or "formular" (the form, empty or filled)
    number: str = ""
    message: str | None = None
    offer: OfferSummary | None = None


@dataclass(frozen=True)
class TourFormView:
    action: str
    title: str
    submit: str
    values: dict[str, str]
    errors: dict[str, str]
    vehicles: list[tuple[str, str]]


@asynccontextmanager
async def _transaction(request: Request) -> AsyncIterator[AsyncSession]:
    """One transaction; a database that does not answer becomes the 503 page (J70)."""
    try:
        async with sessions(request)() as session, session.begin():
            yield session
    except DATABASE_ERRORS as error:
        log.warning("tour page without database", error=type(error).__name__)
        raise DataUnavailable from error


async def _rights(session: AsyncSession, person_id: uuid.UUID) -> Rights:
    async def has(action: AdminAction) -> bool:
        return (await check_person_permission(session, person_id, action)).allowed

    return Rights(
        create=await has(AdminAction.TOUR_ANLEGEN),
        change=await has(AdminAction.TOUR_AENDERN),
        cancel=await has(AdminAction.TOUR_STORNIEREN),
        return_choice=await has(AdminAction.RUECKFAHRT_WAEHLEN),
        search_now=await has(AdminAction.WEITER_SUCHEN),
        full=await has(AdminAction.VOLL),
        takt=await has(AdminAction.TAKT_FORTSETZEN),
        more=await has(AdminAction.MEHR_ANZEIGEN),
        stop=await has(AdminAction.SUCHE_ABBRECHEN),
        resume=await has(AdminAction.SUCHE_FORTSETZEN),
    )


async def _open(request: Request, principal: Principal) -> Rights | None:
    """The rights of the person, or None (audited) without any tour right."""
    async with _transaction(request) as session:
        if not await tour_actions.may_open_tours(
            session, clock(request), principal.person_id, page=request.url.path
        ):
            return None
        return await _rights(session, principal.person_id)


def _message(
    request: Request, principal: Principal, title: str, text: str, status_code: int
) -> Response:
    return page(
        request,
        "message.html",
        principal,
        status_code=status_code,
        path=LIST_PATH,
        title=title,
        message=text,
        back_href=LIST_PATH,
        back_label="Zu den Haupttouren",
    )


def _refused(request: Request, principal: Principal, outcome: Outcome) -> Response | None:
    if outcome is Outcome.DENIED:
        return _message(request, principal, DENIED_TITLE, DENIED_TEXT, 403)
    if outcome is Outcome.NOT_FOUND:
        return _message(request, principal, NOT_FOUND_TITLE, NOT_FOUND_TEXT, 404)
    if outcome is Outcome.INVALID_STATE:
        return _message(request, principal, STATE_TITLE, STATE_TEXT, 409)
    return None


async def _part[T](
    request: Request, name: str, label: str, loader: Callable[[AsyncSession], Awaitable[T]]
) -> Section[T]:
    async def run() -> T:
        async with sessions(request)() as session:
            return await loader(session)

    return await load_section(name, label, run)


def _uuid(raw: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(raw) if raw else None
    except ValueError:
        return None


def _href(path: str = LIST_PATH, **params: str) -> str:
    query = urlencode([(key, value) for key, value in params.items() if value])
    return f"{path}?{query}" if query else path


def control_tokens(principal: Principal, detail: TourDetail | None) -> dict[str, str]:
    """A new one-time action token per control form of the shown tour: "<tour>:<control>" for
    the tour, "<gap>:<control>" for each open gap (the use case decides what is possible)."""
    if detail is None:
        return {}
    keys = [f"{detail.row.id}:{name}" for name in CONTROLS]
    keys += [f"{gap.id}:{name}" for gap in detail.gaps for name in GAP_CONTROLS]
    return {key: action_token(principal.token, key) for key in keys}


def _detail_context(detail: TourDetail | None, now: Any) -> dict[str, Any]:
    if detail is None:
        return {"detail": None}
    row = detail.row
    return {
        "detail": detail,
        "detail_vehicle": vehicle_type(row.vehicle_class, row.body_type),
        "detail_card": tour_card(row, now, row.id),
        "detail_source": SOURCE.get(row.source, row.source),
        "steps": steps(detail, now),
        "gaps": [gap_view(gap) for gap in detail.gaps],
        "hits": [hit_view(number, hit) for number, hit in enumerate(detail.hits, start=1)],
        "map": tour_map(detail),
        "gap_choice": gap_choice(detail),
        "gaps_standard": detail.row.gap_types is None,
        "return_choice": return_choice(detail),
    }


async def _render(
    request: Request,
    principal: Principal,
    rights: Rights,
    *,
    selected: uuid.UUID | None = None,
    new: NewPanel | None = None,
    form: TourFormView | None = None,
    status_code: int = 200,
) -> Response:
    now = clock(request).now()
    finished = request.query_params.get("alle") == "1"
    selected = selected or _uuid(request.query_params.get("tour"))

    async def rows(session: AsyncSession) -> list[TourRow]:
        return await tour_views.list_tours(session, finished=finished)

    tours = await _part(request, "tours", "Die Haupttouren", rows)
    listed = tours.value or []
    if selected is None and listed:
        selected = listed[0].id
    chosen = selected

    async def detail(session: AsyncSession) -> TourDetail | None:
        if chosen is None:
            return None
        return await tour_views.tour_detail(session, clock(request), chosen)

    detail_section = await _part(request, "detail", "Die Tourdaten", detail)
    idle = await _part(request, "idle", "Die Fahrzeuge", tour_views.vehicles_without_tour)
    return page(
        request,
        "touren.html",
        principal,
        status_code=status_code,
        path=LIST_PATH,
        rights=rights,
        tours_section=tours,
        cards=[tour_card(row, now, chosen) for row in listed],
        finished=finished,
        detail_section=detail_section,
        idle_section=idle,
        idle=idle.value or [],
        new=new,
        form=form,
        form_error=INVALID_FORM if form is not None and form.errors else None,
        lookup_ready=request.app.state.freight_search is not None,
        toast=TOASTS.get(request.query_params.get("art") or ""),
        gap_error=GAP_ERROR if request.query_params.get("luecken") == "leer" else None,
        place=place,
        control_tokens=control_tokens(principal, detail_section.value),
        **_detail_context(detail_section.value, now),
    )


async def _vehicles(request: Request) -> list[VehicleChoice]:
    async with _transaction(request) as session:
        return await tour_views.vehicle_choices(session)


async def _new_form(
    request: Request,
    values: dict[str, str],
    errors: dict[str, str] | None = None,
) -> TourFormView:
    choices = await _vehicles(request)
    return TourFormView(
        action=LIST_PATH,
        title="Neue Haupttour anlegen",
        submit="Bestätigen & Suche starten",
        values=values,
        errors=errors or {},
        vehicles=vehicle_options(choices),
    )


@router.get(LIST_PATH, response_class=HTMLResponse)
async def tour_list(request: Request, principal: SignedIn) -> Response:
    rights = await _open(request, principal)
    if rights is None:
        return _message(request, principal, DENIED_TITLE, DENIED_TEXT, 403)
    return await _render(request, principal, rights)


@router.get(f"{LIST_PATH}/neu", response_class=HTMLResponse)
async def tour_new(request: Request, principal: SignedIn) -> Response:
    async with _transaction(request) as session:
        if not await may_open(
            session,
            clock(request),
            principal.person_id,
            (AdminAction.TOUR_ANLEGEN,),
            page=request.url.path,
        ):
            return _message(request, principal, DENIED_TITLE, DENIED_TEXT, 403)
        rights = await _rights(session, principal.person_id)
    use_form = request.query_params.get("formular") == "1"
    if not use_form and request.app.state.freight_search is not None:
        return await _render(request, principal, rights, new=NewPanel(step="nummer"))
    values = {**EMPTY_FORM, "vehicle_id": request.query_params.get("fahrzeug") or ""}
    message = None if use_form else NO_LOOKUP
    return await _render(
        request,
        principal,
        rights,
        new=NewPanel(step="formular", message=message),
        form=await _new_form(request, values),
    )


def _summary(number: str, result: tour_actions.LookupResult) -> OfferSummary | None:
    offer = result.offer
    if offer is None:
        return None
    return OfferSummary(
        number=number,
        pickup=place(offer.pickup_location),
        delivery=place(offer.delivery_location),
        pickup_window=window(offer.pickup_window_start, offer.pickup_window_end),
        delivery_window=window(offer.delivery_window_start, offer.delivery_window_end),
        free_text=offer.free_text,
    )


@router.post(f"{LIST_PATH}/abruf")
async def tour_lookup(request: Request, principal: SignedIn) -> Response:
    form = await read_form_data(request)
    check_csrf(principal, form)
    number = form.get("angebot") or ""
    search: FreightSearch | None = request.app.state.freight_search
    if search is None:
        return redirect(_href(f"{LIST_PATH}/neu", formular="1"))
    async with _transaction(request) as session:
        result = await tour_actions.lookup(
            session, clock(request), principal.person_id, search, number
        )
        rights = await _rights(session, principal.person_id)
    if result.outcome is Outcome.DENIED:
        return _message(request, principal, DENIED_TITLE, DENIED_TEXT, 403)
    if result.outcome is not Outcome.SAVED or result.offer is None:
        text = result.errors.get("angebot") or LOOKUP_TEXTS.get(result.outcome)
        status = 422 if result.outcome is Outcome.INVALID else 200
        panel = NewPanel(step="nummer", number=result.number, message=text)
        return await _render(request, principal, rights, new=panel, status_code=status)
    values = {**form_from_offer(result.offer), "vehicle_id": ""}
    panel = NewPanel(step="formular", number=result.number, offer=_summary(result.number, result))
    return await _render(
        request, principal, rights, new=panel, form=await _new_form(request, values)
    )


@router.post(LIST_PATH)
async def tour_create(request: Request, principal: SignedIn) -> Response:
    form = await read_form_data(request, max_fields=FORM_FIELDS)
    check_csrf(principal, form)
    data, errors = parse_tour_form(form)
    async with _transaction(request) as session:
        result = await tour_actions.create(
            session, clock(request), principal.person_id, data, errors
        )
        rights = await _rights(session, principal.person_id)
    refused = _refused(request, principal, result.outcome)
    if refused is not None:
        return refused
    if result.outcome is Outcome.INVALID:
        panel = NewPanel(step="formular")
        view = await _new_form(request, submitted_values(form), result.errors)
        return await _render(request, principal, rights, new=panel, form=view, status_code=422)
    tour_id = str(result.tour_id)
    return redirect(_href(tour=tour_id, art="neu"))


async def _edit_form(
    request: Request,
    tour_id: uuid.UUID,
    values: dict[str, str],
    errors: dict[str, str] | None = None,
    current: uuid.UUID | None = None,
) -> TourFormView:
    choices = await _vehicles(request)
    return TourFormView(
        action=f"{LIST_PATH}/{tour_id}",
        title="Haupttour ändern",
        submit="Speichern & neu suchen",
        values=values,
        errors=errors or {},
        vehicles=vehicle_options(choices, current),
    )


@router.get(f"{LIST_PATH}/{{tour_id}}/aendern", response_class=HTMLResponse)
async def tour_edit(request: Request, principal: SignedIn, tour_id: str) -> Response:
    async with _transaction(request) as session:
        if not await may_open(
            session,
            clock(request),
            principal.person_id,
            (AdminAction.TOUR_AENDERN,),
            page=request.url.path,
        ):
            return _message(request, principal, DENIED_TITLE, DENIED_TEXT, 403)
        rights = await _rights(session, principal.person_id)
        key = _uuid(tour_id)
        detail = await tour_views.tour_detail(session, clock(request), key) if key else None
    if detail is None or key is None:
        return _message(request, principal, NOT_FOUND_TITLE, NOT_FOUND_TEXT, 404)
    view = await _edit_form(request, key, form_from_tour(detail), current=detail.row.vehicle_id)
    return await _render(request, principal, rights, selected=key, form=view)


@router.post(f"{LIST_PATH}/{{tour_id}}")
async def tour_update(request: Request, principal: SignedIn, tour_id: str) -> Response:
    form = await read_form_data(request, max_fields=FORM_FIELDS)
    check_csrf(principal, form)
    key = _uuid(tour_id)
    if key is None:
        return _message(request, principal, NOT_FOUND_TITLE, NOT_FOUND_TEXT, 404)
    data, errors = parse_tour_form(form)
    async with _transaction(request) as session:
        result = await tour_actions.change(
            session, clock(request), principal.person_id, key, data, errors
        )
        rights = await _rights(session, principal.person_id)
    refused = _refused(request, principal, result.outcome)
    if refused is not None:
        return refused
    if result.outcome is Outcome.INVALID:
        view = await _edit_form(
            request, key, submitted_values(form), result.errors, _uuid(form.get("vehicle_id"))
        )
        return await _render(request, principal, rights, selected=key, form=view, status_code=422)
    kind = "gespeichert" if result.outcome is Outcome.SAVED else "unveraendert"
    return redirect(_href(tour=str(key), art=kind))


def _gap_types(values: list[str]) -> tuple[GapType, ...] | None:
    """The chosen gap types; anything not offered by the form is a manipulated form."""
    allowed = {gap_type.value for gap_type in TOUR_GAP_TYPES}
    if any(value not in allowed for value in values):
        raise FormRejected
    return tuple(GapType(value) for value in values)


@router.post(f"{LIST_PATH}/{{tour_id}}/luecken")
async def tour_gaps(request: Request, principal: SignedIn, tour_id: str) -> Response:
    form = await read_form_data(request)
    check_csrf(principal, form)
    mode = form.get("auswahl")
    if mode not in ("standard", "eigene"):
        raise FormRejected
    key = _uuid(tour_id)
    if key is None:
        return _message(request, principal, NOT_FOUND_TITLE, NOT_FOUND_TEXT, 404)
    chosen = None if mode == "standard" else _gap_types(form.getlist("luecke"))
    async with _transaction(request) as session:
        result = await tour_actions.choose_gaps(
            session, clock(request), principal.person_id, key, chosen
        )
    refused = _refused(request, principal, result.outcome)
    if refused is not None:
        return refused
    if result.outcome is Outcome.INVALID:
        return redirect(_href(tour=str(key), luecken="leer"))
    kind = "luecken" if result.outcome is Outcome.SAVED else "unveraendert"
    return redirect(_href(tour=str(key), art=kind))


@router.post(f"{LIST_PATH}/{{tour_id}}/rueckfahrt")
async def tour_return(request: Request, principal: SignedIn, tour_id: str) -> Response:
    form = await read_form_data(request)
    check_csrf(principal, form)
    choices = {value: choice for value, choice, _label in RETURN_CHOICES}
    wanted = form.get("rueckfahrt") or ""
    if wanted not in choices:
        raise FormRejected  # a value the form does not offer
    key = _uuid(tour_id)
    if key is None:
        return _message(request, principal, NOT_FOUND_TITLE, NOT_FOUND_TEXT, 404)
    async with _transaction(request) as session:
        result = await tour_actions.choose_return(
            session, clock(request), principal.person_id, key, choices[wanted]
        )
    refused = _refused(request, principal, result.outcome)
    if refused is not None:
        return refused
    kind = "rueckfahrt" if result.outcome is Outcome.SAVED else "unveraendert"
    return redirect(_href(tour=str(key), art=kind))


@router.post(f"{LIST_PATH}/{{tour_id}}/stornieren")
async def tour_cancel(request: Request, principal: SignedIn, tour_id: str) -> Response:
    form = await read_form_data(request)
    check_csrf(principal, form)
    key = _uuid(tour_id)
    if key is None:
        return _message(request, principal, NOT_FOUND_TITLE, NOT_FOUND_TEXT, 404)
    async with _transaction(request) as session:
        result = await tour_actions.cancel(session, clock(request), principal.person_id, key)
    refused = _refused(request, principal, result.outcome)
    if refused is not None:
        return refused
    return redirect(_href(tour=str(key), art="storniert", alle="1"))


def _control_answer(
    request: Request,
    principal: Principal,
    result: tour_control.ControlResult,
    wanted: TourControl,
    tour_id: uuid.UUID,
) -> Response:
    """The page after a control: a refusal as a message page, otherwise back to the tour with a
    short note (post/redirect/get)."""
    if result.result is ActionResult.DENIED:
        if result.reason == tour_control.INVALID_TOKEN:
            return _message(request, principal, FOREIGN_TITLE, FOREIGN_TEXT, 403)
        if result.reason == TARGET:
            return _message(request, principal, NOT_FOUND_TITLE, NOT_FOUND_TEXT, 404)
        return _message(request, principal, DENIED_TITLE, DENIED_TEXT, 403)
    art = {
        ActionResult.APPLIED: CONTROL_APPLIED[wanted],
        ActionResult.DUPLICATE: "doppelt",
        ActionResult.INVALID_STATE: CONTROL_INVALID.get(result.reason or "", "schon-erledigt"),
    }[result.result]
    return redirect(_href(tour=str(result.tour_id or tour_id), art=art))


async def _run_control(
    request: Request,
    principal: Principal,
    wanted: TourControl,
    target_id: uuid.UUID,
    token_key: str,
    presented: str | None,
) -> tour_control.ControlResult:
    one_time = action_token_key(principal.token, token_key, presented)
    try:
        return await tour_control.from_web(
            sessions(request), clock(request), principal.person_id, wanted, target_id, one_time
        )
    except DATABASE_ERRORS as error:
        log.warning("tour control without database", error=type(error).__name__)
        raise DataUnavailable from error


@router.post(f"{LIST_PATH}/{{tour_id}}/steuerung")
async def tour_control_post(request: Request, principal: SignedIn, tour_id: str) -> Response:
    form = await read_form_data(request)
    check_csrf(principal, form)
    name = form.get("aktion") or ""
    wanted = CONTROLS.get(name)
    if wanted is None:
        raise FormRejected  # a control the page does not offer
    key = _uuid(tour_id)
    if key is None:
        return _message(request, principal, NOT_FOUND_TITLE, NOT_FOUND_TEXT, 404)
    result = await _run_control(
        request, principal, wanted, key, f"{key}:{name}", form.get("aktion_token")
    )
    return _control_answer(request, principal, result, wanted, key)


@router.post(f"{LIST_PATH}/{{tour_id}}/luecken/{{gap_id}}/suche")
async def gap_search_post(
    request: Request, principal: SignedIn, tour_id: str, gap_id: str
) -> Response:
    form = await read_form_data(request)
    check_csrf(principal, form)
    name = form.get("aktion") or ""
    wanted = GAP_CONTROLS.get(name)
    if wanted is None:
        raise FormRejected
    tour_key, gap_key = _uuid(tour_id), _uuid(gap_id)
    if tour_key is None or gap_key is None:
        return _message(request, principal, NOT_FOUND_TITLE, NOT_FOUND_TEXT, 404)
    result = await _run_control(
        request, principal, wanted, gap_key, f"{gap_key}:{name}", form.get("aktion_token")
    )
    return _control_answer(request, principal, result, wanted, tour_key)
