"""Reporting to the forum against PostgreSQL with a fake Telegram (WP 1.7): plate topics, the
head message per tour, hits and review cases as replies, PENDING -> SENT, no double sending."""

from collections.abc import Sequence

import pytest
from sqlalchemy import func, select, update

from dispo_assistent.audit.models import AuditEvent
from dispo_assistent.core.errors import ProviderUnavailable, ResultUnknown
from dispo_assistent.core.ids import new_id
from dispo_assistent.core.logging import get_logger
from dispo_assistent.matching.models import Candidate
from dispo_assistent.offers.models import Offer
from dispo_assistent.settings.service import SettingsService
from dispo_assistent.telegram.models import Notification
from dispo_assistent.tours.models import Gap, Tour
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.worker.notify import UNCLEAR, NotifyReport, notify_pending

from .conftest import TELEGRAM_CHAT_ID, TelegramWorld

pytestmark = pytest.mark.integration
LOG = get_logger("dispo_assistent.worker")


async def notify(world: TelegramWorld) -> NotifyReport:
    return await notify_pending(world.sessions, world.clock, world.notifier, log=LOG)


async def candidates_by_offer(world: TelegramWorld) -> dict[str, Candidate]:
    async with world.sessions() as session:
        rows = await session.execute(
            select(Offer.public_id, Candidate).join(Offer, Offer.id == Candidate.offer_id)
        )
        return {str(public_id): candidate for public_id, candidate in rows.all()}


async def notifications(world: TelegramWorld) -> Sequence[Notification]:
    async with world.sessions() as session:
        return (await session.scalars(select(Notification))).all()


async def test_topics_heads_and_reports_land_in_the_plate_topic(
    telegram_world: TelegramWorld,
) -> None:
    world = telegram_world
    report = await notify(world)
    assert (report.topics_created, report.headers_sent) == (2, 2)
    assert report.reported == 5  # MOCK-0001 hit; MOCK-0003, -0004, -0005, -0010 review cases
    assert (report.held_back, report.failed, report.unclear) == (0, 0, 0)

    async with world.sessions() as session:
        vehicles = {v.plate: v for v in (await session.scalars(select(Vehicle))).all()}
        tours = {t.source_ref: t for t in (await session.scalars(select(Tour))).all()}
    topic_01 = vehicles["XX-TS 001"].telegram_topic_id
    assert topic_01 is not None
    assert world.telegram.topics[topic_01] == (TELEGRAM_CHAT_ID, "XX-TS 001")
    head_01 = tours["SEED:T-01"].telegram_message_id
    assert head_01 is not None

    in_topic = world.telegram.in_topic(topic_01)
    head, *replies = in_topic
    assert head.message_id == head_01
    assert head.reply_to is None
    assert head.message.text.startswith("<b>Haupttour XX-TS 001</b> · aktiv")
    assert len(replies) == 5
    assert all(reply.reply_to == head_01 for reply in replies)
    assert [reply.message.text.split("\n")[0] for reply in replies] == [
        "<b>Treffer</b> · Rückfahrt",
        "<b>Prüffall</b> · Rückfahrt",
        "<b>Prüffall</b> · Rückfahrt",
        "<b>Prüffall</b> · Rückfahrt",
        "<b>Prüffall</b> · Rückfahrt",
    ]
    # T-02's head is in the other plate topic, not here.
    topic_02 = vehicles["XX-TS 002"].telegram_topic_id
    assert topic_02 is not None
    assert [m.message_id for m in world.telegram.in_topic(topic_02)] == [
        tours["SEED:T-02"].telegram_message_id
    ]

    found = await candidates_by_offer(world)
    reported = {"MOCK-0001", "MOCK-0003", "MOCK-0004", "MOCK-0005", "MOCK-0010"}
    assert {p for p, c in found.items() if c.status == "GEMELDET"} == reported
    rows = await notifications(world)
    assert {row.status for row in rows} == {"SENT"}
    assert sorted(row.kind for row in rows) == ["PRUEFFALL"] * 4 + ["TOUR_KOPF"] * 2 + ["TREFFER"]
    hit = next(row for row in rows if row.kind == "TREFFER")
    assert hit.chat_id == TELEGRAM_CHAT_ID
    assert hit.reply_to_message_id == head_01
    assert hit.offer_content_hash == found["MOCK-0001"].offer_content_hash
    assert "offer_reference" in hit.fields_sent
    assert hit.sent_at == world.clock.now()


async def test_a_second_pass_sends_nothing(telegram_world: TelegramWorld) -> None:
    await notify(telegram_world)
    count = len(telegram_world.telegram.messages)
    again = await notify(telegram_world)
    assert (again.topics_created, again.headers_sent, again.reported) == (0, 0, 0)
    assert len(telegram_world.telegram.messages) == count


