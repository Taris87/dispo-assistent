"""The offers page and the decisions of the web app (WP 2.4; mockup "Angebote";
ARCHITECTURE 24.2, 24.3; J65, J68).

    GET  /angebote                       list with filters (?status=, ?fahrzeug=), detail ?angebot=
    POST /angebote/{id}/entscheidung     "Übernehme ich" or "Ablehnen", from this page and from
                                         the overview: the same form, the same use case; for an
                                         order "In Tour übernehmen" and "Zurückziehen" (WP 2.5);
                                         after "Ablehnen" the answers to "Ausschließen?" and
                                         "Grund" (WP 2.6, J30)

After "Ablehnen" the questions appear where the admin rejected: in the detail on this page, and
on the overview above "Warten auf Entscheidung" (`?nachfrage=<id>`). Each question is one form
with its own action token and is answered once; the mockup has no such step, so it follows the
look of the decision forms.

On a phone or tablet (WP 2.9, "Mobil-Angebote", I123) the same page draws the list as
cards and an offer picked with `?angebot=` as a sheet from below; closing the sheet is a link back
to the same filters and the card. The forms are the same as on a PC.

The page needs one of the rights UEBERNEHMEN or ABLEHNEN; every decision its own right, checked on
the server by the use case Telegram uses as well (`worker.decisions`). Every decision form carries
the CSRF token of the session and a one-time action token made for this candidate when the page
was drawn (`web.security.action_token`); a token used twice changes nothing, a token of another
session or candidate is refused with audit (SECURITY T4, T5). After a decision the browser goes
back to the page it came from (post/redirect/get) with a short note; the way back is built here
from checked values, never taken from the form as an address.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.exchange.protocols import FreightSearch
from dispo_assistent.matching.schemas import RejectionReason
from dispo_assistent.persons.permissions import check_person_permission
from dispo_assistent.persons.schemas import AdminAction
from dispo_assistent.telegram.schemas import ActionResult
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
from dispo_assistent.web.offer_view import (
    filter_pills,
    last_run_line,
    offer_detail,
    offer_line,
    question,
)
from dispo_assistent.web.sections import Section, load_section
from dispo_assistent.web.security import action_token, action_token_key
from dispo_assistent.worker import decisions, offer_actions, offer_views
from dispo_assistent.worker.decisions import TARGET, Decision
from dispo_assistent.worker.offer_views import Filter, OfferList, OfferRow, SearchState
from dispo_assistent.worker.tour_views import VehicleChoice, vehicle_choices

LIST_PATH = "/angebote"
DECISIONS = {
    "uebernehmen": Decision.UEBERNEHMEN,
    "ablehnen": Decision.ABLEHNEN,
    "in-tour": Decision.IN_TOUR_UEBERNEHMEN,
    "zurueckziehen": Decision.ZURUECKZIEHEN,
    "nur-tour": Decision.AUSSCHLIESSEN_TOUR,
    "alle": Decision.AUSSCHLIESSEN_ALLE,
    "nein": Decision.NICHT_AUSSCHLIESSEN,
    "grund": Decision.GRUND,
}
REASONS = {
    "preis": RejectionReason.PREIS,
    "zeit": RejectionReason.ZEIT,
    "strecke": RejectionReason.STRECKE,
    "anbieter": RejectionReason.ANBIETER,
    "sonstiges": RejectionReason.SONSTIGES,
    "ohne": RejectionReason.OHNE,  # "Überspringen"
}
ORDER_FORMS = ("in-tour", "zurueckziehen")  # the forms of an order, one token each
# The questions after "Ablehnen" go on to the next one at the same place (J30).
ASKING = frozenset(
    {
        Decision.ABLEHNEN,
        Decision.AUSSCHLIESSEN_TOUR,
        Decision.AUSSCHLIESSEN_ALLE,
        Decision.NICHT_AUSSCHLIESSEN,
    }
)
BACK = ("uebersicht", "angebote")
APPLIED = {
    Decision.UEBERNEHMEN: "uebernommen",
    Decision.ABLEHNEN: "abgelehnt",
    Decision.IN_TOUR_UEBERNEHMEN: "in-tour",
    Decision.ZURUECKZIEHEN: "zurueckgezogen",
    Decision.AUSSCHLIESSEN_TOUR: "ausgeschlossen-tour",
    Decision.AUSSCHLIESSEN_ALLE: "ausgeschlossen-alle",
    Decision.NICHT_AUSSCHLIESSEN: "nicht-ausgeschlossen",
    Decision.GRUND: "ablehnung-fertig",
}
TOASTS = {
    "uebernommen": "Übernommen und vorläufig eingeplant · Bitte das Angebot in der Frachtbörse "
    "anfragen bzw. buchen",
    "abgelehnt": "Abgelehnt",
    "in-tour": "In die Tour übernommen · Stopps ergänzt, Lücken neu berechnet",
    "zurueckgezogen": "Zurückgezogen · Es wird wieder vom vorherigen Punkt aus geplant und gesucht",
    "doppelt": "Bereits erledigt – die Entscheidung war schon gespeichert",
    "nicht-moeglich": "Nicht mehr möglich: Das Angebot ist schon entschieden, abgelaufen, "
    "auf dieser Strecke ist schon ein Auftrag übernommen oder die Haupttour wurde geändert",
    "nicht-letzter": "Nicht möglich: Zurückziehen geht nur für den zuletzt übernommenen Auftrag "
    "der Tour",
    "nicht-erster": "Nicht möglich: Bitte zuerst den früher übernommenen Auftrag in die Tour "
    "übernehmen",
    "ort-unbekannt": "Nicht möglich: Lade- oder Entladeort des Auftrags ist unbekannt; bitte die "
    "Haupttour selbst ergänzen",
    "tour-beendet": "Nicht möglich: Die Haupttour ist abgeschlossen oder storniert",
    "ausgeschlossen-tour": "Für diese Haupttour ausgeschlossen · Es erscheint dort nicht wieder",
    "ausgeschlossen-alle": "Für alle Fahrzeuge ausgeschlossen · Es erscheint nicht wieder",
    "nicht-ausgeschlossen": "Nicht ausgeschlossen · Es erscheint hier wieder, wenn sich das "
    "Angebot ändert",
    "ablehnung-fertig": "Ablehnung gespeichert",
    "schon-beantwortet": "Nicht mehr möglich: Diese Frage ist schon beantwortet oder das "
    "Angebot ist nicht mehr abgelehnt",
    "keine-tour": "Nicht möglich: Diese Lücke gehört zu keiner Haupttour",
    "vergeben": "Nicht mehr möglich: Das Angebot ist schon an ein anderes Fahrzeug vergeben "
    "(„Vergeben an …“ im Angebot)",
}
_INVALID = {
    decisions.NOT_LAST: "nicht-letzter",
    decisions.NOT_FIRST: "nicht-erster",
    decisions.PLACE_UNKNOWN: "ort-unbekannt",
    decisions.TOUR_NOT_PLANNED: "tour-beendet",
    decisions.ANSWERED: "schon-beantwortet",
    decisions.NO_TOUR: "keine-tour",
}
DENIED_TITLE = "Nicht berechtigt"
DENIED_TEXT = (
    "Für diese Seite oder Aktion fehlt deinem Konto das Recht. Der Admin kann es in der "
    "Rechtetabelle vergeben."
)
FOREIGN_TITLE = "Aktion abgelehnt"
FOREIGN_TEXT = (
    "Diese Entscheidung gehört nicht zu dieser Seite oder Sitzung und wurde nicht ausgeführt. "
    "Bitte die Seite neu laden und erneut entscheiden."
)
NOT_FOUND_TITLE = "Angebot nicht gefunden"
NOT_FOUND_TEXT = "Dieses Angebot gibt es nicht (mehr)."

router = APIRouter()


@dataclass(frozen=True)
class Rights:
    take: bool
    reject: bool
    confirm: bool = False  # IN_TOUR_UEBERNEHMEN
    withdraw: bool = False  # ZURUECKZIEHEN
    exclude_tour: bool = False  # AUSSCHLIESSEN_TOUR
    exclude_all: bool = False  # AUSSCHLIESSEN_ALLE
    keep: bool = False  # NICHT_AUSSCHLIESSEN
    reason: bool = False  # GRUND

    @property
    def exclusion(self) -> bool:
        """At least one answer to "Ausschließen?"."""
        return self.exclude_tour or self.exclude_all or self.keep


@asynccontextmanager
async def transaction(request: Request) -> AsyncIterator[AsyncSession]:
    """One transaction; a database that does not answer becomes the 503 page (J70)."""
    try:
        async with sessions(request)() as session, session.begin():
            yield session
    except DATABASE_ERRORS as error:
        log.warning("offer page without database", error=type(error).__name__)
        raise DataUnavailable from error


async def open_page(request: Request, principal: Principal) -> Rights | None:
    """The decision rights of the person, or None (audited) without any of them."""
    async with transaction(request) as session:
        if not await offer_actions.may_open_offers(
            session, clock(request), principal.person_id, page=request.url.path
        ):
            return None

        async def has(action: AdminAction) -> bool:
            return (await check_person_permission(session, principal.person_id, action)).allowed

        return Rights(
            take=await has(AdminAction.UEBERNEHMEN),
            reject=await has(AdminAction.ABLEHNEN),
            confirm=await has(AdminAction.IN_TOUR_UEBERNEHMEN),
            withdraw=await has(AdminAction.ZURUECKZIEHEN),
            exclude_tour=await has(AdminAction.AUSSCHLIESSEN_TOUR),
            exclude_all=await has(AdminAction.AUSSCHLIESSEN_ALLE),
            keep=await has(AdminAction.NICHT_AUSSCHLIESSEN),
            reason=await has(AdminAction.GRUND),
        )


async def part[T](
    request: Request, name: str, label: str, loader: Callable[[AsyncSession], Awaitable[T]]
) -> Section[T]:
    """One part of the page in its own session; a failure becomes a note (J70)."""

    async def run() -> T:
        async with sessions(request)() as session:
            return await loader(session)

    return await load_section(name, label, run)


def message(
    request: Request,
    principal: Principal,
    title: str,
    text: str,
    status_code: int,
    *,
    back: bool = True,
) -> Response:
    return page(
        request,
        "message.html",
        principal,
        status_code=status_code,
        path=LIST_PATH,
        title=title,
        message=text,
        back_href=LIST_PATH if back else None,
        back_label="Zu den Angeboten",
    )


def tokens(principal: Principal, rows: list[OfferRow] | tuple[OfferRow, ...]) -> dict[str, str]:
    """A new one-time action token per offer that waits for a decision, one per form of an
    order (keys "<id>:in-tour", "<id>:zurueckziehen") and one for the question that waits after
    "Ablehnen" (key "<id>:ausschluss" or "<id>:grund")."""
    made: dict[str, str] = {}
    for row in rows:
        key = str(row.candidate_id)
        if row.status is offer_views.S.GEMELDET:
            made[key] = action_token(principal.token, key)
        elif row.status is offer_views.S.UEBERNOMMEN:
            for form in ORDER_FORMS:
                made[f"{key}:{form}"] = action_token(principal.token, key)
        elif (waiting := question(row)) is not None:
            made[f"{key}:{waiting}"] = action_token(principal.token, key)
    return made


def parse_id(raw: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(raw) if raw else None
    except ValueError:
        return None


def _filter(raw: str | None) -> Filter:
    try:
        return Filter(raw or Filter.ALLE.value)
    except ValueError:
        return Filter.ALLE


def offers_href(
    status: Filter = Filter.ALLE,
    vehicle: uuid.UUID | None = None,
    selected: uuid.UUID | None = None,
    art: str | None = None,
) -> str:
    params = [
        ("status", status.value if status is not Filter.ALLE else ""),
        ("fahrzeug", str(vehicle) if vehicle else ""),
        ("angebot", str(selected) if selected else ""),
        ("art", art or ""),
    ]
    query = urlencode([(key, value) for key, value in params if value])
    return f"{LIST_PATH}?{query}" if query else LIST_PATH


def _link_hosts(request: Request) -> frozenset[str]:
    search: FreightSearch | None = request.app.state.freight_search
    return search.deep_link_hosts if search is not None else frozenset()


@router.get(LIST_PATH, response_class=HTMLResponse)
async def offer_page(request: Request, principal: SignedIn) -> Response:
    rights = await open_page(request, principal)
    if rights is None:
        return message(request, principal, DENIED_TITLE, DENIED_TEXT, 403, back=False)
    status = _filter(request.query_params.get("status"))
    vehicle = parse_id(request.query_params.get("fahrzeug"))
    selected = parse_id(request.query_params.get("angebot"))

    async def listed(session: AsyncSession) -> OfferList:
        return await offer_views.offer_list(session, status=status, vehicle_id=vehicle)

    offers = await part(request, "offers", "Die Angebote", listed)
    rows = list(offers.value.rows) if offers.value is not None else []
    chosen = selected or (rows[0].candidate_id if rows else None)

    async def detail(session: AsyncSession) -> OfferRow | None:
        return await offer_views.offer_detail(session, chosen) if chosen else None

    detail_section = await part(request, "detail", "Die Angebotsdaten", detail)
    vehicles = await part(request, "vehicles", "Die Fahrzeuge", vehicle_choices)
    state = await part(request, "search", "Der Suchstand", offer_views.search_state)
    shown = detail_section.value
    # A picked offer opens as a sheet on a phone; closing it leads back to the same filters and,
    # if the offer is in the list, to its card (WP 2.9).
    in_list = selected is not None and any(row.candidate_id == selected for row in rows)
    close_href = offers_href(status, vehicle) + (f"#angebot-{selected}" if in_list else "")
    return page(
        request,
        "angebote.html",
        principal,
        path=LIST_PATH,
        rights=rights,
        offers_section=offers,
        lines=[offer_line(row) for row in rows],
        more=offers.value.more if offers.value is not None else 0,
        pills=filter_pills(offers.value.counts, status) if offers.value is not None else [],
        open_offers=offers.value.counts[Filter.NEU] if offers.value is not None else None,
        status=status,
        vehicle=vehicle,
        chosen=chosen,
        picked=selected is not None,
        close_href=close_href,
        not_found_title=NOT_FOUND_TITLE,
        not_found_text=NOT_FOUND_TEXT,
        vehicle_options=_vehicle_options(vehicles.value or [], vehicle),
        vehicles_section=vehicles,
        detail_section=detail_section,
        detail=offer_detail(shown, _link_hosts(request)) if shown is not None else None,
        tokens=tokens(principal, [shown] if shown is not None else []),
        search_line=last_run_line(state.value) if isinstance(state.value, SearchState) else None,
        href=offers_href,
        pill_href=lambda value: offers_href(Filter(value), vehicle),
        toast=TOASTS.get(request.query_params.get("art") or ""),
    )


def _vehicle_options(
    choices: list[VehicleChoice], current: uuid.UUID | None
) -> list[tuple[str, str, bool]]:
    return [
        (
            str(choice.id),
            choice.plate + ("" if choice.is_active else " (inaktiv)"),
            choice.id == current,
        )
        for choice in choices
    ]


@router.post(f"{LIST_PATH}/{{candidate_id}}/entscheidung")
async def offer_decide(request: Request, principal: SignedIn, candidate_id: str) -> Response:
    form = await read_form_data(request)
    check_csrf(principal, form)
    decision = DECISIONS.get(form.get("entscheidung") or "")
    back = form.get("zurueck")
    reason = REASONS.get(form.get("grund") or "")
    if decision is None or back not in BACK or (decision is Decision.GRUND and reason is None):
        raise FormRejected  # a form the pages do not offer
    key = parse_id(candidate_id)
    if key is None:
        return message(request, principal, NOT_FOUND_TITLE, NOT_FOUND_TEXT, 404)
    one_time = action_token_key(principal.token, str(key), form.get("aktion_token"))
    try:
        result = await offer_actions.decide(
            sessions(request),
            clock(request),
            principal.person_id,
            key,
            decision,
            one_time,
            reason=reason,
        )
    except DATABASE_ERRORS as error:
        log.warning("decision without database", error=type(error).__name__)
        raise DataUnavailable from error
    if result.result is ActionResult.DENIED:
        if result.reason == offer_actions.INVALID_TOKEN:
            return message(request, principal, FOREIGN_TITLE, FOREIGN_TEXT, 403)
        if result.reason == TARGET:
            return message(request, principal, NOT_FOUND_TITLE, NOT_FOUND_TEXT, 404)
        return message(request, principal, DENIED_TITLE, DENIED_TEXT, 403)
    art = {
        ActionResult.APPLIED: APPLIED[decision],
        ActionResult.DUPLICATE: "doppelt",
        ActionResult.INVALID_STATE: _INVALID.get(result.reason or "", "nicht-moeglich"),
    }[result.result]
    if result.result is ActionResult.INVALID_STATE and result.status is offer_views.S.VERGEBEN:
        art = "vergeben"  # Mehrfachtreffer: taken over at another vehicle (WP 2.7)
    status = _filter(form.get("status"))
    vehicle = parse_id(form.get("fahrzeug"))
    if back == "uebersicht":
        query = {"art": art}
        if decision in ASKING and result.result is ActionResult.APPLIED:  # next question (J30)
            query["nachfrage"] = str(key)
        return redirect(f"/?{urlencode(query)}")
    return redirect(offers_href(status, vehicle, key, art))
