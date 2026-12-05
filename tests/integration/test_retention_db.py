"""Deletion job on the loading day against PostgreSQL (WP 1.8, J58).

Offer content and raw data go at the end of the Berlin loading day, the open candidates expire,
audit and candidate figures stay. Orders taken over are archived for accounting (J58).
"""

import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.audit.models import AuditEvent
from dispo_assistent.audit.schemas import ActorType, AuditEventType
from dispo_assistent.core.clock import FixedClock
from dispo_assistent.core.ids import new_id
from dispo_assistent.core.localtime import end_of_local_day
from dispo_assistent.core.logging import get_logger
from dispo_assistent.exchange.mock import MockFreightSearch
from dispo_assistent.matching.models import Candidate
from dispo_assistent.matching.schemas import CandidateStatus
from dispo_assistent.offers.models import Offer, OfferRawPayload
from dispo_assistent.tours.models import Gap, Tour
from dispo_assistent.worker import retention
from dispo_assistent.worker.candidates import change_status
from dispo_assistent.worker.loop import worker_pass
from dispo_assistent.worker.models import Job
from dispo_assistent.worker.notify import notify_pending
from dispo_assistent.worker.retention import (
    DELETION_JOB_ID,
    ERASED_OFFER_CONTENT,
    DeletionReport,
    delete_expired,
    run_deletion_job,
)
from dispo_assistent.worker.views import taken_over

from .conftest import TelegramWorld

pytestmark = pytest.mark.integration
LOG = get_logger("dispo_assistent.worker")
ROOT = Path(__file__).resolve().parents[2]

# telegram_world starts on Monday 07.12.2026, 10:00 Berlin. MOCK-0009 loads on 07.12.,
# MOCK-0001 on 08.12.; in winter the Berlin day ends at 23:00 UTC.
END_OF_0712 = datetime(2026, 12, 7, 23, 0, tzinfo=UTC)
END_OF_0812 = datetime(2026, 12, 8, 23, 0, tzinfo=UTC)


def set_clock(clock: FixedClock, instant: datetime) -> None:
    clock.advance(seconds=(instant - clock.now()).total_seconds())


async def run(world: TelegramWorld) -> DeletionReport | None:
    return await run_deletion_job(world.sessions, world.clock, log=LOG)


async def offer_ids(world: TelegramWorld) -> dict[str, uuid.UUID]:
    async with world.sessions() as session:
        rows = await session.execute(select(Offer.public_id, Offer.id))
        return {str(public_id): offer_id for public_id, offer_id in rows.all()}


def figures(candidate: Candidate) -> dict[str, Any]:
    """Every candidate column but the status: the figures that must survive the deletion."""
    return {
        column.key: getattr(candidate, column.key)
        for column in Candidate.__table__.columns
        if column.key != "status"
    }


async def raw_count(session: AsyncSession, offer_id: uuid.UUID) -> int:
    count = await session.scalar(
        select(func.count())
        .select_from(OfferRawPayload)
        .where(OfferRawPayload.offer_id == offer_id)
    )
    return int(count or 0)


async def events(session: AsyncSession, event_type: AuditEventType) -> list[AuditEvent]:
    return list(
        (await session.scalars(select(AuditEvent).where(AuditEvent.event_type == event_type))).all()
    )


async def offer_event_count(session: AsyncSession, offer_id: uuid.UUID) -> int:
    count = await session.scalar(
        select(func.count()).select_from(AuditEvent).where(AuditEvent.offer_id == offer_id)
    )
    return int(count or 0)


async def the_job(world: TelegramWorld) -> Job:
    async with world.sessions() as session:
        jobs = (await session.scalars(select(Job))).all()
    assert len(jobs) == 1
    assert jobs[0].id == DELETION_JOB_ID
    return jobs[0]


