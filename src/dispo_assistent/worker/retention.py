"""Deletion job on the loading day (DATA_MODEL 6, ARCHITECTURE 10, WP 1.8).

One row in `jobs` (type LOESCHUNG, fixed id) runs at the end of every Berlin day and at once
whenever content has passed its `retention_until` earlier ("täglich und bei Ablauf"). A run:

- erases the content of every expired offer; the row keeps only bookkeeping (I63), so audit
  references still resolve; its raw payloads are deleted;
- moves the open candidates of expired offers to ABGELAUFEN through the candidate service, with
  their audit events; all candidate figures stay;
- archives orders instead of deleting them (J58): an offer with a candidate in UEBERNOMMEN or
  IN_TOUR keeps content and raw data for accounting;
- writes OFFER_DELETED per erased offer, without any offer content;
- removes the exclusions that no live offer carries any more (DATA_MODEL 6: "entfällt mit dem
  Angebot", I100): an exclusion lives as long as an offer with its hash has content and is
  within its deadline, also when the offer was seen again with a later loading day.

Everything runs in one transaction while the job row is locked (FOR UPDATE SKIP LOCKED), so a
second worker skips it and a crash leaves the job due. A failed run counts `attempts`, keeps the
error class in `last_error` and stays due for the next worker pass (I62).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import structlog
from sqlalchemy import and_, delete, exists, not_, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.elements import ColumnElement

from dispo_assistent.audit import service as audit
from dispo_assistent.audit.schemas import ActorType, AuditEventType
from dispo_assistent.core.clock import Clock
from dispo_assistent.core.localtime import end_of_local_day, local_date
from dispo_assistent.matching.models import Candidate, Exclusion
from dispo_assistent.matching.schemas import CandidateStatus
from dispo_assistent.offers.models import Offer, OfferRawPayload
from dispo_assistent.tours.models import Gap
from dispo_assistent.worker.candidates import change_status
from dispo_assistent.worker.models import Job
from dispo_assistent.worker.schemas import JobStatus, JobType

# The one deletion job; a fixed id lets every worker create it idempotently.
DELETION_JOB_ID = uuid.UUID("6c6f6573-6368-4a6f-8200-000000000001")

# J58: from "Übernehme ich" on, the offer is an order and is archived, not deleted.
ARCHIVED_STATUSES = frozenset({CandidateStatus.UEBERNOMMEN, CandidateStatus.IN_TOUR})
# DATA_MODEL 5.2: what the deletion deadline moves to ABGELAUFEN.
OPEN_STATUSES = frozenset(
    {CandidateStatus.BEREIT, CandidateStatus.GEMELDET, CandidateStatus.ZURUECKGESTELLT}
)

# DATA_MODEL 3.6: id, source, public_id_hash and deleted_at stay; the other kept columns are our
# own bookkeeping without offer content (I63).
KEPT_OFFER_COLUMNS = frozenset(
    {
        "id",
        "source",
        "public_id_hash",
        "deleted_at",
        "content_hash",
        "first_seen_at",
        "last_seen_at",
        "retention_until",
        "normalizer_version",
    }
)
# Everything else is offer content. A test checks that every column of `offers` is listed in
# exactly one of the two, so a new column cannot slip through.
ERASED_OFFER_CONTENT: dict[str, Any] = {
    "public_id": None,
    "deep_link": None,
    "pickup_location": None,
    "delivery_location": None,
    "pickup_point": None,
    "delivery_point": None,
    "pickup_window_start": None,
    "pickup_window_end": None,
    "delivery_window_start": None,
    "delivery_window_end": None,
    "weight_kg": None,
    "loading_meters": None,
    "length_cm": None,
    "width_cm": None,
    "height_cm": None,
    "pallets": None,
    "pieces": None,
    "required_body_types": [],
    "required_equipment": [],
    "dangerous_goods": None,
    "price_amount": None,
    "price_currency": None,
    "provider_company_ref": None,
    "free_text": None,
    "data_quality": [],
}


@dataclass(frozen=True)
class DeletionReport:
    offers_deleted: int
    raw_payloads_deleted: int
    candidates_expired: int
    exclusions_deleted: int = 0


def next_daily_run(now: datetime) -> datetime:
    """The end of the current Berlin day: 23 or 25 hours away on the days the clocks change."""
    return end_of_local_day(local_date(now))


def _statuses(statuses: frozenset[CandidateStatus]) -> list[str]:
    return sorted(status.value for status in statuses)


def _archived(offer_id: Any) -> ColumnElement[bool]:
    return exists().where(
        Candidate.offer_id == offer_id, Candidate.status.in_(_statuses(ARCHIVED_STATUSES))
    )


def _has_open(offer_id: Any) -> ColumnElement[bool]:
    return exists().where(
        Candidate.offer_id == offer_id, Candidate.status.in_(_statuses(OPEN_STATUSES))
    )


def _expired_offers(now: datetime) -> ColumnElement[bool]:
    """Offers past their deadline with something left to do: content to erase or, for an
    archived order, other candidates still open."""
    return and_(
        Offer.deleted_at.is_(None),
        Offer.retention_until <= now,
        or_(not_(_archived(Offer.id)), _has_open(Offer.id)),
    )


def _expired_raw_payloads(now: datetime) -> ColumnElement[bool]:
    return and_(OfferRawPayload.retention_until <= now, not_(_archived(OfferRawPayload.offer_id)))


async def _anything_expired(session: AsyncSession, now: datetime) -> bool:
    found = await session.scalar(
        select(
            or_(
                exists().where(_expired_offers(now)),
                exists().where(_expired_raw_payloads(now)),
            )
        )
    )
    return bool(found)


async def delete_expired(
    session: AsyncSession, clock: Clock, *, log: structlog.stdlib.BoundLogger
) -> DeletionReport:
    """Erase what has passed its deadline, inside the caller's transaction."""
    now = clock.now()
    offers = (
        await session.scalars(
            select(Offer)
            .where(_expired_offers(now))
            .order_by(Offer.retention_until, Offer.id)
            .with_for_update(of=Offer)
        )
    ).all()
    deleted = expired = raw_deleted = 0
    for offer in offers:
        rows = (
            await session.execute(
                select(Candidate, Gap.tour_id)
                .join(Gap, Gap.id == Candidate.gap_id)
                .where(Candidate.offer_id == offer.id)
                .order_by(Candidate.id)
                .with_for_update(of=Candidate)
            )
        ).all()
        is_order = any(CandidateStatus(c.status) in ARCHIVED_STATUSES for c, _ in rows)
        offer_expired = 0
        for candidate, tour_id in rows:
            if CandidateStatus(candidate.status) in OPEN_STATUSES:
                await change_status(
                    session,
                    clock,
                    candidate,
                    CandidateStatus.ABGELAUFEN,
                    actor_type=ActorType.SYSTEM,
                    tour_id=tour_id,
                    details={"reason": "retention_until"},
                )
                offer_expired += 1
        expired += offer_expired
        if is_order:  # J58: archived for accounting, content and raw data stay
            continue
        for key, value in ERASED_OFFER_CONTENT.items():
            setattr(offer, key, value)
        offer.deleted_at = now
        removed = await session.execute(
            delete(OfferRawPayload)
            .where(OfferRawPayload.offer_id == offer.id)
            .returning(OfferRawPayload.id)
        )
        offer_raw = len(removed.all())
        raw_deleted += offer_raw
        await session.flush()
        await audit.record(
            session,
            clock,
            event_type=AuditEventType.OFFER_DELETED,
            actor_type=ActorType.SYSTEM,
            offer_id=offer.id,
            details={
                "retention_until": offer.retention_until.isoformat(),
                "raw_payloads_deleted": offer_raw,
                "candidates_expired": offer_expired,
            },
        )
        deleted += 1
    # Raw data of offers still alive (seen again with a later loading day) goes at its own end.
    swept = await session.execute(
        delete(OfferRawPayload).where(_expired_raw_payloads(now)).returning(OfferRawPayload.id)
    )
    raw_deleted += len(swept.all())
    alive = exists().where(
        Offer.public_id_hash == Exclusion.offer_public_id_hash,
        Offer.deleted_at.is_(None),
        Offer.retention_until > now,
    )
    gone = await session.execute(delete(Exclusion).where(not_(alive)).returning(Exclusion.id))
    exclusions = len(gone.all())
    report = DeletionReport(
        offers_deleted=deleted,
        raw_payloads_deleted=raw_deleted,
        candidates_expired=expired,
        exclusions_deleted=exclusions,
    )
    if deleted or raw_deleted or expired or exclusions:
        log.info(
            "offer content deleted",
            offers_deleted=deleted,
            raw_payloads_deleted=raw_deleted,
            candidates_expired=expired,
            exclusions_deleted=exclusions,
        )
    return report


