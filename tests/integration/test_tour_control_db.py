"""Control of a main tour against PostgreSQL (WP 2.7; J22, J43, J45, J79 to J81; ARCHITECTURE 9,
10; DATA_MODEL 3.12, 3.16, 5.1, 5.2): „Weiter suchen“, „Voll“, „Wieder im Takt suchen“, stopping
and resuming the search of a gap, „Mehr anzeigen“, and the Mehrfachtreffer with „vergeben an“.

The world: seed with T-01 (XX-TS 001) searched with the mock and T-02 (XX-TS 002) due. Controls
go through the use case the web app calls (`worker.tour_control.from_web`), decisions through
`worker.offer_actions`."""

from __future__ import annotations

import asyncio
import itertools
import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select, update

from dispo_assistent.audit.models import AuditEvent
from dispo_assistent.core.logging import get_logger
from dispo_assistent.exchange.mock import MockFreightSearch
from dispo_assistent.matching.models import Candidate
from dispo_assistent.offers.models import Offer
from dispo_assistent.persons.models import Person
from dispo_assistent.persons.permissions import check_person_permission
from dispo_assistent.search.models import SearchRun
from dispo_assistent.settings.service import SettingsService
from dispo_assistent.telegram.models import AdminActionRecord
from dispo_assistent.telegram.schemas import ActionResult, ActionSource
from dispo_assistent.tours import control as reasons
from dispo_assistent.tours.control import TourControl
from dispo_assistent.tours.models import Gap, Tour
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.worker import decisions, offer_actions, repository, tour_control
from dispo_assistent.worker.decisions import Decision, DecisionResult, Origin
from dispo_assistent.worker.display import display_pending
from dispo_assistent.worker.models import Job
from dispo_assistent.worker.search import search_tour
from dispo_assistent.worker.search_requests import process_search_requests
from dispo_assistent.worker.tour_control import ControlResult
from dispo_assistent.worker.tours import cancel_tour

from .conftest import ADMIN_TELEGRAM_ID, MEMBER_TELEGRAM_ID, ROOT, TelegramWorld

pytestmark = pytest.mark.integration
LOG = get_logger("dispo_assistent.worker")
OFFERS = ROOT / "fixtures" / "exchange" / "freight-offers"
_KEYS = (f"web:{index:032x}" for index in itertools.count(0x7000))
C = TourControl


def key() -> str:
    return next(_KEYS)


async def person(world: TelegramWorld, telegram_user_id: int = ADMIN_TELEGRAM_ID) -> uuid.UUID:
    async with world.sessions() as session:
        found = await session.scalar(
            select(Person.id).where(Person.telegram_user_id == telegram_user_id)
        )
    assert found is not None
    return found


async def tour(world: TelegramWorld, label: str = "T-01") -> Tour:
    async with world.sessions() as session:
        found = await session.scalar(select(Tour).where(Tour.source_ref == f"SEED:{label}"))
    assert found is not None
    return found


async def open_gap(world: TelegramWorld, label: str = "T-01") -> Gap:
    wanted = await tour(world, label)
    async with world.sessions() as session:
        found = await session.scalar(
            select(Gap).where(Gap.tour_id == wanted.id, Gap.status == "OFFEN")
        )
    assert found is not None
    return found


async def control(
    world: TelegramWorld,
    wanted: TourControl,
    target_id: uuid.UUID,
    *,
    who: int = ADMIN_TELEGRAM_ID,
    one_time: str | None = None,
) -> ControlResult:
    return await tour_control.from_web(
        world.sessions, world.clock, await person(world, who), wanted, target_id, one_time or key()
    )


async def decide(
    world: TelegramWorld, target: Candidate, decision: Decision, *, one_time: str | None = None
) -> DecisionResult:
    return await offer_actions.decide(
        world.sessions, world.clock, await person(world), target.id, decision, one_time or key()
    )


async def show(world: TelegramWorld) -> None:
    await display_pending(world.sessions, world.clock, log=LOG)


async def search(world: TelegramWorld, label: str = "T-01") -> dict[str, int]:
    wanted = await tour(world, label)
    async with world.sessions() as session, session.begin():
        locked = await session.get(Tour, wanted.id, with_for_update=True)
        assert locked is not None
        report = await search_tour(
            session,
            world.clock,
            locked,
            freight_search=MockFreightSearch(world.clock, OFFERS),
            routing=world.routing,
            max_pages=5,
            log=LOG,
        )
    return {**report.counts_by_stage, **report.gaps_skipped}