async def test_content_stays_until_the_loading_day_ends_and_goes_then(
    telegram_world: TelegramWorld,
) -> None:
    world = telegram_world
    await notify_pending(world.sessions, world.clock, world.notifier, log=LOG)
    ids = await offer_ids(world)
    offer_id = ids["MOCK-0001"]
    async with world.sessions() as session:
        candidate = await session.scalar(select(Candidate).where(Candidate.offer_id == offer_id))
        assert candidate is not None
        assert candidate.status == CandidateStatus.GEMELDET.value
        before = figures(candidate)
        offer = await session.get(Offer, offer_id)
        assert offer is not None
        id_hash = offer.public_id_hash
        audit_before = set((await session.scalars(select(AuditEvent.id))).all())

    set_clock(world.clock, END_OF_0812 - timedelta(seconds=1))
    await run(world)
    async with world.sessions() as session:
        offer = await session.get(Offer, offer_id)
        assert offer is not None
        assert offer.deleted_at is None
        assert offer.public_id == "MOCK-0001"
        assert offer.pickup_location is not None
        assert await raw_count(session, offer_id) > 0

    set_clock(world.clock, END_OF_0812)
    report = await run(world)
    assert report is not None
    assert report.offers_deleted >= 1
    async with world.sessions() as session:
        offer = await session.get(Offer, offer_id)
        assert offer is not None
        assert offer.deleted_at == END_OF_0812
        for key, value in ERASED_OFFER_CONTENT.items():
            assert getattr(offer, key) == value, key
        assert offer.public_id_hash == id_hash
        assert await raw_count(session, offer_id) == 0

        candidate = await session.scalar(select(Candidate).where(Candidate.offer_id == offer_id))
        assert candidate is not None
        assert candidate.status == CandidateStatus.ABGELAUFEN.value
        assert figures(candidate) == before

        audit_after = set((await session.scalars(select(AuditEvent.id))).all())
        assert audit_before <= audit_after
        deleted = await events(session, AuditEventType.OFFER_DELETED)
        mine = [e for e in deleted if e.offer_id == offer_id]
        assert len(mine) == 1
        assert mine[0].actor_type == ActorType.SYSTEM.value
        assert mine[0].occurred_at == END_OF_0812
        assert "MOCK-0001" not in str(mine[0].details)
        changed = [
            e
            for e in await events(session, AuditEventType.CANDIDATE_STATUS_CHANGED)
            if e.candidate_id == candidate.id and e.status_after == "ABGELAUFEN"
        ]
        assert len(changed) == 1
        assert changed[0].status_before == CandidateStatus.GEMELDET.value
        assert changed[0].actor_type == ActorType.SYSTEM.value


async def test_an_order_taken_over_is_archived_with_its_raw_data(
    telegram_world: TelegramWorld,
) -> None:
    """J58: from "Übernehme ich" on, the offer keeps its content and raw data for accounting."""
    world = telegram_world
    await notify_pending(world.sessions, world.clock, world.notifier, log=LOG)
    offer_id = (await offer_ids(world))["MOCK-0001"]
    async with world.sessions() as session, session.begin():
        candidate = await session.scalar(select(Candidate).where(Candidate.offer_id == offer_id))
        assert candidate is not None
        await change_status(
            session, world.clock, candidate, CandidateStatus.UEBERNOMMEN, actor_type=ActorType.ADMIN
        )
        raw_before = await raw_count(session, offer_id)
    assert raw_before > 0

    set_clock(world.clock, END_OF_0812 + timedelta(hours=1))
    report = await run(world)
    assert report is not None
    async with world.sessions() as session:
        offer = await session.get(Offer, offer_id)
        assert offer is not None
        assert offer.deleted_at is None
        assert offer.public_id == "MOCK-0001"
        assert offer.pickup_location is not None
        assert offer.price_amount is not None
        assert await raw_count(session, offer_id) == raw_before
        candidate = await session.scalar(select(Candidate).where(Candidate.offer_id == offer_id))
        assert candidate is not None
        assert candidate.status == CandidateStatus.UEBERNOMMEN.value
        assert not [
            e for e in await events(session, AuditEventType.OFFER_DELETED) if e.offer_id == offer_id
        ]
        tour = await session.scalar(select(Tour).where(Tour.source_ref == "SEED:T-01"))
        assert tour is not None
        orders = await taken_over(session, tour.id)
        assert len(orders) == 1
        assert orders[0] is not None  # /status still shows the order (J46)
        assert orders[0].public_id == "MOCK-0001"
        audit_count = await offer_event_count(session, offer_id)

    set_clock(world.clock, END_OF_0812 + timedelta(days=1))
    assert await run(world) is not None  # the next daily run leaves the order alone
    async with world.sessions() as session:
        offer = await session.get(Offer, offer_id)
        assert offer is not None
        assert offer.deleted_at is None
        assert await raw_count(session, offer_id) == raw_before
        assert await offer_event_count(session, offer_id) == audit_count