async def test_hits_beyond_the_limit_are_held_back(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    async with world.sessions() as session, session.begin():
        await SettingsService(session, world.clock).set(
            "notify.results_per_run", 1, changed_by=None, comment="test"
        )
        # Make two more hits: the review cases of MOCK-0004 and -0005 become hits.
        await session.execute(
            update(Candidate)
            .where(
                Candidate.offer_id.in_(
                    select(Offer.id).where(Offer.public_id.in_(["MOCK-0004", "MOCK-0005"]))
                )
            )
            .values(outcome="TREFFER", rank_score=0.0001, reason_codes=[])
        )
    report = await notify(world)
    assert (report.reported, report.held_back) == (3, 2)  # best hit + review cases -0003, -0010
    found = await candidates_by_offer(world)
    assert found["MOCK-0001"].status == "GEMELDET"
    assert {found["MOCK-0004"].status, found["MOCK-0005"].status} == {"ZURUECKGESTELLT"}


async def test_a_send_failure_is_retried_at_the_next_pass(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    await notify(world)  # topics and heads
    async with world.sessions() as session, session.begin():
        await session.execute(
            update(Notification)
            .where(Notification.kind != "TOUR_KOPF")
            .values(status="FAILED", error="x")
        )
        await session.execute(
            update(Candidate).where(Candidate.status == "GEMELDET").values(status="BEREIT")
        )
    world.telegram.fail_next = ProviderUnavailable("telegram down")
    first = await notify(world)
    assert (first.failed, first.reported) == (1, 4)
    async with world.sessions() as session:
        failed = await session.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(AuditEvent.event_type == "NOTIFICATION_FAILED")
        )
    assert failed == 1
    second = await notify(world)
    assert second.reported == 1
    assert {
        c.status
        for p, c in (await candidates_by_offer(world)).items()
        if p in {"MOCK-0001", "MOCK-0003", "MOCK-0004", "MOCK-0005"}
    } == {"GEMELDET"}


async def test_a_pending_row_from_a_crash_is_not_sent_again(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    found = await candidates_by_offer(world)
    async with world.sessions() as session, session.begin():
        session.add(
            Notification(
                id=new_id(),
                kind="TREFFER",
                candidate_id=found["MOCK-0001"].id,
                vehicle_id=found["MOCK-0001"].vehicle_id,
                chat_id=TELEGRAM_CHAT_ID,
                status="PENDING",
                fields_sent=[],
            )
        )
    report = await notify(world)
    assert report.unclear == 1
    assert report.reported == 4
    after = await candidates_by_offer(world)
    assert after["MOCK-0001"].status == "BEREIT"
    rows = [row for row in await notifications(world) if row.candidate_id == found["MOCK-0001"].id]
    assert [(row.status, row.error) for row in rows] == [("FAILED", UNCLEAR)]


async def test_a_stopped_gap_is_not_searched(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    async with world.sessions() as session, session.begin():
        await session.execute(update(Gap).values(search_stopped_at=world.clock.now()))
        tour = await session.scalar(select(Tour).where(Tour.source_ref == "SEED:T-01"))
        assert tour is not None
        from dispo_assistent.exchange.mock import MockFreightSearch
        from dispo_assistent.worker.search import search_tour

        from .conftest import ROOT

        report = await search_tour(
            session,
            world.clock,
            tour,
            freight_search=MockFreightSearch(
                world.clock, ROOT / "fixtures/exchange/freight-offers"
            ),
            routing=world.routing,
            max_pages=5,
            log=LOG,
        )
    assert report.gaps_searched == 0
    assert dict(report.gaps_skipped) == {"SEARCH_STOPPED": 1}


async def test_a_worker_pass_searches_due_tours_and_then_reports(
    telegram_world: TelegramWorld,
) -> None:
    from dispo_assistent.exchange.mock import MockFreightSearch
    from dispo_assistent.worker.loop import worker_pass

    from .conftest import ROOT

    world = telegram_world
    processed = await worker_pass(
        world.sessions,
        world.clock,
        freight_search=MockFreightSearch(world.clock, ROOT / "fixtures/exchange/freight-offers"),
        routing=world.routing,
        max_pages=5,
        log=LOG,
        notifier=world.notifier,
    )
    assert processed == 1  # T-02 is due; T-01 was searched by the fixture
    assert len(world.telegram.topics) == 2
    heads = [m for m in world.telegram.messages.values() if m.reply_to is None]
    assert len(heads) == 2


async def test_a_timeout_is_unclear_and_never_sent_again(telegram_world: TelegramWorld) -> None:
    """Telegram may have delivered a message whose answer timed out (seen in the test group on
    02.12.2026): the candidate is not sent again, so no duplicate appears."""
    world = telegram_world
    await notify(world)  # topics, heads and the first reports
    async with world.sessions() as session, session.begin():
        await session.execute(
            update(Notification)
            .where(Notification.kind != "TOUR_KOPF")
            .values(status="FAILED", error="x")
        )
        await session.execute(
            update(Candidate).where(Candidate.status == "GEMELDET").values(status="BEREIT")
        )
    world.telegram.fail_next = ResultUnknown("timed out")
    first = await notify(world)
    assert (first.failed, first.reported) == (1, 4)
    second = await notify(world)
    assert second.reported == 0
    rows = await notifications(world)
    assert [row.error for row in rows if row.error not in (None, "x")] == [UNCLEAR]
