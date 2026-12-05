"""The settings page of the web app (WP 2.8; mockup "Einstellungen"; ARCHITECTURE
24.2, 24.3; J82 to J87).

    GET  /einstellungen                           values for all vehicles; ?fuer=fahrzeug:<id> or
                                                  ?fuer=tour:<id> shows and changes one scope
    POST /einstellungen                           save (post/redirect/get with a note)
    POST /einstellungen/vorschau                  preview of buffer, detour and corridor; stores
                                                  nothing
    POST /einstellungen/exchange                   connection test, read only (RULES.md rule 1)
    GET  /einstellungen/konten/neu                the page with the form of a new account
    POST /einstellungen/konten                    create
    GET  /einstellungen/konten/{id}/passwort      the page with the form of a new password
    POST /einstellungen/konten/{id}/passwort      reset (active account) or reactivate (J83, J85)
    POST /einstellungen/konten/{id}/deaktivieren  deactivate (J84)

The page needs one of EINSTELLUNG_AENDERN, KONTO_ANLEGEN, KONTO_DEAKTIVIEREN or
PASSWORT_ZURUECKSETZEN; every action checks its own right again (worker.setting_changes,
web.account_admin). The values, the choice of scope, the accounts and the exchange state load as
separate parts: if one fails, the page shows a note with a reload symbol there (J70). The
exchange environment is only shown; switching it stays configuration on the server.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import ImmutableMultiDict

from dispo_assistent.core.config import Settings
from dispo_assistent.core.errors import AdapterError
from dispo_assistent.core.localtime import LOCAL_TIMEZONE
from dispo_assistent.exchange.protocols import FreightSearch
from dispo_assistent.matching.preview import PreviewChange
from dispo_assistent.matching.schemas import CandidateStatus as S
from dispo_assistent.persons.models import Person
from dispo_assistent.persons.permissions import check_person_permission
from dispo_assistent.persons.schemas import AdminAction
from dispo_assistent.search.models import SearchRun
from dispo_assistent.settings.defaults import DefaultEntry, load_defaults
from dispo_assistent.settings.schemas import SettingScope
from dispo_assistent.settings.service import SettingsService
from dispo_assistent.tours.models import Tour, TourStop
from dispo_assistent.tours.status import PLANNED_STATUSES
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.web import account_admin as accounts
from dispo_assistent.web.account_admin import AccountResult, AccountRow, NewAccount
from dispo_assistent.web.auth import Principal
from dispo_assistent.web.common import (
    DATABASE_ERRORS,
    DataUnavailable,
    SignedIn,
    check_csrf,
    clock,
    log,
    page,
    read_form,
    read_form_data,
    redirect,
    sessions,
)
from dispo_assistent.web.models import WebUser
from dispo_assistent.web.pages import initials
from dispo_assistent.web.sections import Section, load_section
from dispo_assistent.web.security import SESSION_COOKIE
from dispo_assistent.web.settings_form import GAP_TYPE_LABELS as GAP_LABELS
from dispo_assistent.web.settings_form import (
    GROUPS,
    OWN,
    SPECS,
    WEEKDAYS,
    FieldSpec,
    Group,
    Kind,
    display,
    editable,
    input_value,
    parse_settings_form,
    submitted_value,
)
from dispo_assistent.web.tour_view import city
from dispo_assistent.worker import setting_changes as changes
from dispo_assistent.worker.setting_changes import Target, value_in_scope
from dispo_assistent.worker.setting_preview import (
    PREVIEW_KEYS,
    BufferExample,
    PreviewResult,
    buffer_example,
    preview,
)
from dispo_assistent.worker.web_actions import Outcome, allowed, may_open

PATH = "/einstellungen"
ACCOUNTS = f"{PATH}/konten"
PAGE_RIGHTS = (
    AdminAction.EINSTELLUNG_AENDERN,
    AdminAction.KONTO_ANLEGEN,
    AdminAction.KONTO_DEAKTIVIEREN,
    AdminAction.PASSWORT_ZURUECKSETZEN,
)
FORM_FIELDS = 80  # csrf, scope, 19 values, 7 working days, 5 gap types, weights, "eigen"
SCOPE_ALL = "alle"
DENIED_TITLE = "Nicht berechtigt"
DENIED_TEXT = (
    "Für diese Seite fehlt deinem Konto das Recht. Der Admin kann es in der Rechtetabelle vergeben."
)
NOT_FOUND_TITLE = "Nicht gefunden"
NOT_FOUND_TEXT = "Dieses Fahrzeug, diese Tour oder dieses Konto gibt es nicht (mehr)."
INVALID_FORM = "Bitte die markierten Felder prüfen; gespeichert wurde nichts."
REFUSED = {
    accounts.OWN_ACCOUNT: "Das eigene Konto kann man nicht deaktivieren.",
    accounts.LAST_ADMIN: (
        "Das ist das letzte aktive Admin-Konto. Ohne es käme niemand mehr in die Web-App."
    ),
    accounts.INACTIVE: "Dieses Konto ist schon deaktiviert.",
    accounts.ACTIVE: "Dieses Konto ist aktiv; es braucht kein Wieder-Aktivieren.",
    accounts.PERSON_INACTIVE: "Die Person dieses Kontos ist nicht mehr aktiv.",
}
TOASTS = {
    "gespeichert": "Einstellungen gespeichert – gelten ab dem nächsten Suchlauf",
    "luecken": "Einstellungen gespeichert – Lücken neu berechnet, die Suche läuft gleich",
    "unveraendert": "Keine Änderung – alle Werte waren schon so",
    "angelegt": "Konto „{name}“ angelegt",
    "deaktiviert": "Konto „{name}“ deaktiviert – alle Sitzungen beendet",
    "passwort": "Neues Passwort für „{name}“ gesetzt – alle Sitzungen beendet",
    "aktiviert": "Konto „{name}“ wieder aktiviert",
}
CHANGE_LABELS = {
    PreviewChange.DROPPED: "fällt weg",
    PreviewChange.NEW: "neu als Treffer",
    PreviewChange.TO_REVIEW: "wird Prüffall",
    PreviewChange.TO_HIT: "wird Treffer",
    PreviewChange.OPEN: "offen",
}
SUMMARY = {
    PreviewChange.DROPPED: ("{n} angezeigte oder wartende Angebote fielen weg", "is-down"),
    PreviewChange.NEW: ("{n} verworfene Angebote kämen dazu", "is-up"),
    PreviewChange.TO_REVIEW: ("{n} Treffer würden Prüffälle", "is-down"),
    PreviewChange.TO_HIT: ("{n} Prüffälle würden Treffer", "is-up"),
    PreviewChange.OPEN: ("{n} offen: Route noch nicht berechnet", "is-open"),
}
PROVIDERS = {"mock": "Testdaten (Mock)", "official": "Frachtbörse"}
# The open statuses a preview row can have today (J86).
PREVIEW_STATUS = {
    S.GEMELDET.value: "angezeigt",
    S.ZURUECKGESTELLT.value: "zurückgestellt",
    S.BEREIT.value: "wartet auf Anzeige",
    S.VERWORFEN.value: "verworfen",
}

router = APIRouter()


# --- view objects ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Rights:
    settings: bool
    create: bool
    deactivate: bool
    reset: bool

    @property
    def accounts(self) -> bool:
        return self.create or self.deactivate or self.reset


@dataclass(frozen=True)
class ScopeOption:
    token: str
    label: str
    selected: bool


@dataclass(frozen=True)
class SettingView:
    spec: FieldSpec
    shown: str  # what applies here, as text
    origin: str  # "allgemein", "Fahrzeug" or "Tour"
    own: bool  # a value of its own in the chosen vehicle or tour
    placeholder: str | None  # the open question while the start value applies
    changed: str | None  # version, time and person of the value that applies
    editable: bool
    note: str | None  # why it cannot be changed here
    value: Any  # for the input
    inherited: str | None  # vehicle or tour: what applies without an own value
    error: str | None
    effective: Any = None  # the stored value that applies


@dataclass(frozen=True)
class GroupView:
    group: Group
    rows: tuple[SettingView, ...]


@dataclass(frozen=True)
class PreviewLine:
    plate: str
    tour: str
    route: str
    status: str
    change: str
    change_class: str
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class PreviewView:
    total: int
    summary: tuple[tuple[str, str], ...]
    lines: tuple[PreviewLine, ...]


@dataclass(frozen=True)
class BufferView:
    plate: str
    unloaded: str
    buffer: str
    start: str


@dataclass(frozen=True)
class ExchangeView:
    provider: str
    is_mock: bool
    last_run: str | None
    test: str | None
    test_ok: bool


@dataclass(frozen=True)
class AccountView:
    id: uuid.UUID
    username: str
    display_name: str
    initials: str
    role: str
    is_active: bool
    is_self: bool
    has_telegram: bool
    state: str  # "zuletzt aktiv: ...", "gesperrt bis ...", "deaktiviert"


@dataclass(frozen=True)
class AccountForm:
    kind: str  # "neu", "passwort", "aktivieren"
    action: str
    title: str
    values: Mapping[str, str]
    errors: Mapping[str, str]
    persons: Sequence[tuple[str, str]] = ()


@dataclass
class Page:
    """What a render needs beyond the loaded parts."""

    target: Target
    token: str
    submitted: ImmutableMultiDict[str, str] | None = None
    errors: Mapping[str, str] = field(default_factory=dict)
    form_error: str | None = None
    preview: PreviewView | None = None
    example: BufferExample | None = None
    exchange_test: tuple[str, bool] | None = None
    account_form: AccountForm | None = None
    account_error: str | None = None
    toast: str | None = None
    status_code: int = 200


# --- helpers ----------------------------------------------------------------------------------


def _local(moment: Any, pattern: str = "%d.%m. %H:%M") -> str:
    return str(moment.astimezone(LOCAL_TIMEZONE).strftime(pattern))


def _parse_target(token: str | None) -> Target | None:
    """`alle`, `fahrzeug:<id>` or `tour:<id>`; None for anything else."""
    if not token or token == SCOPE_ALL:
        return Target()
    kind, _, raw = token.partition(":")
    scope = {"fahrzeug": SettingScope.VEHICLE, "tour": SettingScope.TOUR}.get(kind)
    try:
        scope_id = uuid.UUID(raw)
    except ValueError:
        return None
    return Target(scope, scope_id) if scope is not None else None


def _token(target: Target) -> str:
    if target.scope is SettingScope.GLOBAL:
        return SCOPE_ALL
    kind = "fahrzeug" if target.scope is SettingScope.VEHICLE else "tour"
    return f"{kind}:{target.scope_id}"


def _href(target: Target, **params: str) -> str:
    query = [("fuer", _token(target))] if target.scope is not SettingScope.GLOBAL else []
    query += list(params.items())
    return f"{PATH}?{urlencode(query)}" if query else PATH


def _id(raw: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(raw)
    except ValueError:
        return None


@asynccontextmanager
async def _transaction(request: Request) -> AsyncIterator[AsyncSession]:
    """One transaction; a database that does not answer becomes the 503 page (J70)."""
    try:
        async with sessions(request)() as session, session.begin():
            yield session
    except DATABASE_ERRORS as error:
        log.warning("settings page without database", error=type(error).__name__)
        raise DataUnavailable from error


async def _part[T](
    request: Request, name: str, label: str, loader: Callable[[AsyncSession], Awaitable[T]]
) -> Section[T]:
    async def run() -> T:
        async with sessions(request)() as session:
            return await loader(session)

    return await load_section(name, label, run)


async def _rights(session: AsyncSession, person_id: uuid.UUID) -> Rights:
    async def has(action: AdminAction) -> bool:
        return (await check_person_permission(session, person_id, action)).allowed

    return Rights(
        settings=await has(AdminAction.EINSTELLUNG_AENDERN),
        create=await has(AdminAction.KONTO_ANLEGEN),
        deactivate=await has(AdminAction.KONTO_DEAKTIVIEREN),
        reset=await has(AdminAction.PASSWORT_ZURUECKSETZEN),
    )


async def _open(request: Request, principal: Principal) -> Rights | None:
    async with _transaction(request) as session:
        if not await may_open(
            session, clock(request), principal.person_id, PAGE_RIGHTS, page=request.url.path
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
        path=PATH,
        title=title,
        message=text,
        back_href=PATH,
        back_label="Zu den Einstellungen",
    )


def _denied(request: Request, principal: Principal) -> Response:
    return _message(request, principal, DENIED_TITLE, DENIED_TEXT, 403)


def _not_found(request: Request, principal: Principal) -> Response:
    return _message(request, principal, NOT_FOUND_TITLE, NOT_FOUND_TEXT, 404)


# --- loading the parts ---------------------------------------------------------------------------


async def _tour_labels(session: AsyncSession, tours: Sequence[Tour]) -> dict[uuid.UUID, str]:
    stops = (
        await session.scalars(
            select(TourStop)
            .where(TourStop.tour_id.in_([tour.id for tour in tours]))
            .order_by(TourStop.tour_id, TourStop.sequence)
        )
    ).all()
    places: dict[uuid.UUID, list[TourStop]] = {}
    for stop in stops:
        places.setdefault(stop.tour_id, []).append(stop)
    labels: dict[uuid.UUID, str] = {}
    for tour in tours:
        own = places.get(tour.id, [])
        if not own:
            labels[tour.id] = "Tour ohne Stopps"
            continue
        first, last = own[0], own[-1]
        when = first.window_start or first.window_end
        route = f"{_city(first.location)} → {_city(last.location)}"
        labels[tour.id] = f"{route} · {_local(when, '%d.%m.')}" if when else route
    return labels


def _city(location: Mapping[str, Any]) -> str:
    return str(location.get("city") or location.get("postal_code") or "unbekannt")


async def _scope_options(session: AsyncSession, target: Target) -> list[ScopeOption]:
    vehicles = (await session.scalars(select(Vehicle).order_by(Vehicle.plate))).all()
    tours = (
        await session.scalars(
            select(Tour)
            .where(Tour.status.in_([status.value for status in PLANNED_STATUSES]))
            .order_by(Tour.vehicle_id, Tour.id)
        )
    ).all()
    labels = await _tour_labels(session, tours)
    plate = {vehicle.id: vehicle.plate for vehicle in vehicles}
    options = [
        ScopeOption(SCOPE_ALL, "Alle Fahrzeuge (allgemein)", target.scope is SettingScope.GLOBAL)
    ]
    for vehicle in vehicles:
        token = f"fahrzeug:{vehicle.id}"
        options.append(ScopeOption(token, f"Fahrzeug {vehicle.plate}", token == _token(target)))
    for tour in tours:
        token = f"tour:{tour.id}"
        name = f"Tour {plate.get(tour.vehicle_id, '')} · {labels[tour.id]}"
        options.append(ScopeOption(token, name, token == _token(target)))
    return options


async def _scope_ids(session: AsyncSession, target: Target) -> dict[str, uuid.UUID | None]:
    if target.scope is SettingScope.TOUR:
        tour = await session.get(Tour, target.scope_id)
        return {"vehicle_id": tour.vehicle_id if tour else None, "tour_id": target.scope_id}
    return {"vehicle_id": target.vehicle_id, "tour_id": None}


@dataclass(frozen=True)
class _Loaded:
    value: Any
    scope: SettingScope
    version: int
    changed_by: uuid.UUID | None
    valid_from: Any
    own: Any  # the own value in the chosen vehicle or tour (None: none)
    general: Any  # what applies without it


async def _load_values(session: AsyncSession, request: Request, target: Target) -> dict[str, Any]:
    service = SettingsService(session, clock(request))
    ids = await _scope_ids(session, target)
    loaded: dict[str, _Loaded] = {}
    for spec in SPECS:
        found = await service.require(spec.key, **ids)
        own = None
        general = found.value
        if target.scope is not SettingScope.GLOBAL:
            row = await value_in_scope(session, spec.key, target)
            own = row.value if row is not None else None
            if target.scope is SettingScope.TOUR:
                general = (await service.require(spec.key, vehicle_id=ids["vehicle_id"])).value
            else:
                general = (await service.require(spec.key)).value
        loaded[spec.key] = _Loaded(
            found.value,
            found.scope,
            found.version,
            found.changed_by,
            found.valid_from,
            own,
            general,
        )
    people = {row.changed_by for row in loaded.values() if row.changed_by is not None}
    names = {
        person.id: person.display_name
        for person in (await session.scalars(select(Person).where(Person.id.in_(people)))).all()
    }
    return {"loaded": loaded, "names": names, "version": await service.current_version()}


ORIGIN = {
    SettingScope.GLOBAL: "allgemein",
    SettingScope.VEHICLE: "Fahrzeug",
    SettingScope.TOUR: "Tour",
}


def _setting_views(
    values: Mapping[str, Any],
    defaults: Mapping[str, DefaultEntry] | None,
    page_state: Page,
    rights: Rights,
) -> list[GroupView]:
    loaded: Mapping[str, _Loaded] = values["loaded"]
    names: Mapping[uuid.UUID, str] = values["names"]
    scope = page_state.target.scope
    scoped = scope is not SettingScope.GLOBAL
    groups: list[GroupView] = []
    for group in GROUPS:
        rows: list[SettingView] = []
        for spec in (spec for spec in SPECS if spec.group == group.id):
            item = loaded[spec.key]
            can = rights.settings and editable(spec, scope)
            note = None
            if spec.kind is Kind.FIXED:
                note = "seit der Web-App ohne Wirkung (J65)"
            elif not editable(spec, scope):
                note = changes.scope_problem(spec.key, scope)
            entry = defaults.get(spec.key) if defaults is not None else None
            start_value = item.changed_by is None and item.scope is SettingScope.GLOBAL
            placeholder = (
                entry.frage if entry is not None and entry.platzhalter and start_value else None
            )
            if start_value:
                changed = f"Startwert · Version {item.version}"
            else:
                who = names.get(item.changed_by) if item.changed_by else None
                when = _local(item.valid_from) if item.valid_from else None
                changed = " · ".join(
                    part for part in (f"Version {item.version}", when, who) if part
                )
            if page_state.submitted is not None and can:
                value = submitted_value(spec, page_state.submitted)
            else:
                value = input_value(spec, item.own if scoped else item.value)
            rows.append(
                SettingView(
                    spec=spec,
                    shown=display(spec, item.value),
                    origin=ORIGIN[item.scope],
                    own=scoped and item.own is not None,
                    placeholder=placeholder,
                    changed=changed,
                    editable=can,
                    note=note,
                    value=value,
                    inherited=display(spec, item.general) if scoped else None,
                    error=page_state.errors.get(spec.key),
                    effective=item.value,
                )
            )
        groups.append(GroupView(group, tuple(rows)))
    return groups


async def _exchange(session: AsyncSession) -> str | None:
    run = await session.scalar(
        select(SearchRun).order_by(SearchRun.started_at.desc(), SearchRun.id.desc()).limit(1)
    )
    if run is None:
        return None
    text = _local(run.started_at)
    if run.finished_at is not None:
        millis = round((run.finished_at - run.started_at).total_seconds() * 1000)
        text += f" · {millis} ms"
    return text + (" · Fehler" if run.error else " · ok")


def _account_view(row: AccountRow, now: Any) -> AccountView:
    if not row.is_active:
        state = "deaktiviert"
    elif row.locked_until is not None and row.locked_until > now:
        state = f"gesperrt bis {_local(row.locked_until, '%H:%M')} nach Fehlversuchen"
    elif row.is_self:
        state = "zuletzt aktiv: gerade eben"
    elif row.last_seen is not None:
        state = f"zuletzt aktiv: {_local(row.last_seen)}"
    else:
        state = "noch nicht angemeldet"
    return AccountView(
        id=row.id,
        username=row.username,
        display_name=row.display_name,
        initials=initials(row.display_name),
        role=row.role,
        is_active=row.is_active,
        is_self=row.is_self,
        has_telegram=row.has_telegram,
        state=state,
    )


def _preview_view(result: PreviewResult) -> PreviewView:
    summary = tuple(
        (SUMMARY[change][0].format(n=result.counts[change]), SUMMARY[change][1])
        for change in SUMMARY
        if result.counts.get(change)
    )
    lines = tuple(
        PreviewLine(
            plate=row.plate,
            tour=row.tour_label,
            route=f"{city(row.pickup)} → {city(row.delivery)}",
            status=PREVIEW_STATUS.get(row.status, row.status),
            change=CHANGE_LABELS[row.change],
            change_class=SUMMARY[row.change][1],
            reasons=tuple(found.message_de for found in row.gained),
        )
        for row in result.rows
    )
    return PreviewView(total=result.total, summary=summary, lines=lines)


def _buffer_view(example: BufferExample | None) -> BufferView | None:
    if example is None:
        return None
    return BufferView(
        plate=example.plate,
        unloaded=_local(example.unloaded, "%H:%M"),
        buffer=display(SPECS[0], example.buffer_min),
        start=_local(example.start, "%d.%m. %H:%M"),
    )


def _figure(groups: Sequence[GroupView], key: str) -> float | None:
    """A number of the corridor drawing: as typed, else what applies (None: not loaded)."""
    for group in groups:
        for row in group.rows:
            if row.spec.key != key:
                continue
            text = str(row.value).strip().replace(",", ".") if isinstance(row.value, str) else ""
            try:
                return float(text)
            except ValueError:
                return float(row.effective) if row.effective is not None else None
    return None


async def _render(request: Request, principal: Principal, rights: Rights, state: Page) -> Response:
    target = state.target
    options = await _part(
        request, "scopes", "Die Fahrzeuge und Touren", lambda s: _scope_options(s, target)
    )
    values = await _part(
        request, "settings", "Die Einstellungen", lambda s: _load_values(s, request, target)
    )
    defaults = await load_section("defaults", "Die Startwerte", _defaults)
    accounts_part = await _part(
        request,
        "accounts",
        "Die Benutzerkonten",
        lambda s: accounts.list_accounts(s, principal.web_user_id),
    )
    exchange = await _part(
        request, "exchange", "Der Stand der Anbindung an die Frachtbörse", _exchange
    )
    example = state.example
    if example is None and state.preview is None:
        loaded = await _part(
            request, "example", "Das Beispiel", lambda s: buffer_example(s, clock(request), target)
        )
        example = loaded.value
    groups = _setting_views(values.value, defaults.value, state, rights) if values.value else []
    settings: Settings = request.app.state.settings
    provider = settings.exchange_provider
    now = clock(request).now()
    return page(
        request,
        "einstellungen.html",
        principal,
        status_code=state.status_code,
        path=PATH,
        rights=rights,
        target_token=state.token,
        scoped=target.scope is not SettingScope.GLOBAL,
        scope_title=next((o.label for o in options.value or [] if o.selected), ""),
        options_section=options,
        values_section=values,
        defaults_section=defaults,
        groups=groups,
        stand=values.value["version"] if values.value else 0,
        form_error=state.form_error,
        preview=state.preview,
        buffer=_buffer_view(example),
        corridor_km=_figure(groups, "corridor.max_distance_km"),
        detour_km=_figure(groups, "detour.max_km"),
        exchange_section=exchange,
        exchange=ExchangeView(
            provider=PROVIDERS.get(provider, provider),
            is_mock=provider == "mock",
            last_run=exchange.value,
            test=state.exchange_test[0] if state.exchange_test else None,
            test_ok=bool(state.exchange_test and state.exchange_test[1]),
        ),
        accounts_section=accounts_part,
        account_views=[_account_view(row, now) for row in accounts_part.value or []],
        account_form=state.account_form,
        account_error=state.account_error,
        toast=state.toast,
        weekdays=WEEKDAYS,
        gap_labels=[(gap.value, label) for gap, label in GAP_LABELS.items()],
        own_suffix=OWN,
        preview_keys=PREVIEW_KEYS,
    )


async def _defaults() -> Mapping[str, DefaultEntry]:
    return load_defaults()


def _toast(request: Request, names: Mapping[uuid.UUID, str]) -> str | None:
    kind = request.query_params.get("art")
    if kind not in TOASTS:
        return None
    text = TOASTS[kind]
    if "{name}" not in text:
        return text
    account = _id(request.query_params.get("konto") or "")
    name = names.get(account) if account is not None else None
    return text.format(name=name) if name is not None else None


async def _usernames(request: Request) -> dict[uuid.UUID, str]:
    async with sessions(request)() as session:
        rows = (await session.execute(select(WebUser.id, WebUser.username))).all()
    return {row.id: row.username for row in rows}


# --- settings ----------------------------------------------------------------------------------


@router.get(PATH, response_class=HTMLResponse)
async def settings_page(request: Request, principal: SignedIn) -> Response:
    rights = await _open(request, principal)
    if rights is None:
        return _denied(request, principal)
    target = _parse_target(request.query_params.get("fuer"))
    if target is None:
        return _not_found(request, principal)
    async with _transaction(request) as session:
        if not await changes.target_exists(session, target):
            return _not_found(request, principal)
    names = await _usernames(request) if request.query_params.get("konto") else {}
    state = Page(target=target, token=_token(target), toast=_toast(request, names))
    return await _render(request, principal, rights, state)


def _stand(raw: str | None) -> int | None:
    """The settings version the form was drawn with (I120); None if the form has none."""
    return int(raw) if raw and raw.isdigit() and len(raw) < 12 else None


def _form_target(form: ImmutableMultiDict[str, str]) -> Target | None:
    return _parse_target(form.get("fuer"))


@router.post(PATH)
async def settings_save(request: Request, principal: SignedIn) -> Response:
    form = await read_form_data(request, max_fields=FORM_FIELDS)
    check_csrf(principal, form)
    target = _form_target(form)
    if target is None:
        return _not_found(request, principal)
    specs = [spec for spec in SPECS if editable(spec, target.scope)]
    parsed, errors = parse_settings_form(form, target.scope, specs)
    async with _transaction(request) as session:
        result = await changes.change_settings(
            session,
            clock(request),
            principal.person_id,
            target,
            parsed,
            errors,
            seen_version=_stand(form.get("stand")),
        )
        rights = await _rights(session, principal.person_id)
    if result.outcome is Outcome.DENIED:
        return _denied(request, principal)
    if result.outcome is Outcome.NOT_FOUND:
        return _not_found(request, principal)
    if result.outcome is Outcome.INVALID:
        state = Page(
            target=target,
            token=_token(target),
            submitted=form,
            errors=result.errors,
            form_error=INVALID_FORM,
            status_code=422,
        )
        return await _render(request, principal, rights, state)
    kind = "unveraendert"
    if result.outcome is Outcome.SAVED:
        kind = "luecken" if result.refreshed_vehicles else "gespeichert"
    return redirect(_href(target, art=kind))


@router.post(f"{PATH}/vorschau", response_class=HTMLResponse)
async def settings_preview(request: Request, principal: SignedIn) -> Response:
    form = await read_form_data(request, max_fields=FORM_FIELDS)
    check_csrf(principal, form)
    target = _form_target(form)
    if target is None:
        return _not_found(request, principal)
    specs = [spec for spec in SPECS if spec.preview and editable(spec, target.scope)]
    parsed, errors = parse_settings_form(form, target.scope, specs)
    values = {change.key: change.value for change in parsed if not change.remove}
    try:
        # read only: the session is never committed (the right's refusal commits on its own)
        async with sessions(request)() as session:
            result = await preview(
                session, clock(request), principal.person_id, target, values, errors
            )
            if result.outcome is Outcome.DENIED:
                await session.commit()
            rights = await _rights(session, principal.person_id)
    except DATABASE_ERRORS as error:
        log.warning("settings preview without database", error=type(error).__name__)
        raise DataUnavailable from error
    if result.outcome is Outcome.DENIED:
        return _denied(request, principal)
    if result.outcome is Outcome.NOT_FOUND:
        return _not_found(request, principal)
    state = Page(target=target, token=_token(target), submitted=form, errors=result.errors)
    if result.outcome is Outcome.INVALID:
        state.form_error = INVALID_FORM
        state.status_code = 422
    else:
        state.preview = _preview_view(result)
        state.example = result.example
    return await _render(request, principal, rights, state)


@router.post(f"{PATH}/exchange", response_class=HTMLResponse)
async def exchange_test(request: Request, principal: SignedIn) -> Response:
    check_csrf(principal, await read_form(request))
    async with _transaction(request) as session:
        ok = await allowed(
            session, clock(request), principal.person_id, AdminAction.EINSTELLUNG_AENDERN
        )
        rights = await _rights(session, principal.person_id)
    if not ok:
        return _denied(request, principal)
    search: FreightSearch | None = request.app.state.freight_search
    if search is None:
        outcome = ("Keine Anbindung eingerichtet: Der Server hat keine Quelle für Angebote.", False)
    else:
        started = time.perf_counter()
        try:
            await search.lookup_offer("VERBINDUNGSTEST")  # read only (rule 1)
        except AdapterError as error:
            log.warning("exchange connection test failed", error=type(error).__name__)
            outcome = (f"Nicht erreichbar ({type(error).__name__}).", False)
        else:
            millis = round((time.perf_counter() - started) * 1000)
            outcome = (f"Erreichbar – Antwort in {millis} ms", True)
    state = Page(target=Target(), token=SCOPE_ALL, exchange_test=outcome)
    return await _render(request, principal, rights, state)


# --- accounts ----------------------------------------------------------------------------------

ACCOUNT_FIELDS = ("username", "display_name", "person", "telegram_user_id")


async def _account_form(
    request: Request,
    kind: str,
    account_id: uuid.UUID | None,
    values: Mapping[str, str],
    errors: Mapping[str, str],
) -> AccountForm | None:
    async with _transaction(request) as session:
        if kind == "neu":
            persons = await accounts.persons_without_account(session)
            return AccountForm(
                kind="neu",
                action=ACCOUNTS,
                title="Konto hinzufügen",
                values=values,
                errors=errors,
                persons=[(str(person.id), person.display_name) for person in persons],
            )
        user = await session.get(WebUser, account_id) if account_id else None
        if user is None:
            return None
        title = (
            f"Neues Passwort für „{user.username}“"
            if user.is_active
            else f"„{user.username}“ wieder aktivieren"
        )
        return AccountForm(
            kind="passwort" if user.is_active else "aktivieren",
            action=f"{ACCOUNTS}/{user.id}/passwort",
            title=title,
            values=values,
            errors=errors,
        )


async def _account_page(
    request: Request,
    principal: Principal,
    rights: Rights,
    form: AccountForm,
    status_code: int = 200,
    error: str | None = None,
) -> Response:
    state = Page(
        target=Target(),
        token=SCOPE_ALL,
        account_form=form,
        account_error=error,
        status_code=status_code,
    )
    return await _render(request, principal, rights, state)


async def _may(request: Request, principal: Principal, action: AdminAction) -> bool:
    """The right for one account form; a refusal is audited like a page (ACTION_DENIED)."""
    async with _transaction(request) as session:
        return await may_open(
            session, clock(request), principal.person_id, (action,), page=request.url.path
        )


@router.get(f"{ACCOUNTS}/neu", response_class=HTMLResponse)
async def account_new(request: Request, principal: SignedIn) -> Response:
    rights = await _open(request, principal)
    if rights is None or not await _may(request, principal, AdminAction.KONTO_ANLEGEN):
        return _denied(request, principal)
    form = await _account_form(request, "neu", None, {}, {})
    if form is None:  # pragma: no cover - the form of a new account always exists
        return _not_found(request, principal)
    return await _account_page(request, principal, rights, form)


def _telegram_id(text: str) -> tuple[int | None, str | None]:
    text = text.strip()
    if not text:
        return None, None
    if not text.isdigit() or len(text) > 15:
        return None, "Bitte die Telegram-Nutzer-ID als Zahl eingeben."
    return int(text), None


@router.post(ACCOUNTS)
async def account_create(request: Request, principal: SignedIn) -> Response:
    form = await read_form(request)
    check_csrf(principal, form)
    telegram_user_id, telegram_problem = _telegram_id(form.get("telegram_user_id", ""))
    person = form.get("person", "")
    person_id = _id(person) if person and person != "neu" else None
    errors = {"telegram_user_id": telegram_problem} if telegram_problem else {}
    if person and person != "neu" and person_id is None:
        errors["person"] = "Bitte aus der Liste wählen."
    data = NewAccount(
        username=form.get("username", ""),
        password=form.get("password", ""),
        password_repeat=form.get("password_repeat", ""),
        display_name=form.get("display_name", ""),
        person_id=person_id,
        telegram_user_id=telegram_user_id if person_id is None else None,
    )
    async with _transaction(request) as session:
        result = await accounts.create(session, clock(request), principal.person_id, data, errors)
        rights = await _rights(session, principal.person_id)
    if result.outcome is Outcome.DENIED:
        return _denied(request, principal)
    if result.outcome is Outcome.INVALID:
        values = {name: form.get(name, "") for name in ACCOUNT_FIELDS}  # never the password
        account_form = await _account_form(request, "neu", None, values, result.errors)
        if account_form is None:  # pragma: no cover - the form of a new account always exists
            return _not_found(request, principal)
        return await _account_page(request, principal, rights, account_form, 422, INVALID_FORM)
    return _done(result, "angelegt")


@router.get(f"{ACCOUNTS}/{{account_id}}/passwort", response_class=HTMLResponse)
async def account_password_form(request: Request, principal: SignedIn, account_id: str) -> Response:
    rights = await _open(request, principal)
    if rights is None:
        return _denied(request, principal)
    form = await _account_form(request, "passwort", _id(account_id), {}, {})
    if form is None:
        return _not_found(request, principal)
    needed = (
        AdminAction.PASSWORT_ZURUECKSETZEN if form.kind == "passwort" else AdminAction.KONTO_ANLEGEN
    )
    if not await _may(request, principal, needed):
        return _denied(request, principal)
    return await _account_page(request, principal, rights, form)


def _done(result: AccountResult, kind: str) -> Response:
    return redirect(f"{PATH}?{urlencode({'konto': str(result.web_user_id), 'art': kind})}")


@router.post(f"{ACCOUNTS}/{{account_id}}/passwort")
async def account_password(request: Request, principal: SignedIn, account_id: str) -> Response:
    form = await read_form(request)
    check_csrf(principal, form)
    key = _id(account_id)
    if key is None:
        return _not_found(request, principal)
    password, repeat = form.get("password", ""), form.get("password_repeat", "")
    async with _transaction(request) as session:
        user = await session.get(WebUser, key)
        reactivating = user is not None and not user.is_active
        call = accounts.reactivate if reactivating else accounts.reset_password
        result = await call(session, clock(request), principal.person_id, key, password, repeat)
        rights = await _rights(session, principal.person_id)
    if result.outcome is Outcome.DENIED:
        return _denied(request, principal)
    if result.outcome is Outcome.NOT_FOUND:
        return _not_found(request, principal)
    if result.outcome in (Outcome.INVALID, Outcome.INVALID_STATE):
        account_form = await _account_form(request, "passwort", key, {}, result.errors)
        if account_form is None:  # pragma: no cover - the account was there a moment ago
            return _not_found(request, principal)
        error = REFUSED.get(result.reason or "", INVALID_FORM)
        status = 409 if result.outcome is Outcome.INVALID_STATE else 422
        return await _account_page(request, principal, rights, account_form, status, error)
    if result.web_user_id == principal.web_user_id:
        # The own sessions ended with the new password: sign in again with it.
        response = redirect("/anmelden")
        response.delete_cookie(
            SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="strict"
        )
        return response
    return _done(result, "aktiviert" if reactivating else "passwort")


@router.post(f"{ACCOUNTS}/{{account_id}}/deaktivieren")
async def account_deactivate(request: Request, principal: SignedIn, account_id: str) -> Response:
    check_csrf(principal, await read_form(request))
    key = _id(account_id)
    if key is None:
        return _not_found(request, principal)
    async with _transaction(request) as session:
        result = await accounts.deactivate(
            session, clock(request), principal.person_id, principal.web_user_id, key
        )
        rights = await _rights(session, principal.person_id)
    if result.outcome is Outcome.DENIED:
        return _denied(request, principal)
    if result.outcome is Outcome.NOT_FOUND:
        return _not_found(request, principal)
    if result.outcome is Outcome.INVALID_STATE:
        state = Page(
            target=Target(),
            token=SCOPE_ALL,
            account_error=REFUSED[result.reason or accounts.INACTIVE],
            status_code=409,
        )
        return await _render(request, principal, rights, state)
    return _done(result, "deaktiviert")