async def test_another_vehicles_hit_on_an_archived_order_expires(
    telegram_world: TelegramWorld,
) -> None:
    """A multiple hit: one vehicle takes the order over, the other vehicle's hit expires at the
    deadline while the order itself stays archived (J58)."""
    world = telegram_world
    await notify_pending(world.sessions, world.clock, world.notifier, log=LOG)
    offer_id = (await offer_ids(world))["MOCK-0001"]
    async with world.sessions() as session, session.begin():
        taken = await session.scalar(select(Candidate).where(Candidate.offer_id == offer_id))
        assert taken is not None
        other_gap = await session.scalar(
            select(Gap).where(Gap.vehicle_id != taken.vehicle_id).order_by(Gap.id).limit(1)
        )
        assert other_gap is not None
        values = figures(taken) | {
            "id": new_id(),
            "gap_id": other_gap.id,
            "vehicle_id": other_gap.vehicle_id,
            "status": CandidateStatus.GEMELDET.value,
        }
        other = Candidate(**values)
        session.add(other)
        await session.flush()
        await change_status(
            session, world.clock, taken, CandidateStatus.UEBERNOMMEN, actor_type=ActorType.ADMIN
        )

    set_clock(world.clock, END_OF_0812)
    report = await run(world)
    assert report is not None
    async with world.sessions() as session:
        offer = await session.get(Offer, offer_id)
        assert offer is not None
        assert offer.deleted_at is None
        assert offer.public_id == "MOCK-0001"
        statuses = {
            candidate.vehicle_id: candidate.status
            for candidate in (
                await session.scalars(select(Candidate).where(Candidate.offer_id == offer_id))
            ).all()
        }
        assert statuses == {
            taken.vehicle_id: CandidateStatus.UEBERNOMMEN.value,
            other.vehicle_id: CandidateStatus.ABGELAUFEN.value,
        }
        assert not [
            e for e in await events(session, AuditEventType.OFFER_DELETED) if e.offer_id == offer_id
        ]


async def test_the_job_runs_daily_at_the_end_of_the_berlin_day(
    telegram_world: TelegramWorld,
) -> None:
    world = telegram_world
    report = await run(world)  # the first pass creates the job, due at once: nothing expired yet
    assert report == DeletionReport(offers_deleted=0, raw_payloads_deleted=0, candidates_expired=0)
    job = await the_job(world)
    assert job.due_at == END_OF_0712
    assert (job.status, job.attempts, job.last_error) == ("OFFEN", 0, None)

    assert await run(world) is None  # not due, nothing expired

    set_clock(world.clock, END_OF_0712)
    report = await run(world)
    assert report is not None
    assert report.offers_deleted == 1  # MOCK-0009, loading day 07.12.
    job = await the_job(world)
    assert job.due_at == END_OF_0812
    ids = await offer_ids(world)
    assert "MOCK-0009" not in ids
    assert "MOCK-0001" in ids


async def test_content_expiring_before_the_daily_run_goes_at_once(
    telegram_world: TelegramWorld,
) -> None:
    """ "Bei Ablauf": an offer whose end lies before the planned run does not wait for it."""
    world = telegram_world
    await run(world)
    assert (await the_job(world)).due_at == END_OF_0712
    offer_id = (await offer_ids(world))["MOCK-0001"]
    async with world.sessions() as session, session.begin():
        await session.execute(
            update(Offer)
            .where(Offer.id == offer_id)
            .values(retention_until=world.clock.now() - timedelta(minutes=1))
        )
    report = await run(world)
    assert report is not None
    assert report.offers_deleted == 1
    async with world.sessions() as session:
        offer = await session.get(Offer, offer_id)
        assert offer is not None
        assert offer.deleted_at == world.clock.now()
    assert (await the_job(world)).due_at == END_OF_0712