async def run_requests(world: TelegramWorld) -> int:
    return await process_search_requests(
        world.sessions,
        world.clock,
        freight_search=MockFreightSearch(world.clock, OFFERS),
        routing=world.routing,
        max_pages=5,
        log=LOG,
    )


async def candidate(world: TelegramWorld, public_id: str, label: str = "T-01") -> Candidate:
    """The offer's candidate at the tour: in its open gap if there is one (with FixedClock all
    gaps have the same creation time), else in the gap that holds the order."""
    wanted = await tour(world, label)
    async with world.sessions() as session:
        found = (
            await session.scalars(
                select(Candidate)
                .join(Offer, Offer.id == Candidate.offer_id)
                .join(Gap, Gap.id == Candidate.gap_id)
                .where(Offer.public_id == public_id, Gap.tour_id == wanted.id)
                .order_by((Gap.status == "OFFEN").desc(), (Gap.status == "BELEGT").desc())
            )
        ).first()
    assert found is not None
    return found


async def actions(world: TelegramWorld) -> list[AdminActionRecord]:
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


async def events(world: TelegramWorld, event_type: str) -> list[AuditEvent]:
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


async def jobs(world: TelegramWorld) -> list[Job]:
    async with world.sessions() as session:
        return list((await session.scalars(select(Job).where(Job.job_type == "SUCHLAUF"))).all())


async def runs(world: TelegramWorld, label: str = "T-01") -> list[SearchRun]:
    wanted = await tour(world, label)
    async with world.sessions() as session:
        return list(
            (
                await session.scalars(
                    select(SearchRun)
                    .join(Gap, Gap.id == SearchRun.gap_id)
                    .where(Gap.tour_id == wanted.id)
                    .order_by(SearchRun.started_at, SearchRun.id)
                )
            ).all()
        )


async def set_status(world: TelegramWorld, target: Candidate, **values: object) -> None:
    async with world.sessions() as session, session.begin():
        await session.execute(update(Candidate).where(Candidate.id == target.id).values(**values))


# --- „Weiter suchen“ (J22; DATA_MODEL 5.1: one run, also at VOLL, no status change) --------------


