"""The vehicle pages of the web app (WP 2.2; mockup "Fahrzeuge"; ARCHITECTURE 24.2).

    GET  /fahrzeuge                 cards of all vehicles, filter by class (?klasse=VAN)
    GET  /fahrzeuge/neu             the same page with the form for a new vehicle
    POST /fahrzeuge                 create
    GET  /fahrzeuge/{id}            the same page with the form of one vehicle
    POST /fahrzeuge/{id}            change
    POST /fahrzeuge/{id}/aktiv      switch on or off (aktiv=ja|nein)

The list needs one of the rights FAHRZEUG_ANLEGEN or FAHRZEUG_AENDERN, the forms their own
right; a refusal is audited (worker.vehicles). After a change the browser is sent to the list
(post/redirect/get) with a short note like in the mockup. The list and the tours load as
separate parts: if one fails, the page shows a note with a reload symbol there (J70).
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.persons.permissions import check_person_permission
from dispo_assistent.persons.schemas import AdminAction
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.vehicles.schemas import LIST_EQUIPMENT, VehicleClass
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
from dispo_assistent.web.vehicle_form import (
    BODY_TYPE_LABELS,
    EQUIPMENT_LABELS,
    FILTER_LABELS,
    VEHICLE_CLASS_LABELS,
    WEEKDAYS_LONG,
    form_values,
    parse_vehicle_form,
    submitted_values,
    vehicle_card,
)
from dispo_assistent.worker import vehicles as vehicle_cases
from dispo_assistent.worker.vehicles import Outcome

LIST_PATH = "/fahrzeuge"
VIEW_RIGHTS = (AdminAction.FAHRZEUG_ANLEGEN, AdminAction.FAHRZEUG_AENDERN)
FORM_FIELDS = 40  # csrf, 30 fields, up to 5 equipment items and 7 working days
TOASTS = {
    "neu": "{plate} angelegt",
    "gespeichert": "{plate} gespeichert",
    "unveraendert": "{plate}: keine Änderung",
    "aktiviert": "{plate} aktiviert – Suche läuft wieder",
    "deaktiviert": "{plate} deaktiviert – Suche pausiert",
}
DENIED_TITLE = "Nicht berechtigt"
DENIED_TEXT = (
    "Für diese Seite fehlt deinem Konto das Recht. Der Admin kann es in der Rechtetabelle vergeben."
)
NOT_FOUND_TITLE = "Fahrzeug nicht gefunden"
NOT_FOUND_TEXT = "Dieses Fahrzeug gibt es nicht (mehr)."
INVALID_FORM = "Bitte die markierten Felder prüfen."

router = APIRouter()


@dataclass(frozen=True)
class Rights:
    create: bool
    change: bool


@dataclass(frozen=True)
class FilterLink:
    label: str
    href: str
    count: int
    active: bool


@dataclass(frozen=True)
class VehicleFormView:
    action: str
    title: str
    values: dict[str, Any]
    errors: dict[str, str]


@asynccontextmanager
async def _transaction(request: Request) -> AsyncIterator[AsyncSession]:
    """One transaction; a database that does not answer becomes the 503 page (J70)."""
    try:
        async with sessions(request)() as session, session.begin():
            yield session
    except IntegrityError:
        raise  # a plate saved twice in the same moment: the 500 page offers a reload
    except DATABASE_ERRORS as error:
        log.warning("vehicle page without database", error=type(error).__name__)
        raise DataUnavailable from error


async def _rights(session: AsyncSession, person_id: uuid.UUID) -> Rights:
    create = await check_person_permission(session, person_id, AdminAction.FAHRZEUG_ANLEGEN)
    change = await check_person_permission(session, person_id, AdminAction.FAHRZEUG_AENDERN)
    return Rights(create=create.allowed, change=change.allowed)


async def _open(
    request: Request, principal: Principal, required: Sequence[AdminAction]
) -> Rights | None:
    """The rights of the person, or None (audited) without any of `required`."""
    async with _transaction(request) as session:
        if not await vehicle_cases.may_open(
            session, clock(request), principal.person_id, required, page=request.url.path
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
        back_label="Zu den Fahrzeugen",
    )


def _denied(request: Request, principal: Principal) -> Response:
    return _message(request, principal, DENIED_TITLE, DENIED_TEXT, 403)


def _not_found(request: Request, principal: Principal) -> Response:
    return _message(request, principal, NOT_FOUND_TITLE, NOT_FOUND_TEXT, 404)


async def _part[T](
    request: Request, name: str, label: str, loader: Callable[[AsyncSession], Awaitable[T]]
) -> Section[T]:
    async def run() -> T:
        async with sessions(request)() as session:
            return await loader(session)

    return await load_section(name, label, run)


def _klasse(value: str | None) -> str | None:
    return value if value in VehicleClass.__members__ else None


def _list_href(klasse: str | None, **params: str) -> str:
    query = urlencode([*([("klasse", klasse)] if klasse else []), *params.items()])
    return f"{LIST_PATH}?{query}" if query else LIST_PATH


def _filters(vehicles: list[Vehicle], klasse: str | None) -> list[FilterLink]:
    links = [FilterLink("Alle", LIST_PATH, len(vehicles), klasse is None)]
    for vehicle_class, label in FILTER_LABELS.items():
        links.append(
            FilterLink(
                label,
                _list_href(vehicle_class.value),
                sum(1 for v in vehicles if v.vehicle_class == vehicle_class.value),
                klasse == vehicle_class.value,
            )
        )
    return links


def _toast(vehicles: list[Vehicle], saved: str | None, kind: str | None) -> str | None:
    if saved is None or kind not in TOASTS:
        return None
    plate = next((v.plate for v in vehicles if str(v.id) == saved), None)
    return TOASTS[kind].format(plate=plate) if plate is not None else None


async def _render(
    request: Request,
    principal: Principal,
    rights: Rights,
    *,
    form: VehicleFormView | None = None,
    status_code: int = 200,
) -> Response:
    klasse = _klasse(request.query_params.get("klasse"))
    vehicles = await _part(request, "vehicles", "Die Fahrzeuge", vehicle_cases.list_vehicles)
    tours = await _part(request, "tours", "Die Haupttouren", vehicle_cases.active_tour_counts)
    every = vehicles.value or []
    counts = tours.value
    cards = [
        vehicle_card(v, None if counts is None else counts.get(v.id, 0))
        for v in every
        if klasse is None or v.vehicle_class == klasse
    ]
    return page(
        request,
        "fahrzeuge.html",
        principal,
        status_code=status_code,
        path=LIST_PATH,
        rights=rights,
        form=form,
        form_error=INVALID_FORM if form is not None and form.errors else None,
        vehicles_section=vehicles,
        tours_section=tours,
        cards=cards,
        total=len(every),
        filters=_filters(every, klasse),
        klasse=klasse,
        toast=_toast(
            every, request.query_params.get("gespeichert"), request.query_params.get("art")
        ),
        class_options=list(VEHICLE_CLASS_LABELS.items()),
        body_options=list(BODY_TYPE_LABELS.items()),
        equipment_options=[(item, EQUIPMENT_LABELS[item]) for item in LIST_EQUIPMENT],
        weekdays=list(enumerate(WEEKDAYS_LONG, start=1)),
    )


def _vehicle_id(raw: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(raw)
    except ValueError:
        return None


@router.get(LIST_PATH, response_class=HTMLResponse)
async def vehicle_list(request: Request, principal: SignedIn) -> Response:
    rights = await _open(request, principal, VIEW_RIGHTS)
    if rights is None:
        return _denied(request, principal)
    return await _render(request, principal, rights)


@router.get(f"{LIST_PATH}/neu", response_class=HTMLResponse)
async def vehicle_new(request: Request, principal: SignedIn) -> Response:
    rights = await _open(request, principal, (AdminAction.FAHRZEUG_ANLEGEN,))
    if rights is None:
        return _denied(request, principal)
    form = VehicleFormView(LIST_PATH, "Neues Fahrzeug", form_values(None), {})
    return await _render(request, principal, rights, form=form)


@router.post(LIST_PATH)
async def vehicle_create(request: Request, principal: SignedIn) -> Response:
    form = await read_form_data(request, max_fields=FORM_FIELDS)
    check_csrf(principal, form)
    data, errors = parse_vehicle_form(form)
    async with _transaction(request) as session:
        result = await vehicle_cases.create(
            session, clock(request), principal.person_id, data, errors
        )
        rights = await _rights(session, principal.person_id)
    if result.outcome is Outcome.DENIED:
        return _denied(request, principal)
    if result.outcome is Outcome.INVALID:
        view = VehicleFormView(LIST_PATH, "Neues Fahrzeug", submitted_values(form), result.errors)
        return await _render(request, principal, rights, form=view, status_code=422)
    return redirect(_list_href(None, gespeichert=str(result.vehicle_id), art="neu"))


@router.get(f"{LIST_PATH}/{{vehicle_id}}", response_class=HTMLResponse)
async def vehicle_edit(request: Request, principal: SignedIn, vehicle_id: str) -> Response:
    rights = await _open(request, principal, (AdminAction.FAHRZEUG_AENDERN,))
    if rights is None:
        return _denied(request, principal)
    key = _vehicle_id(vehicle_id)
    async with _transaction(request) as session:
        vehicle = await vehicle_cases.get_vehicle(session, key) if key is not None else None
        if vehicle is None:
            return _not_found(request, principal)
        view = VehicleFormView(
            f"{LIST_PATH}/{vehicle.id}", f"{vehicle.plate} ändern", form_values(vehicle), {}
        )
    return await _render(request, principal, rights, form=view)


@router.post(f"{LIST_PATH}/{{vehicle_id}}")
async def vehicle_update(request: Request, principal: SignedIn, vehicle_id: str) -> Response:
    form = await read_form_data(request, max_fields=FORM_FIELDS)
    check_csrf(principal, form)
    key = _vehicle_id(vehicle_id)
    if key is None:
        return _not_found(request, principal)
    data, errors = parse_vehicle_form(form)
    async with _transaction(request) as session:
        result = await vehicle_cases.update(
            session, clock(request), principal.person_id, key, data, errors
        )
        rights = await _rights(session, principal.person_id)
    if result.outcome is Outcome.DENIED:
        return _denied(request, principal)
    if result.outcome is Outcome.NOT_FOUND:
        return _not_found(request, principal)
    if result.outcome is Outcome.INVALID:
        title = f"{form.get('plate') or 'Fahrzeug'} ändern"
        view = VehicleFormView(f"{LIST_PATH}/{key}", title, submitted_values(form), result.errors)
        return await _render(request, principal, rights, form=view, status_code=422)
    kind = "gespeichert" if result.outcome is Outcome.SAVED else "unveraendert"
    return redirect(_list_href(None, gespeichert=str(key), art=kind))


@router.post(f"{LIST_PATH}/{{vehicle_id}}/aktiv")
async def vehicle_switch(request: Request, principal: SignedIn, vehicle_id: str) -> Response:
    form = await read_form_data(request)
    check_csrf(principal, form)
    wanted = form.get("aktiv")
    if wanted not in ("ja", "nein"):
        raise FormRejected
    key = _vehicle_id(vehicle_id)
    if key is None:
        return _not_found(request, principal)
    async with _transaction(request) as session:
        result = await vehicle_cases.set_active(
            session, clock(request), principal.person_id, key, active=wanted == "ja"
        )
    if result.outcome is Outcome.DENIED:
        return _denied(request, principal)
    if result.outcome is Outcome.NOT_FOUND:
        return _not_found(request, principal)
    kind = (
        ("aktiviert" if wanted == "ja" else "deaktiviert")
        if result.outcome is Outcome.SAVED
        else "unveraendert"
    )
    return redirect(_list_href(_klasse(form.get("klasse")), gespeichert=str(key), art=kind))