async def test_a_failed_run_is_recorded_and_retried_at_the_next_pass(
    telegram_world: TelegramWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = telegram_world
    set_clock(world.clock, END_OF_0712)

    async def broken(*args: Any, **kwargs: Any) -> DeletionReport:
        raise RuntimeError("offer MOCK-0009 could not be erased")

    monkeypatch.setattr(retention, "delete_expired", broken)
    assert await run(world) is None
    job = await the_job(world)
    assert (job.status, job.attempts, job.last_error) == ("OFFEN", 1, "RuntimeError")
    assert job.due_at <= world.clock.now()  # still due
    assert "MOCK-0009" in await offer_ids(world)

    monkeypatch.undo()
    report = await run(world)
    assert report is not None
    assert report.offers_deleted == 1
    job = await the_job(world)
    assert (job.attempts, job.last_error) == (0, None)
    assert job.due_at == END_OF_0812


async def test_two_workers_delete_each_offer_once(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    set_clock(world.clock, END_OF_0812)
    reports = await asyncio.gather(run(world), run(world))
    assert sum(report is not None for report in reports) == 1
    async with world.sessions() as session:
        deleted = await events(session, AuditEventType.OFFER_DELETED)
    offers = [event.offer_id for event in deleted]
    assert len(offers) == len(set(offers)) >= 2


async def test_a_worker_pass_runs_the_deletion_job(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    expired = (await offer_ids(world))["MOCK-0009"]
    set_clock(world.clock, END_OF_0712)
    await worker_pass(
        world.sessions,
        world.clock,
        freight_search=MockFreightSearch(
            world.clock, ROOT / "fixtures" / "exchange" / "freight-offers"
        ),
        routing=world.routing,
        max_pages=5,
        log=LOG,
        notifier=None,
    )
    async with world.sessions() as session:
        deleted = await events(session, AuditEventType.OFFER_DELETED)
    assert [event.offer_id for event in deleted] == [expired]
    assert (await the_job(world)).due_at == END_OF_0812


# --- the Berlin day boundary, also when the clocks change (rollback session) ---


async def add_offer(
    session: AsyncSession, *, retention_until: datetime, raw_retention: datetime | None = None
) -> uuid.UUID:
    """An offer with content and one raw payload, as the normaliser would store it."""
    offer_id = new_id()
    seen = retention_until - timedelta(days=1)
    session.add(
        Offer(
            id=offer_id,
            source="mock",
            public_id=f"TEST-{offer_id.hex[:8]}",
            public_id_hash=offer_id.hex,
            deep_link="https://example.test/offer",
            content_hash="c" * 64,
            pickup_location={"country": "DE", "postal_code": "50667", "city": "Köln"},
            delivery_location={"country": "DE", "postal_code": "20095", "city": "Hamburg"},
            pickup_window_start=seen,
            pickup_window_end=seen + timedelta(hours=2),
            weight_kg=800,
            required_body_types=["CURTAIN"],
            required_equipment=["TAIL_LIFT"],
            price_amount=450,
            price_currency="EUR",
            free_text="Bitte vorher anrufen",
            data_quality=["PRICE_UNCLEAR"],
            first_seen_at=seen,
            last_seen_at=seen,
            retention_until=retention_until,
            normalizer_version="test",
        )
    )
    await session.flush()
    session.add(
        OfferRawPayload(
            id=new_id(),
            offer_id=offer_id,
            fetched_at=seen,
            payload={"publicId": "TEST", "contact": "TEST-Ansprechpartner"},
            payload_hash="p" * 64,
            retention_until=raw_retention or retention_until,
        )
    )
    await session.flush()
    return offer_id


@pytest.mark.parametrize(
    ("loading_day", "deletion"),
    [
        (date(2026, 12, 7), datetime(2026, 12, 7, 23, 0, tzinfo=UTC)),  # winter
        (date(2027, 3, 27), datetime(2027, 3, 27, 23, 0, tzinfo=UTC)),  # before clocks go forward
        (date(2027, 3, 28), datetime(2027, 3, 28, 22, 0, tzinfo=UTC)),  # 23-hour day
        (date(2027, 10, 30), datetime(2027, 10, 30, 22, 0, tzinfo=UTC)),  # last summer day
        (date(2027, 10, 31), datetime(2027, 10, 31, 23, 0, tzinfo=UTC)),  # 25-hour day
    ],
)
async def test_content_goes_at_the_end_of_the_berlin_loading_day(
    session: AsyncSession, loading_day: date, deletion: datetime
) -> None:
    assert end_of_local_day(loading_day) == deletion
    offer_id = await add_offer(session, retention_until=end_of_local_day(loading_day))
    clock = FixedClock(deletion - timedelta(seconds=1))

    report = await delete_expired(session, clock, log=LOG)
    assert (report.offers_deleted, report.raw_payloads_deleted) == (0, 0)
    offer = await session.get(Offer, offer_id)
    assert offer is not None
    assert offer.free_text == "Bitte vorher anrufen"

    clock.advance(seconds=1)
    report = await delete_expired(session, clock, log=LOG)
    assert (report.offers_deleted, report.raw_payloads_deleted) == (1, 1)
    await session.refresh(offer)
    erased = await session.get(Offer, offer_id)
    assert erased is not None
    assert erased.deleted_at == deletion
    assert erased.free_text is None
    assert erased.public_id is None
    assert erased.deep_link is None
    assert erased.required_body_types == []
    assert erased.data_quality == []
    assert await raw_count(session, offer_id) == 0


async def test_an_older_raw_payload_goes_at_its_own_end(session: AsyncSession) -> None:
    """An offer seen again with a later loading day keeps its row; the older raw data goes."""
    offer_id = await add_offer(session, retention_until=END_OF_0812, raw_retention=END_OF_0712)
    report = await delete_expired(session, FixedClock(END_OF_0712), log=LOG)
    assert (report.offers_deleted, report.raw_payloads_deleted) == (0, 1)
    offer = await session.get(Offer, offer_id)
    assert offer is not None
    assert offer.deleted_at is None
    assert await raw_count(session, offer_id) == 0