async def ensure_deletion_job(session: AsyncSession, clock: Clock) -> None:
    """Create the deletion job if it is missing, due at once (catches up after a long stop)."""
    await session.execute(
        insert(Job)
        .values(
            id=DELETION_JOB_ID,
            job_type=JobType.LOESCHUNG.value,
            due_at=clock.now(),
            payload={},
            status=JobStatus.OFFEN.value,
            attempts=0,
        )
        .on_conflict_do_nothing(index_elements=[Job.id])
    )


async def run_deletion_job(
    sessions: async_sessionmaker[AsyncSession],
    clock: Clock,
    *,
    log: structlog.stdlib.BoundLogger,
) -> DeletionReport | None:
    """Run the deletion job if it is due or content has expired; None when nothing ran.

    Errors reaching the database at all propagate (the worker pass fails and retries); an error
    inside the run is recorded on the job, which stays due for the next pass.
    """
    async with sessions() as session, session.begin():
        await ensure_deletion_job(session, clock)
    try:
        async with sessions() as session, session.begin():
            job = await session.scalar(
                select(Job)
                .where(Job.id == DELETION_JOB_ID, Job.status == JobStatus.OFFEN.value)
                .with_for_update(skip_locked=True)
            )
            now = clock.now()
            if job is None or (job.due_at > now and not await _anything_expired(session, now)):
                return None
            report = await delete_expired(session, clock, log=log)
            if job.due_at <= now:
                job.due_at = next_daily_run(now)
            job.attempts = 0
            job.last_error = None
    except Exception as error:
        log.exception("deletion job failed, stays due")
        async with sessions() as session, session.begin():
            await session.execute(
                update(Job)
                .where(Job.id == DELETION_JOB_ID)
                .values(attempts=Job.attempts + 1, last_error=type(error).__name__)
            )
        return None
    return report
