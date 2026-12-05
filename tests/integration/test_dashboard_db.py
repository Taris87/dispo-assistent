"""The dashboard instead of Telegram against PostgreSQL (WP 2.4; ARCHITECTURE 9, 11.4; DATA_MODEL
5.2; J65): with the bot switched off the worker sends nothing and shows the best N per vehicle;
decisions from the web app go through the same use case as the buttons in Telegram, with the
right checked, a row lock and a one-time action token (SECURITY T3 to T5)."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Sequence

import pytest
from sqlalchemy import select, update

from dispo_assistent.audit.models import AuditEvent
from dispo_assistent.core.logging import get_logger
from dispo_assistent.exchange.mock import MockFreightSearch
from dispo_assistent.matching.models import Candidate
from dispo_assistent.offers.models import Offer
from dispo_assistent.persons.models import Person
from dispo_assistent.settings.service import SettingsService
from dispo_assistent.telegram.models import AdminActionRecord, Notification
from dispo_assistent.telegram.schemas import ActionResult
from dispo_assistent.tours.models import Gap, Tour
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.worker import offer_actions
from dispo_assistent.worker.decisions import Decision, DecisionResult
from dispo_assistent.worker.display import DisplayReport, display_pending
from dispo_assistent.worker.loop import worker_pass

from .conftest import ADMIN_TELEGRAM_ID, MEMBER_TELEGRAM_ID, ROOT, TelegramWorld

pytestmark = pytest.mark.integration
LOG = get_logger("dispo_assistent.worker")
SHOWN = {"MOCK-0001", "MOCK-0003", "MOCK-0004", "MOCK-0005", "MOCK-0010"}


async def show(world: TelegramWorld) -> DisplayReport:
    return await display_pending(world.sessions, world.clock, log=LOG)


async def candidates_by_offer(world: TelegramWorld) -> dict[str, Candidate]:
    async with world.sessions() as session:
        rows = await session.execute(
            select(Offer.public_id, Candidate).join(Offer, Offer.id == Candidate.offer_id)
        )
        return {str(public_id): candidate for public_id, candidate in rows.all()}


async def notifications(world: TelegramWorld) -> Sequence[Notification]:
    async with world.sessions() as session:
        return (await session.scalars(select(Notification))).all()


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


async def person(world: TelegramWorld, telegram_user_id: int) -> uuid.UUID:
    async with world.sessions() as session:
        found = await session.scalar(
            select(Person.id).where(Person.telegram_user_id == telegram_user_id)
        )
    assert found is not None
    return found


async def decide(
    world: TelegramWorld,
    public_id: str,
    decision: Decision,
    key: str | None,
    *,
    who: int = ADMIN_TELEGRAM_ID,
) -> DecisionResult:
    candidate = (await candidates_by_offer(world))[public_id]
    return await offer_actions.decide(
        world.sessions, world.clock, await person(world, who), candidate.id, decision, key
    )


# --- the worker without the bot ------------------------------------------------------------------


async def test_without_the_bot_the_worker_sends_nothing_and_shows_the_choice(
    telegram_world: TelegramWorld,
) -> None:
    world = telegram_world

    processed = await worker_pass(
        world.sessions,
        world.clock,
        freight_search=MockFreightSearch(world.clock, ROOT / "fixtures/exchange/freight-offers"),
        routing=world.routing,
        max_pages=5,
        log=LOG,
        notifier=None,
    )

    assert processed == 1  # T-02 is due; T-01 was searched by the fixture
    assert world.telegram.messages == {}
    assert world.telegram.topics == {}
    assert await notifications(world) == []
    found = await candidates_by_offer(world)
    assert {p for p, c in found.items() if c.status == "GEMELDET"} == SHOWN
    changes = await events(world, "CANDIDATE_STATUS_CHANGED")
    shown = [e for e in changes if e.status_after == "GEMELDET"]
    assert len(shown) == len(SHOWN)
    assert {(e.actor_type, e.status_before) for e in shown} == {("SYSTEM", "BEREIT")}
    assert all(e.details == {"shown": "DASHBOARD"} for e in shown)
    assert await events(world, "NOTIFICATION_SENT") == []


async def test_a_second_pass_shows_nothing_new(telegram_world: TelegramWorld) -> None:
    first = await show(telegram_world)
    again = await show(telegram_world)

    assert (first.shown, first.held_back) == (5, 0)
    assert (again.shown, again.held_back) == (0, 0)


async def test_hits_beyond_the_limit_are_held_back(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    async with world.sessions() as session, session.begin():
        await SettingsService(session, world.clock).set(
            "notify.results_per_run", 1, changed_by=None, comment="test"
        )
        await session.execute(
            update(Candidate)
            .where(
                Candidate.offer_id.in_(
                    select(Offer.id).where(Offer.public_id.in_(["MOCK-0004", "MOCK-0005"]))
                )
            )
            .values(outcome="TREFFER", rank_score=0.0001, reason_codes=[])
        )

    report = await show(world)

    assert (report.shown, report.held_back) == (3, 2)  # best hit + review cases -0003, -0010
    found = await candidates_by_offer(world)
    assert found["MOCK-0001"].status == "GEMELDET"
    assert {found["MOCK-0004"].status, found["MOCK-0005"].status} == {"ZURUECKGESTELLT"}


async def test_a_hit_belongs_only_to_the_vehicle_of_its_gap(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    await show(world)

    async with world.sessions() as session:
        rows = (
            await session.execute(
                select(Candidate.vehicle_id, Tour.vehicle_id, Vehicle.plate)
                .join(Gap, Gap.id == Candidate.gap_id)
                .join(Tour, Tour.id == Gap.tour_id)
                .join(Vehicle, Vehicle.id == Candidate.vehicle_id)
                .where(Candidate.status == "GEMELDET")
            )
        ).all()

    assert len(rows) == len(SHOWN)
    assert all(candidate == tour for candidate, tour, _ in rows)
    assert {plate for _, _, plate in rows} == {"XX-TS 001"}  # Köln -> Hamburg is T-01's way back


# --- deciding from the web app -------------------------------------------------------------------


async def test_a_decision_from_the_web_changes_the_status_with_audit(
    telegram_world: TelegramWorld,
) -> None:
    world = telegram_world
    await show(world)
    admin = await person(world, ADMIN_TELEGRAM_ID)

    result = await decide(world, "MOCK-0001", Decision.UEBERNEHMEN, "web:" + "a" * 32)

    assert result.result is ActionResult.APPLIED
    assert (await candidates_by_offer(world))["MOCK-0001"].status == "UEBERNOMMEN"
    (record,) = await actions(world)
    assert (record.source, record.action, record.result) == ("WEB", "UEBERNEHMEN", "APPLIED")
    assert (record.callback_id, record.person_id, record.telegram_user_id) == (
        "web:" + "a" * 32,
        admin,
        None,
    )
    assert record.tour_id is not None and record.vehicle_id is not None
    (applied,) = await events(world, "ACTION_APPLIED")
    assert (applied.actor_type, applied.actor_id) == ("WEB", admin)
    assert applied.details["source"] == "WEB"
    change = [e for e in await events(world, "CANDIDATE_STATUS_CHANGED") if e.actor_type == "WEB"]
    assert [(e.status_before, e.status_after, e.actor_id) for e in change] == [
        ("GEMELDET", "UEBERNOMMEN", admin)
    ]


async def test_rejecting_from_the_web(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    await show(world)

    result = await decide(world, "MOCK-0003", Decision.ABLEHNEN, "web:" + "b" * 32)

    assert result.result is ActionResult.APPLIED
    assert (await candidates_by_offer(world))["MOCK-0003"].status == "ABGELEHNT"
    (record,) = await actions(world)
    assert (record.action, record.result) == ("ABLEHNEN", "APPLIED")


async def test_the_same_token_twice_acts_once(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    await show(world)
    key = "web:" + "c" * 32

    first = await decide(world, "MOCK-0001", Decision.UEBERNEHMEN, key)
    second = await decide(world, "MOCK-0001", Decision.UEBERNEHMEN, key)
    third = await decide(world, "MOCK-0001", Decision.ABLEHNEN, key)

    assert [r.result for r in (first, second, third)] == [
        ActionResult.APPLIED,
        ActionResult.DUPLICATE,
        ActionResult.DUPLICATE,
    ]
    assert (await candidates_by_offer(world))["MOCK-0001"].status == "UEBERNOMMEN"
    assert len(await actions(world)) == 1
    assert len(await events(world, "ACTION_DUPLICATE")) == 2
    changes = [e for e in await events(world, "CANDIDATE_STATUS_CHANGED") if e.actor_type == "WEB"]
    assert len(changes) == 1


async def test_the_same_token_at_the_same_time_acts_once(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    await show(world)
    key = "web:" + "d" * 32

    results = await asyncio.gather(
        decide(world, "MOCK-0001", Decision.UEBERNEHMEN, key),
        decide(world, "MOCK-0001", Decision.UEBERNEHMEN, key),
    )

    assert sorted(r.result.value for r in results) == ["APPLIED", "DUPLICATE"]
    assert (await candidates_by_offer(world))["MOCK-0001"].status == "UEBERNOMMEN"
    assert [a.result for a in await actions(world)] == ["APPLIED"]
    assert len(await events(world, "ACTION_DUPLICATE")) == 1


async def test_a_second_token_after_the_decision_changes_nothing(
    telegram_world: TelegramWorld,
) -> None:
    world = telegram_world
    await show(world)
    await decide(world, "MOCK-0001", Decision.UEBERNEHMEN, "web:" + "e" * 32)

    again = await decide(world, "MOCK-0001", Decision.ABLEHNEN, "web:" + "f" * 32)

    assert again.result is ActionResult.INVALID_STATE
    assert again.status is not None and again.status.value == "UEBERNOMMEN"
    assert (await candidates_by_offer(world))["MOCK-0001"].status == "UEBERNOMMEN"
    assert [(a.result, a.payload) for a in await actions(world)] == [
        ("APPLIED", {}),
        ("INVALID_STATE", {"status": "UEBERNOMMEN", "gap_status": "BELEGT"}),
    ]
    (invalid,) = await events(world, "ACTION_INVALID_STATE")
    assert invalid.actor_type == "WEB"


async def test_a_manipulated_token_is_refused_with_audit(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    await show(world)

    result = await decide(world, "MOCK-0001", Decision.UEBERNEHMEN, None)

    assert (result.result, result.reason) == (ActionResult.DENIED, "INVALID_TOKEN")
    assert (await candidates_by_offer(world))["MOCK-0001"].status == "GEMELDET"
    (record,) = await actions(world)
    assert (record.source, record.result, record.payload) == (
        "WEB",
        "DENIED",
        {"reason": "INVALID_TOKEN"},
    )
    assert record.callback_id is None
    (denied,) = await events(world, "ACTION_DENIED")
    assert (denied.actor_type, denied.details["reason"]) == ("WEB", "INVALID_TOKEN")


async def test_a_person_without_the_right_is_refused_with_audit(
    telegram_world: TelegramWorld,
) -> None:
    world = telegram_world
    await show(world)
    member = await person(world, MEMBER_TELEGRAM_ID)

    result = await decide(
        world, "MOCK-0001", Decision.UEBERNEHMEN, "web:" + "1" * 32, who=MEMBER_TELEGRAM_ID
    )

    assert (result.result, result.reason) == (ActionResult.DENIED, "NOT_ALLOWED")
    assert (await candidates_by_offer(world))["MOCK-0001"].status == "GEMELDET"
    (record,) = await actions(world)
    assert (record.source, record.action, record.result, record.person_id) == (
        "WEB",
        "UEBERNEHMEN",
        "DENIED",
        member,
    )
    (denied,) = await events(world, "ACTION_DENIED")
    assert (denied.actor_type, denied.actor_id) == ("WEB", member)


async def test_an_unknown_candidate_is_no_target(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    admin = await person(world, ADMIN_TELEGRAM_ID)

    result = await offer_actions.decide(
        world.sessions,
        world.clock,
        admin,
        uuid.UUID(int=7),
        Decision.UEBERNEHMEN,
        "web:" + "2" * 32,
    )

    assert (result.result, result.reason) == (ActionResult.DENIED, "TARGET")
    (record,) = await actions(world)
    assert record.payload == {"reason": "TARGET"}


async def test_a_candidate_not_shown_yet_cannot_be_decided(telegram_world: TelegramWorld) -> None:
    result = await decide(telegram_world, "MOCK-0001", Decision.UEBERNEHMEN, "web:" + "3" * 32)

    assert result.result is ActionResult.INVALID_STATE
    assert result.status is not None and result.status.value == "BEREIT"


async def test_a_candidate_of_a_replaced_gap_cannot_be_decided(
    telegram_world: TelegramWorld,
) -> None:
    world = telegram_world
    await show(world)
    async with world.sessions() as session, session.begin():
        await session.execute(update(Gap).values(status="ERSETZT"))

    result = await decide(world, "MOCK-0001", Decision.UEBERNEHMEN, "web:" + "4" * 32)

    assert result.result is ActionResult.INVALID_STATE
    assert result.gap_replaced is True
    assert (await candidates_by_offer(world))["MOCK-0001"].status == "GEMELDET"
    (record,) = await actions(world)
    assert record.payload == {"status": "GEMELDET", "gap_status": "ERSETZT"}