async def test_weiter_suchen_asks_the_worker_for_one_run(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    t01 = await tour(world)
    before = len(await runs(world))

    result = await control(world, C.WEITER_SUCHEN, t01.id)

    assert result.result is ActionResult.APPLIED
    (job,) = await jobs(world)
    assert (job.status, job.due_at, job.payload) == (
        "OFFEN",
        world.clock.now(),
        {"tour_id": str(t01.id), "trigger": "WEITER_SUCHEN"},
    )
    record = (await actions(world))[-1]
    assert (record.action, record.result, record.source, record.tour_id) == (
        "WEITER_SUCHEN",
        "APPLIED",
        "WEB",
        t01.id,
    )
    assert record.payload == {"search": "requested"}
    applied = (await events(world, "ACTION_APPLIED"))[-1]
    assert (applied.actor_type, applied.tour_id) == ("WEB", t01.id)

    world.clock.advance(minutes=1)
    assert await run_requests(world) == 1

    found = await runs(world)
    assert len(found) == before + 1
    assert found[-1].trigger == "WEITER_SUCHEN"
    assert await jobs(world) == []  # done: the search run is its record
    after = await tour(world)
    assert after.status == "AKTIV"  # no status change
    assert after.next_search_at == world.clock.now() + timedelta(minutes=30)  # Takt goes on


async def test_weiter_suchen_waits_while_a_request_is_open(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    t01 = await tour(world)
    assert (await control(world, C.WEITER_SUCHEN, t01.id)).result is ActionResult.APPLIED

    again = await control(world, C.WEITER_SUCHEN, t01.id)

    assert (again.result, again.reason) == (ActionResult.INVALID_STATE, reasons.SEARCH_PENDING)
    assert len(await jobs(world)) == 1
    refused = (await actions(world))[-1]
    assert refused.payload == {"status": "AKTIV", "reason": "SEARCH_PENDING"}
    assert len(await events(world, "ACTION_INVALID_STATE")) == 1


async def test_weiter_suchen_searches_a_full_tour_once_and_it_stays_full(
    telegram_world: TelegramWorld,
) -> None:
    world = telegram_world
    t01 = await tour(world)
    assert (await control(world, C.VOLL, t01.id)).result is ActionResult.APPLIED

    assert (await control(world, C.WEITER_SUCHEN, t01.id)).result is ActionResult.APPLIED
    assert await run_requests(world) == 1

    assert (await runs(world))[-1].trigger == "WEITER_SUCHEN"
    after = await tour(world)
    assert (after.status, after.next_search_at) == ("VOLL", None)
    async with world.sessions() as session:
        due = await repository.claim_due_tour(session, world.clock.now() + timedelta(days=1))
    assert due is None or due.id != t01.id  # still no Takt


async def test_weiter_suchen_skips_a_stopped_gap(telegram_world: TelegramWorld) -> None:
    """J43: a stopped gap is not searched until its end point, also not by „Weiter suchen“."""
    world = telegram_world
    t01 = await tour(world)
    gap = await open_gap(world)
    assert (await control(world, C.SUCHE_ABBRECHEN, gap.id)).result is ActionResult.APPLIED
    before = len(await runs(world))

    assert (await control(world, C.WEITER_SUCHEN, t01.id)).result is ActionResult.APPLIED
    assert await run_requests(world) == 1

    assert len(await runs(world)) == before  # the tour was searched, its only gap skipped


async def test_weiter_suchen_for_a_cancelled_tour_or_an_inactive_vehicle_is_not_possible(
    telegram_world: TelegramWorld,
) -> None:
    world = telegram_world
    t01, t02 = await tour(world), await tour(world, "T-02")
    async with world.sessions() as session, session.begin():
        await cancel_tour(session, world.clock, t02.id, person_id=await person(world))
        await session.execute(
            update(Vehicle).where(Vehicle.id == t01.vehicle_id).values(is_active=False)
        )

    cancelled = await control(world, C.WEITER_SUCHEN, t02.id)
    inactive = await control(world, C.WEITER_SUCHEN, t01.id)

    assert (cancelled.result, cancelled.reason) == (
        ActionResult.INVALID_STATE,
        reasons.TOUR_NOT_PLANNED,
    )
    assert (inactive.result, inactive.reason) == (
        ActionResult.INVALID_STATE,
        reasons.VEHICLE_INACTIVE,
    )
    assert await jobs(world) == []


async def test_a_request_for_a_tour_no_longer_planned_is_dropped(
    telegram_world: TelegramWorld,
) -> None:
    world = telegram_world
    t02 = await tour(world, "T-02")
    assert (await control(world, C.WEITER_SUCHEN, t02.id)).result is ActionResult.APPLIED
    async with world.sessions() as session, session.begin():
        await cancel_tour(session, world.clock, t02.id, person_id=await person(world))
    before = len(await runs(world, "T-02"))

    assert await run_requests(world) == 0

    assert await jobs(world) == []
    assert len(await runs(world, "T-02")) == before


async def test_a_request_whose_tour_is_busy_waits_for_the_next_pass(
    telegram_world: TelegramWorld,
) -> None:
    """A Takt search of the same tour by another worker holds the lock: not waited for."""
    world = telegram_world
    t01 = await tour(world)
    assert (await control(world, C.WEITER_SUCHEN, t01.id)).result is ActionResult.APPLIED
    async with world.sessions() as busy, busy.begin():
        await busy.get(Tour, t01.id, with_for_update=True)
        assert await run_requests(world) == 0
    assert len(await jobs(world)) == 1
    assert await run_requests(world) == 1


# --- „Voll“ and „Wieder im Takt suchen“ (DATA_MODEL 5.1, J81) ------------------------------------


async def test_voll_stops_the_takt_and_wieder_im_takt_resumes_it(
    telegram_world: TelegramWorld,
) -> None:
    world = telegram_world
    t01 = await tour(world)
    admin = await person(world)

    full = await control(world, C.VOLL, t01.id)

    assert full.result is ActionResult.APPLIED
    after = await tour(world)
    assert (after.status, after.next_search_at, after.updated_at) == (
        "VOLL",
        None,
        world.clock.now(),
    )
    (changed,) = await events(world, "TOUR_STATUS_CHANGED")
    assert (changed.status_before, changed.status_after, changed.actor_type, changed.actor_id) == (
        "AKTIV",
        "VOLL",
        "WEB",
        admin,
    )
    assert (await actions(world))[-1].payload == {"status": ["AKTIV", "VOLL"]}
    async with world.sessions() as session:
        due = await repository.claim_due_tour(session, world.clock.now() + timedelta(days=9))
        assert due is None or due.id != t01.id  # no Takt any more

    again = await control(world, C.VOLL, t01.id)
    assert (again.result, again.reason) == (ActionResult.INVALID_STATE, reasons.ALREADY_FULL)

    world.clock.advance(minutes=5)
    resumed = await control(world, C.TAKT_FORTSETZEN, t01.id)

    assert resumed.result is ActionResult.APPLIED
    after = await tour(world)
    assert (after.status, after.next_search_at) == ("AKTIV", world.clock.now())
    assert [(e.status_before, e.status_after) for e in await events(world, "TOUR_STATUS_CHANGED")][
        -1
    ] == ("VOLL", "AKTIV")
    async with world.sessions() as session:
        due = await repository.claim_due_tour(session, world.clock.now(), exclude=[])
        assert due is not None
    not_full = await control(world, C.TAKT_FORTSETZEN, t01.id)
    assert (not_full.result, not_full.reason) == (ActionResult.INVALID_STATE, reasons.NOT_FULL)


async def test_hits_shown_at_a_full_tour_stay_decidable(telegram_world: TelegramWorld) -> None:
    """J73: the dispatcher decides; „Voll“ only stops the Takt."""
    world = telegram_world
    await show(world)
    assert (await control(world, C.VOLL, (await tour(world)).id)).result is ActionResult.APPLIED

    taken = await decide(world, await candidate(world, "MOCK-0001"), Decision.UEBERNEHMEN)

    assert taken.result is ActionResult.APPLIED
    assert (await tour(world)).status == "VOLL"  # a takeover does not resume the Takt (J81)


async def test_a_withdrawal_keeps_a_full_tour_full(telegram_world: TelegramWorld) -> None:
    """J81: „Zurückziehen“ changes no tour status; the admin resumes the Takt himself."""
    world = telegram_world
    await show(world)
    target = await candidate(world, "MOCK-0001")
    assert (await decide(world, target, Decision.UEBERNEHMEN)).result is ActionResult.APPLIED
    assert (await control(world, C.VOLL, (await tour(world)).id)).result is ActionResult.APPLIED

    assert (await decide(world, target, Decision.ZURUECKZIEHEN)).result is ActionResult.APPLIED

    assert ((await tour(world)).status, (await tour(world)).next_search_at) == ("VOLL", None)


# --- stop and resume the search of a gap (J43, J45) ----------------------------------------------


async def test_the_search_of_a_gap_stops_and_resumes_from_the_web(
    telegram_world: TelegramWorld,
) -> None:
    world = telegram_world
    gap = await open_gap(world)
    admin = await person(world)

    stopped = await control(world, C.SUCHE_ABBRECHEN, gap.id)

    assert stopped.result is ActionResult.APPLIED
    after = await open_gap(world)
    assert (after.search_stopped_at, after.search_stopped_by) == (world.clock.now(), admin)
    record = (await actions(world))[-1]
    assert (record.action, record.result, record.payload) == (
        "SUCHE_ABBRECHEN",
        "APPLIED",
        {"search": "stopped"},
    )
    applied = (await events(world, "ACTION_APPLIED"))[-1]
    assert (applied.gap_id, applied.tour_id) == (gap.id, gap.tour_id)
    assert (await search(world))["SEARCH_STOPPED"] == 1

    twice = await control(world, C.SUCHE_ABBRECHEN, gap.id)
    assert (twice.result, twice.reason) == (ActionResult.INVALID_STATE, reasons.ALREADY_STOPPED)
    assert (await actions(world))[-1].payload == {
        "status": "AKTIV",
        "reason": "ALREADY_STOPPED",
        "gap_status": "OFFEN",
    }

    resumed = await control(world, C.SUCHE_FORTSETZEN, gap.id)
    assert resumed.result is ActionResult.APPLIED
    after = await open_gap(world)
    assert (after.search_stopped_at, after.search_stopped_by) == (None, None)
    record = (await actions(world))[-1]
    assert (record.action, record.result, record.source, record.person_id, record.payload) == (
        "SUCHE_FORTSETZEN",
        "APPLIED",
        "WEB",
        admin,
        {"search": "resumed"},
    )
    applied = (await events(world, "ACTION_APPLIED"))[-1]
    assert (applied.actor_type, applied.actor_id) == ("WEB", admin)
    assert (applied.gap_id, applied.tour_id) == (gap.id, gap.tour_id)
    assert (applied.details["action"], applied.details["search"]) == ("SUCHE_FORTSETZEN", "resumed")
    assert "SEARCH_STOPPED" not in await search(world)
    again = await control(world, C.SUCHE_FORTSETZEN, gap.id)
    assert (again.result, again.reason) == (ActionResult.INVALID_STATE, reasons.NOT_STOPPED)


async def test_a_gap_no_longer_open_cannot_be_stopped(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    await show(world)
    gap = await open_gap(world)
    target = await candidate(world, "MOCK-0001")
    assert (await decide(world, target, Decision.UEBERNEHMEN)).result is ActionResult.APPLIED

    result = await control(world, C.SUCHE_ABBRECHEN, gap.id)  # the gap is BELEGT now (J44)

    assert (result.result, result.reason) == (ActionResult.INVALID_STATE, reasons.GAP_NOT_OPEN)
    assert (await actions(world))[-1].payload["gap_status"] == "BELEGT"


# --- rights, keys and targets (SECURITY T3 to T5) -----------------------------------------------


@pytest.mark.parametrize("wanted", list(TourControl))
async def test_a_person_without_the_right_changes_nothing_and_is_audited(
    telegram_world: TelegramWorld, wanted: TourControl
) -> None:
    world = telegram_world
    t01 = await tour(world)
    target = (await open_gap(world)).id if wanted.on_gap else t01.id

    result = await control(world, wanted, target, who=MEMBER_TELEGRAM_ID)

    assert (result.result, result.reason) == (ActionResult.DENIED, "NOT_ALLOWED")
    record = (await actions(world))[-1]
    assert (record.action, record.result, record.source, record.person_id) == (
        wanted.value,
        "DENIED",
        "WEB",
        await person(world, MEMBER_TELEGRAM_ID),
    )
    (denied,) = await events(world, "ACTION_DENIED")
    assert (denied.actor_type, denied.details["action"]) == ("WEB", wanted.value)
    after = await tour(world)
    assert (after.status, after.next_search_at) == (t01.status, t01.next_search_at)
    assert (await open_gap(world)).search_stopped_at is None
    assert await jobs(world) == []


async def test_the_same_token_twice_acts_once(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    t01 = await tour(world)
    one_time = key()

    first = await control(world, C.VOLL, t01.id, one_time=one_time)
    second = await control(world, C.TAKT_FORTSETZEN, t01.id, one_time=one_time)

    assert (first.result, second.result) == (ActionResult.APPLIED, ActionResult.DUPLICATE)
    assert (await tour(world)).status == "VOLL"
    assert [a.result for a in await actions(world)] == ["APPLIED"]
    assert len(await events(world, "ACTION_DUPLICATE")) == 1


async def test_the_same_token_at_the_same_time_acts_once(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    t01 = await tour(world)
    one_time = key()

    results = await asyncio.gather(
        control(world, C.WEITER_SUCHEN, t01.id, one_time=one_time),
        control(world, C.WEITER_SUCHEN, t01.id, one_time=one_time),
    )

    assert sorted(r.result.value for r in results) == ["APPLIED", "DUPLICATE"]
    assert len(await jobs(world)) == 1


async def test_a_token_not_made_by_the_session_is_refused(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    t01 = await tour(world)

    result = await tour_control.from_web(
        world.sessions, world.clock, await person(world), C.VOLL, t01.id, None
    )

    assert (result.result, result.reason) == (ActionResult.DENIED, tour_control.INVALID_TOKEN)
    assert (await actions(world))[-1].payload == {"reason": "INVALID_TOKEN"}
    assert (await tour(world)).status == "AKTIV"


@pytest.mark.parametrize("wanted", [C.VOLL, C.SUCHE_ABBRECHEN])
async def test_an_unknown_target_is_refused(
    telegram_world: TelegramWorld, wanted: TourControl
) -> None:
    world = telegram_world

    result = await control(world, wanted, uuid.UUID(int=7))

    assert (result.result, result.reason) == (ActionResult.DENIED, decisions.TARGET)
    assert (await actions(world))[-1].payload == {"reason": "TARGET"}


async def test_a_tour_id_is_no_gap_and_a_gap_id_no_tour(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    t01, gap = await tour(world), await open_gap(world)

    on_tour = await control(world, C.SUCHE_ABBRECHEN, t01.id)
    on_gap = await control(world, C.VOLL, gap.id)

    assert (on_tour.reason, on_gap.reason) == (decisions.TARGET, decisions.TARGET)


async def test_a_callers_target_check_refuses(telegram_world: TelegramWorld) -> None:
    """Telegram's check of the pressed message (T5) through the same use case."""
    world = telegram_world
    t01 = await tour(world)

    async def never(_tour: Tour, _gap: Gap | None) -> bool:
        return False

    async with world.sessions() as session, session.begin():
        admin = await session.get(Person, await person(world))
        check = await check_person_permission(session, await person(world), C.VOLL.action)
        result = await tour_control.control(
            session,
            world.clock,
            Origin.of(ActionSource.TELEGRAM, "cb-control", admin, ADMIN_TELEGRAM_ID),
            C.VOLL,
            t01.id,
            check,
            target=never,
        )

    assert (result.result, result.reason) == (ActionResult.DENIED, decisions.TARGET)
    assert (await tour(world)).status == "AKTIV"


# --- „Mehr anzeigen“ (J79): the next N held-back hits of the tour ---------------------------------


async def hold_back(world: TelegramWorld) -> dict[str, Candidate]:
    """Four held-back hits of T-01 with ranks -0010 > -0005 > -0004 > -0003, N = 2."""
    await show(world)
    ranked = {"MOCK-0003": "0.1000", "MOCK-0004": "0.2000", "MOCK-0005": "0.3000"}
    ranked["MOCK-0010"] = "0.4000"
    held = {public_id: await candidate(world, public_id) for public_id in ranked}
    async with world.sessions() as session, session.begin():
        await SettingsService(session, world.clock).set(
            "notify.results_per_run", 2, changed_by=None, comment="test"
        )
        for public_id, rank in ranked.items():
            await session.execute(
                update(Candidate)
                .where(Candidate.id == held[public_id].id)
                .values(status="ZURUECKGESTELLT", outcome="TREFFER", rank_score=Decimal(rank))
            )
    return held


async def statuses(world: TelegramWorld, held: dict[str, Candidate]) -> dict[str, str]:
    return {public_id: (await candidate(world, public_id)).status for public_id in held}


async def test_mehr_anzeigen_shows_the_next_n_best_hits(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    held = await hold_back(world)
    t01 = await tour(world)
    admin = await person(world)

    first = await control(world, C.MEHR_ANZEIGEN, t01.id)

    assert (first.result, first.shown, first.held) == (ActionResult.APPLIED, 2, 2)
    assert await statuses(world, held) == {
        "MOCK-0003": "ZURUECKGESTELLT",
        "MOCK-0004": "ZURUECKGESTELLT",
        "MOCK-0005": "GEMELDET",
        "MOCK-0010": "GEMELDET",
    }
    shown = [
        e
        for e in await events(world, "CANDIDATE_STATUS_CHANGED")
        if e.status_before == "ZURUECKGESTELLT"
    ]
    assert {(e.status_after, e.actor_type, e.actor_id, e.details["shown"]) for e in shown} == {
        ("GEMELDET", "WEB", admin, "MEHR_ANZEIGEN")
    }
    assert {e.candidate_id for e in shown} == {held["MOCK-0005"].id, held["MOCK-0010"].id}
    assert (await actions(world))[-1].payload == {"shown": 2, "held_back": 2}

    second = await control(world, C.MEHR_ANZEIGEN, t01.id)
    assert (second.shown, second.held) == (2, 0)
    assert set((await statuses(world, held)).values()) == {"GEMELDET"}

    nothing = await control(world, C.MEHR_ANZEIGEN, t01.id)
    assert (nothing.result, nothing.reason) == (ActionResult.INVALID_STATE, reasons.NOTHING_HELD)


async def test_shown_by_mehr_anzeigen_the_hit_can_be_decided(
    telegram_world: TelegramWorld,
) -> None:
    world = telegram_world
    held = await hold_back(world)
    before = await decide(world, held["MOCK-0010"], Decision.ABLEHNEN)
    assert before.result is ActionResult.INVALID_STATE  # held back: not decidable yet

    assert (await control(world, C.MEHR_ANZEIGEN, (await tour(world)).id)).shown == 2

    after = await decide(world, held["MOCK-0010"], Decision.ABLEHNEN)
    assert after.result is ActionResult.APPLIED


async def test_mehr_anzeigen_leaves_other_tours_alone(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    held = await hold_back(world)

    result = await control(world, C.MEHR_ANZEIGEN, (await tour(world, "T-02")).id)

    assert (result.result, result.reason) == (ActionResult.INVALID_STATE, reasons.NOTHING_HELD)
    assert set((await statuses(world, held)).values()) == {"ZURUECKGESTELLT"}


# --- Mehrfachtreffer: „Übernehme ich“ gives the offer away elsewhere (ARCHITECTURE 9) -------------


async def at_both(
    world: TelegramWorld, public_id: str = "MOCK-0003"
) -> tuple[Candidate, Candidate]:
    """The offer shown at T-01 (XX-TS 001) and, set by hand, at T-02 (XX-TS 002)."""
    await show(world)
    await search(world, "T-02")
    there = await candidate(world, public_id, "T-02")
    await set_status(world, there, status="GEMELDET", outcome="PRUEFFALL")
    return await candidate(world, public_id), await candidate(world, public_id, "T-02")


async def test_uebernehme_ich_gives_the_offer_away_at_the_other_vehicle(
    telegram_world: TelegramWorld,
) -> None:
    world = telegram_world
    here, there = await at_both(world)
    evaluated = list(there.reason_codes)

    taken = await decide(world, here, Decision.UEBERNEHMEN)

    assert taken.result is ActionResult.APPLIED
    given = await candidate(world, "MOCK-0003", "T-02")
    assert given.status == "VERGEBEN"
    assert given.reason_codes[0] == {
        "code": "ALREADY_TAKEN",
        "severity": "exclusion",
        "message_de": "An ein anderes Kennzeichen vergeben",
        "values": {"plate": "XX-TS 001"},
    }
    assert given.reason_codes[1:] == evaluated
    change = [
        e
        for e in await events(world, "CANDIDATE_STATUS_CHANGED")
        if e.candidate_id == there.id and e.status_after == "VERGEBEN"
    ]
    assert [(e.status_before, e.actor_type, e.reason_codes) for e in change] == [
        ("GEMELDET", "SYSTEM", ["ALREADY_TAKEN"])
    ]
    assert change[0].details == {"taken_candidate_id": str(here.id)}
    assert "MOCK-0003" not in repr(change[0].details)  # the audit names the offer by id only

    late = await decide(world, there, Decision.UEBERNEHMEN)

    assert (late.result, late.status, late.taken_by) == (
        ActionResult.INVALID_STATE,
        "VERGEBEN",
        "XX-TS 001",
    )
    assert (await candidate(world, "MOCK-0003")).status == "UEBERNOMMEN"


@pytest.mark.parametrize(
    ("status", "outcome", "after"),
    [
        ("BEREIT", "PRUEFFALL", "VERGEBEN"),
        ("ZURUECKGESTELLT", "TREFFER", "VERGEBEN"),
        ("ABGELEHNT", "PRUEFFALL", "ABGELEHNT"),  # a decision stays
        ("VERWORFEN", "VERWORFEN", "VERWORFEN"),
    ],
)
async def test_open_candidates_are_given_away_decided_ones_stay(
    telegram_world: TelegramWorld, status: str, outcome: str, after: str
) -> None:
    world = telegram_world
    here, there = await at_both(world)
    await set_status(world, there, status=status, outcome=outcome)

    assert (await decide(world, here, Decision.UEBERNEHMEN)).result is ActionResult.APPLIED

    assert (await candidate(world, "MOCK-0003", "T-02")).status == after


async def test_two_sessions_clicking_at_the_same_time_take_the_offer_once(
    telegram_world: TelegramWorld,
) -> None:
    """The cross-vehicle lock: both decisions lock the tours of all open candidates of the offer
    in the same order, so they meet; the second finds its candidate VERGEBEN."""
    world = telegram_world
    here, there = await at_both(world)

    results = await asyncio.gather(
        decide(world, here, Decision.UEBERNEHMEN), decide(world, there, Decision.UEBERNEHMEN)
    )

    assert sorted(r.result.value for r in results) == ["APPLIED", "INVALID_STATE"]
    late = next(r for r in results if r.result is ActionResult.INVALID_STATE)
    assert late.status == "VERGEBEN"
    found = {(await candidate(world, "MOCK-0003", label)).status for label in ("T-01", "T-02")}
    assert found == {"UEBERNOMMEN", "VERGEBEN"}
    assert late.taken_by in ("XX-TS 001", "XX-TS 002")


async def test_the_second_click_waits_for_the_first_and_then_finds_it_given_away(
    telegram_world: TelegramWorld,
) -> None:
    """Deterministic: session A has taken the offer but not committed; session B waits for A's
    locks, then answers „vergeben an XX-TS 001“."""
    world = telegram_world
    here, there = await at_both(world)
    admin_id = await person(world)

    async with world.sessions() as first, first.begin():
        admin = await first.get(Person, admin_id)
        check = await check_person_permission(first, admin_id, Decision.UEBERNEHMEN.action)
        applied = await decisions.decide(
            first,
            world.clock,
            Origin.of(ActionSource.WEB, key(), admin),
            Decision.UEBERNEHMEN,
            here.id,
            check,
        )
        assert applied.result is ActionResult.APPLIED
        waiting = asyncio.create_task(decide(world, there, Decision.UEBERNEHMEN))
        await asyncio.sleep(0.5)
        assert not waiting.done()  # blocked by the lock of A
    late = await asyncio.wait_for(waiting, timeout=10)

    assert (late.result, late.status, late.taken_by) == (
        ActionResult.INVALID_STATE,
        "VERGEBEN",
        "XX-TS 001",
    )


async def test_while_the_order_stands_the_offer_stays_given_away(
    telegram_world: TelegramWorld,
) -> None:
    world = telegram_world
    here, _there = await at_both(world)
    assert (await decide(world, here, Decision.UEBERNEHMEN)).result is ActionResult.APPLIED

    counts = await search(world, "T-02")

    assert counts["order"] >= 1  # not evaluated: it is an order (J72)
    assert (await candidate(world, "MOCK-0003", "T-02")).status == "VERGEBEN"


async def test_after_a_withdrawal_the_next_search_evaluates_it_again(
    telegram_world: TelegramWorld,
) -> None:
    """J80: the order is withdrawn; the next run that finds the offer evaluates it again at the
    other vehicle (VERGEBEN -> BEREIT or VERWORFEN), and „vergeben an“ is gone."""
    world = telegram_world
    here, there = await at_both(world)
    assert (await decide(world, here, Decision.UEBERNEHMEN)).result is ActionResult.APPLIED
    assert (await decide(world, here, Decision.ZURUECKZIEHEN)).result is ActionResult.APPLIED
    assert (await candidate(world, "MOCK-0003", "T-02")).status == "VERGEBEN"  # until found

    await search(world, "T-02")

    again = await candidate(world, "MOCK-0003", "T-02")
    assert again.status in ("BEREIT", "VERWORFEN")
    assert "ALREADY_TAKEN" not in [found["code"] for found in again.reason_codes]
    back = [
        e
        for e in await events(world, "CANDIDATE_STATUS_CHANGED")
        if e.candidate_id == there.id and e.status_before == "VERGEBEN"
    ]
    assert [(e.actor_type, e.details["reevaluated"]) for e in back] == [("SYSTEM", True)]


async def test_a_released_offer_excluded_meanwhile_is_discarded(
    telegram_world: TelegramWorld,
) -> None:
    """J80 with J77: excluded for all vehicles in between, it is discarded without routing."""
    world = telegram_world
    here, _there = await at_both(world)
    assert (await decide(world, here, Decision.UEBERNEHMEN)).result is ActionResult.APPLIED
    assert (await decide(world, here, Decision.ZURUECKZIEHEN)).result is ActionResult.APPLIED
    await search(world)  # the way back of T-01 again: MOCK-0003 is a new hit there (J71)
    await show(world)
    again_here = await candidate(world, "MOCK-0003")
    assert (await decide(world, again_here, Decision.ABLEHNEN)).result is ActionResult.APPLIED
    excluded = await decide(world, again_here, Decision.AUSSCHLIESSEN_ALLE)
    assert excluded.result is ActionResult.APPLIED

    await search(world, "T-02")

    there = await candidate(world, "MOCK-0003", "T-02")
    assert (there.status, [found["code"] for found in there.reason_codes]) == (
        "VERWORFEN",
        ["EXCLUDED_BY_ADMIN"],
    )


async def test_requests_are_part_of_every_worker_pass(telegram_world: TelegramWorld) -> None:
    from dispo_assistent.worker.loop import worker_pass

    world = telegram_world
    t01 = await tour(world)
    assert (await control(world, C.VOLL, t01.id)).result is ActionResult.APPLIED
    assert (await control(world, C.WEITER_SUCHEN, t01.id)).result is ActionResult.APPLIED
    async with world.sessions() as session, session.begin():
        await session.execute(
            update(Tour).where(Tour.id != t01.id).values(next_search_at=None)  # nothing else due
        )

    processed = await worker_pass(
        world.sessions,
        world.clock,
        freight_search=MockFreightSearch(world.clock, OFFERS),
        routing=world.routing,
        max_pages=5,
        log=LOG,
        notifier=None,
    )

    assert processed == 1
    assert await jobs(world) == []  # done; only the deletion job (LOESCHUNG) may stay
    assert (await runs(world))[-1].trigger == "WEITER_SUCHEN"
