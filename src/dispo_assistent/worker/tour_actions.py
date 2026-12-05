"""Use cases behind the tour pages of the web app (WP 2.3; ARCHITECTURE 5, 24.2, 24.3).

Order for every action (see `worker.web_actions`):

1. The right of the person (TOUR_ANLEGEN, TOUR_AENDERN, TOUR_STORNIEREN); a refusal writes
   `admin_actions` (WEB, DENIED) and ACTION_DENIED, the input is not looked at.
2. The input: errors of the form or of the service (postal code, vehicle) go back to the page;
   nothing is written.
3. The status: a tour that is no longer planned cannot be changed or cancelled; that writes
   `admin_actions` (INVALID_STATE) and ACTION_INVALID_STATE (DATA_MODEL 5).
4. The change through the tour service with its audit events (TOUR_CREATED, TOUR_CHANGED,
   TOUR_STATUS_CHANGED, GAPS_RECALCULATED) and `admin_actions` (WEB, APPLIED) in one transaction
   (RULES.md rule 8). Saving without a change writes nothing.

The lookup of an offer number only reads (RULES.md rule 1): it needs TOUR_ANLEGEN, writes
nothing and keeps nothing of the offer; the admin checks the stops in the form and confirms.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.core.clock import Clock
from dispo_assistent.core.errors import AdapterError
from dispo_assistent.core.logging import get_logger
from dispo_assistent.exchange.protocols import FreightSearch
from dispo_assistent.offers.normalize import normalize_offer
from dispo_assistent.offers.schemas import NormalizedOffer
from dispo_assistent.persons.schemas import AdminAction
from dispo_assistent.telegram.schemas import ActionResult
from dispo_assistent.tours.schemas import GapType, ReturnChoice, TourInput
from dispo_assistent.worker.tours import (
    TourChange,
    TourInputError,
    TourStateError,
    cancel_tour,
    change_tour,
    create_tour,
    set_gap_types,
    set_return_choice,
)
from dispo_assistent.worker.web_actions import (
    Outcome,
    allowed,
    may_open,
    record_action,
    refuse_state,
)

VIEW_RIGHTS = (AdminAction.TOUR_ANLEGEN, AdminAction.TOUR_AENDERN, AdminAction.TOUR_STORNIEREN)
OFFER_NUMBER_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}$")
OFFER_NUMBER_HINT = "Bitte eine Angebotsnummer eingeben, z. B. MOCK-0001."
log = get_logger("dispo_assistent.worker")


@dataclass(frozen=True)
class TourResult:
    outcome: Outcome
    tour_id: uuid.UUID | None = None
    vehicle_id: uuid.UUID | None = None
    errors: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class LookupResult:
    outcome: Outcome
    number: str = ""
    offer: NormalizedOffer | None = None
    errors: dict[str, str] = field(default_factory=dict)


async def may_open_tours(
    session: AsyncSession, clock: Clock, person_id: uuid.UUID, *, page: str
) -> bool:
    """The tour pages need one of the tour rights; a refusal is audited."""
    return await may_open(session, clock, person_id, VIEW_RIGHTS, page=page)


async def _applied(
    session: AsyncSession,
    clock: Clock,
    person_id: uuid.UUID,
    action: AdminAction,
    change: TourChange,
) -> TourResult:
    if not change.changed:
        return TourResult(Outcome.UNCHANGED, tour_id=change.tour_id, vehicle_id=change.vehicle_id)
    await record_action(
        session,
        clock,
        person_id,
        action,
        ActionResult.APPLIED,
        vehicle_id=change.vehicle_id,
        tour_id=change.tour_id,
        payload={"fields": sorted(change.changes)},
    )
    return TourResult(Outcome.SAVED, tour_id=change.tour_id, vehicle_id=change.vehicle_id)


async def create(
    session: AsyncSession,
    clock: Clock,
    person_id: uuid.UUID,
    data: TourInput | None,
    errors: dict[str, str],
) -> TourResult:
    """Confirm a new main tour from the parsed form (`data` None: `errors` holds why)."""
    action = AdminAction.TOUR_ANLEGEN
    if not await allowed(session, clock, person_id, action):
        return TourResult(Outcome.DENIED)
    if data is None:
        return TourResult(Outcome.INVALID, errors=errors)
    try:
        change = await create_tour(session, clock, data, person_id=person_id)
    except TourInputError as error:
        return TourResult(Outcome.INVALID, errors=error.errors)
    return await _applied(session, clock, person_id, action, change)


async def change(
    session: AsyncSession,
    clock: Clock,
    person_id: uuid.UUID,
    tour_id: uuid.UUID,
    data: TourInput | None,
    errors: dict[str, str],
) -> TourResult:
    """Change a planned tour from the parsed form."""
    action = AdminAction.TOUR_AENDERN
    if not await allowed(session, clock, person_id, action, tour_id=tour_id):
        return TourResult(Outcome.DENIED)
    if data is None:
        return TourResult(Outcome.INVALID, tour_id=tour_id, errors=errors)
    try:
        result = await change_tour(session, clock, tour_id, data, person_id=person_id)
    except LookupError:
        return TourResult(Outcome.NOT_FOUND)
    except TourStateError as error:
        await refuse_state(session, clock, person_id, action, status=error.status, tour_id=tour_id)
        return TourResult(Outcome.INVALID_STATE, tour_id=tour_id)
    except TourInputError as error:
        return TourResult(Outcome.INVALID, tour_id=tour_id, errors=error.errors)
    return await _applied(session, clock, person_id, action, result)


async def choose_gaps(
    session: AsyncSession,
    clock: Clock,
    person_id: uuid.UUID,
    tour_id: uuid.UUID,
    gap_types: tuple[GapType, ...] | None,
) -> TourResult:
    """Which gaps of the tour are searched (None: the standard from the settings)."""
    action = AdminAction.TOUR_AENDERN
    if not await allowed(session, clock, person_id, action, tour_id=tour_id):
        return TourResult(Outcome.DENIED)
    try:
        result = await set_gap_types(session, clock, tour_id, gap_types, person_id=person_id)
    except LookupError:
        return TourResult(Outcome.NOT_FOUND)
    except TourStateError as error:
        await refuse_state(session, clock, person_id, action, status=error.status, tour_id=tour_id)
        return TourResult(Outcome.INVALID_STATE, tour_id=tour_id)
    except TourInputError as error:
        return TourResult(Outcome.INVALID, tour_id=tour_id, errors=error.errors)
    return await _applied(session, clock, person_id, action, result)


async def choose_return(
    session: AsyncSession,
    clock: Clock,
    person_id: uuid.UUID,
    tour_id: uuid.UUID,
    choice: ReturnChoice | None,
) -> TourResult:
    """How the way back is planned (J43): with orders all the way, one order, no order; None is
    "not chosen" (searched like KOMPLETT)."""
    action = AdminAction.RUECKFAHRT_WAEHLEN
    if not await allowed(session, clock, person_id, action, tour_id=tour_id):
        return TourResult(Outcome.DENIED)
    try:
        result = await set_return_choice(session, clock, tour_id, choice, person_id=person_id)
    except LookupError:
        return TourResult(Outcome.NOT_FOUND)
    except TourStateError as error:
        await refuse_state(session, clock, person_id, action, status=error.status, tour_id=tour_id)
        return TourResult(Outcome.INVALID_STATE, tour_id=tour_id)
    return await _applied(session, clock, person_id, action, result)


async def cancel(
    session: AsyncSession, clock: Clock, person_id: uuid.UUID, tour_id: uuid.UUID
) -> TourResult:
    """Cancel a planned tour: its search stops (DATA_MODEL 5.1)."""
    action = AdminAction.TOUR_STORNIEREN
    if not await allowed(session, clock, person_id, action, tour_id=tour_id):
        return TourResult(Outcome.DENIED)
    try:
        result = await cancel_tour(session, clock, tour_id, person_id=person_id)
    except LookupError:
        return TourResult(Outcome.NOT_FOUND)
    except TourStateError as error:
        await refuse_state(session, clock, person_id, action, status=error.status, tour_id=tour_id)
        return TourResult(Outcome.INVALID_STATE, tour_id=tour_id)
    return await _applied(session, clock, person_id, action, result)


async def lookup(
    session: AsyncSession,
    clock: Clock,
    person_id: uuid.UUID,
    freight_search: FreightSearch,
    number: str,
) -> LookupResult:
    """The offer behind an offer number from the freight exchange (read only, nothing kept)."""
    if not await allowed(session, clock, person_id, AdminAction.TOUR_ANLEGEN):
        return LookupResult(Outcome.DENIED)
    wanted = number.strip()
    if not OFFER_NUMBER_PATTERN.match(wanted):
        return LookupResult(Outcome.INVALID, number=wanted, errors={"angebot": OFFER_NUMBER_HINT})
    try:
        raw = await freight_search.lookup_offer(wanted)
    except AdapterError as error:
        log.warning("offer lookup failed", error=type(error).__name__)
        return LookupResult(Outcome.UNAVAILABLE, number=wanted)
    if raw is None:
        return LookupResult(Outcome.NOT_FOUND, number=wanted)
    offer = normalize_offer(
        raw, source=freight_search.provider, deep_link_hosts=freight_search.deep_link_hosts
    )
    return LookupResult(Outcome.SAVED, number=wanted, offer=offer)
