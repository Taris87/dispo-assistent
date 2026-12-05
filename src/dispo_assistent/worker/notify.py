"""Reporting to the Telegram forum (ARCHITECTURE 9, 11; WP 1.7).

Per vehicle, under a PostgreSQL advisory lock so two workers never report the same thing:

1. the plate topic exists (created once, `vehicles.telegram_topic_id`);
2. every planned tour has its head message (`tours.telegram_message_id`) with the buttons that
   stop or resume the search of its open gaps (J43, J45);
3. the ready candidates are selected (best N hits, review cases in addition, the rest held back)
   and sent as replies to the head message.

Every message is stored as PENDING before it is sent and set to SENT afterwards, each in its own
transaction (ARCHITECTURE 16). A PENDING row found under the lock is a leftover of a crash: it is
marked FAILED with an "UNCLEAR" error and its candidate is not sent again, because it may already
be in the group (OPEN_QUESTIONS I53); the same holds for a send whose answer timed out (I61). Any
other transport error marks the row FAILED; the candidate stays ready and is tried again at the
next pass.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import structlog
from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dispo_assistent.audit import service as audit
from dispo_assistent.audit.schemas import ActorType, AuditEventType
from dispo_assistent.core.clock import Clock
from dispo_assistent.core.errors import AdapterError, ResultUnknown
from dispo_assistent.core.ids import new_id
from dispo_assistent.matching.models import Candidate
from dispo_assistent.matching.schemas import CandidateOutcome, CandidateStatus
from dispo_assistent.matching.selection import ReadyCandidate, Selection, select_for_report
from dispo_assistent.settings.service import SettingsService
from dispo_assistent.telegram.format import OutgoingMessage, render_candidate, render_tour_header
from dispo_assistent.telegram.models import Notification
from dispo_assistent.telegram.schemas import NotificationKind, NotificationStatus, TelegramField
from dispo_assistent.telegram.transport import TelegramTransport
from dispo_assistent.tours.models import Gap, Tour
from dispo_assistent.tours.schemas import GapStatus
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.worker import repository
from dispo_assistent.worker.candidates import change_status, lock_candidate
from dispo_assistent.worker.views import candidate_view, tour_view

UNCLEAR = "UNCLEAR: process ended between PENDING and the result of sending"
_KINDS = {
    CandidateOutcome.TREFFER: NotificationKind.TREFFER,
    CandidateOutcome.PRUEFFALL: NotificationKind.PRUEFFALL,
}


@dataclass(frozen=True)
class Notifier:
    """Where reports go: the transport and the one group (TELEGRAM_CHAT_ID)."""

    transport: TelegramTransport
    chat_id: int


@dataclass
class NotifyReport:
    topics_created: int = 0
    headers_sent: int = 0
    reported: int = 0
    held_back: int = 0
    failed: int = 0
    unclear: int = 0


def lock_key(vehicle_id: uuid.UUID) -> Any:
    """Advisory lock per vehicle; the dashboard choice (`worker.display`) takes the same one."""
    return func.hashtextextended(f"notify:{vehicle_id}", 0)


async def vehicles_with_planned_tours(session: AsyncSession) -> list[uuid.UUID]:
    rows = await session.scalars(
        select(Tour.vehicle_id)
        .where(Tour.status.in_(["AKTIV", "VOLL"]))
        .distinct()
        .order_by(Tour.vehicle_id)
    )
    return list(rows.all())


async def notify_pending(
    sessions: async_sessionmaker[AsyncSession],
    clock: Clock,
    notifier: Notifier,
    *,
    log: structlog.stdlib.BoundLogger,
) -> NotifyReport:
    """Report everything that is due for every vehicle that is not locked by another worker."""
    report = NotifyReport()
    async with sessions() as session:
        vehicle_ids = await vehicles_with_planned_tours(session)
    for vehicle_id in vehicle_ids:
        async with sessions() as lock_session, lock_session.begin():
            locked = await lock_session.scalar(
                select(func.pg_try_advisory_xact_lock(lock_key(vehicle_id)))
            )
            if not locked:
                continue
            await _notify_vehicle(sessions, clock, notifier, vehicle_id, report, log)
    if any(vars(report).values()):
        log.info("notifications", **vars(report))
    return report


async def _mark_unclear(session: AsyncSession, vehicle_id: uuid.UUID) -> int:
    result = await session.execute(
        update(Notification)
        .where(
            Notification.vehicle_id == vehicle_id,
            Notification.status == NotificationStatus.PENDING.value,
        )
        .values(status=NotificationStatus.FAILED.value, error=UNCLEAR)
    )
    return int(getattr(result, "rowcount", 0) or 0)


async def _ensure_topic(notifier: Notifier, vehicle: Vehicle, report: NotifyReport) -> int:
    if vehicle.telegram_topic_id is None:
        vehicle.telegram_topic_id = await notifier.transport.create_topic(
            notifier.chat_id, vehicle.plate
        )
        report.topics_created += 1
    return vehicle.telegram_topic_id


async def _pending(session: AsyncSession, **values: Any) -> uuid.UUID:
    row = Notification(
        id=new_id(),
        chat_id=values.pop("chat_id"),
        status=NotificationStatus.PENDING.value,
        **values,
    )
    session.add(row)
    await session.flush()
    return row.id


async def _send(
    sessions: async_sessionmaker[AsyncSession],
    clock: Clock,
    notifier: Notifier,
    notification_id: uuid.UUID,
    message: OutgoingMessage,
    *,
    topic_id: int,
    reply_to: int | None,
    log: structlog.stdlib.BoundLogger,
) -> int | None:
    """Send a stored PENDING notification; returns the message id or None on failure."""
    try:
        message_id = await notifier.transport.send(
            notifier.chat_id, message, topic_id=topic_id, reply_to=reply_to
        )
    except AdapterError as error:
        async with sessions() as session, session.begin():
            row = await session.get(Notification, notification_id)
            assert row is not None  # noqa: S101 - written in the previous transaction
            row.status = NotificationStatus.FAILED.value
            # A timeout may have delivered the message: mark it unclear so it is never resent.
            row.error = UNCLEAR if isinstance(error, ResultUnknown) else type(error).__name__
            await audit.record(
                session,
                clock,
                event_type=AuditEventType.NOTIFICATION_FAILED,
                actor_type=ActorType.SYSTEM,
                vehicle_id=row.vehicle_id,
                tour_id=row.tour_id,
                candidate_id=row.candidate_id,
                details={"notification_id": str(row.id), "error": row.error},
            )
        log.warning("telegram send failed", notification_id=str(notification_id))
        return None
    return message_id


async def _sent(
    session: AsyncSession,
    clock: Clock,
    notification_id: uuid.UUID,
    message_id: int,
) -> Notification:
    row = await session.get(Notification, notification_id)
    assert row is not None  # noqa: S101 - written in the previous transaction
    row.status = NotificationStatus.SENT.value
    row.message_id = message_id
    row.sent_at = clock.now()
    await audit.record(
        session,
        clock,
        event_type=AuditEventType.NOTIFICATION_SENT,
        actor_type=ActorType.SYSTEM,
        vehicle_id=row.vehicle_id,
        tour_id=row.tour_id,
        candidate_id=row.candidate_id,
        details={"notification_id": str(row.id), "kind": row.kind, "fields": row.fields_sent},
    )
    return row


async def _headers(
    sessions: async_sessionmaker[AsyncSession],
    clock: Clock,
    notifier: Notifier,
    vehicle: Vehicle,
    topic_id: int,
    report: NotifyReport,
    log: structlog.stdlib.BoundLogger,
) -> dict[uuid.UUID, int]:
    """Head message per planned tour; returns tour id -> message id for the replies."""
    heads: dict[uuid.UUID, int] = {}
    async with sessions() as session:
        tours = await repository.planned_tours_of(session, vehicle.id)
        missing = []
        for tour in tours:
            if tour.telegram_message_id is not None:
                heads[tour.id] = tour.telegram_message_id
            else:
                missing.append(
                    (tour.id, render_tour_header(await tour_view(session, tour, vehicle.plate)))
                )
    for tour_id, message in missing:
        async with sessions() as session, session.begin():
            notification_id = await _pending(
                session,
                kind=NotificationKind.TOUR_KOPF.value,
                tour_id=tour_id,
                vehicle_id=vehicle.id,
                chat_id=notifier.chat_id,
                topic_id=topic_id,
                fields_sent=[],
            )
        message_id = await _send(
            sessions, clock, notifier, notification_id, message,
            topic_id=topic_id, reply_to=None, log=log,
        )  # fmt: skip
        if message_id is None:
            report.failed += 1
            continue
        async with sessions() as session, session.begin():
            await _sent(session, clock, notification_id, message_id)
            head_tour = await session.get(Tour, tour_id)
            assert head_tour is not None  # noqa: S101 - planned tours are never deleted
            head_tour.telegram_message_id = message_id
        heads[tour_id] = message_id
        report.headers_sent += 1
    return heads


async def ready_candidates(
    session: AsyncSession, vehicle_id: uuid.UUID, tour_ids: list[uuid.UUID]
) -> list[tuple[Candidate, uuid.UUID]]:
    """Ready candidates of the tours' open gaps that have no notification in the way."""
    blocking = exists().where(
        Notification.candidate_id == Candidate.id,
        or_(
            Notification.status.in_(
                [
                    NotificationStatus.PENDING.value,
                    NotificationStatus.SENT.value,
                    NotificationStatus.EDITED.value,
                ]
            ),
            Notification.error == UNCLEAR,
        ),
    )
    rows = await session.execute(
        select(Candidate, Gap.tour_id)
        .join(Gap, Gap.id == Candidate.gap_id)
        .where(
            Candidate.vehicle_id == vehicle_id,
            Candidate.status == CandidateStatus.BEREIT.value,
            Gap.status == GapStatus.OFFEN.value,
            Gap.tour_id.in_(tour_ids),
            ~blocking,
        )
    )
    return [(candidate, tour_id) for candidate, tour_id in rows.all() if tour_id is not None]


def choose(ready: list[tuple[Candidate, uuid.UUID]], *, limit: int) -> Selection:
    """The best `limit` hits and every review case; the other hits held back (ARCHITECTURE 9)."""
    return select_for_report(
        [
            ReadyCandidate(
                candidate_id=candidate.id,
                outcome=CandidateOutcome(candidate.outcome),
                rank_score=candidate.rank_score,
                detour_m=candidate.detour_m,
            )
            for candidate, _ in ready
        ],
        limit=limit,
    )


async def _notify_vehicle(
    sessions: async_sessionmaker[AsyncSession],
    clock: Clock,
    notifier: Notifier,
    vehicle_id: uuid.UUID,
    report: NotifyReport,
    log: structlog.stdlib.BoundLogger,
) -> None:
    try:
        async with sessions() as session, session.begin():
            report.unclear += await _mark_unclear(session, vehicle_id)
            vehicle = await session.get(Vehicle, vehicle_id)
            assert vehicle is not None  # noqa: S101 - tours reference existing vehicles
            topic_id = await _ensure_topic(notifier, vehicle, report)
    except AdapterError:
        report.failed += 1
        log.warning("telegram topic not created", vehicle_id=str(vehicle_id))
        return
    heads = await _headers(sessions, clock, notifier, vehicle, topic_id, report, log)
    if not heads:
        return

    async with sessions() as session:
        settings = SettingsService(session, clock)
        limit = (await settings.require("notify.results_per_run", vehicle_id=vehicle_id)).value
        fields = tuple(
            TelegramField(value)
            for value in (await settings.require("telegram.fields", vehicle_id=vehicle_id)).value
        )
        ready = await ready_candidates(session, vehicle_id, list(heads))
    by_id = {candidate.id: (candidate, tour_id) for candidate, tour_id in ready}
    selection = choose(ready, limit=limit)
    for held in selection.hold_back:
        async with sessions() as session, session.begin():
            candidate = await lock_candidate(session, held.candidate_id)
            if candidate is not None and candidate.status == CandidateStatus.BEREIT.value:
                await change_status(
                    session,
                    clock,
                    candidate,
                    CandidateStatus.ZURUECKGESTELLT,
                    actor_type=ActorType.SYSTEM,
                    tour_id=by_id[held.candidate_id][1],
                    details={"reason": "beyond notify.results_per_run"},
                )
                report.held_back += 1
    for chosen in selection.report:
        tour_id = by_id[chosen.candidate_id][1]
        await _report_candidate(
            sessions, clock, notifier, chosen.candidate_id, tour_id,
            topic_id=topic_id, head=heads[tour_id], fields=fields, report=report, log=log,
        )  # fmt: skip


async def _report_candidate(
    sessions: async_sessionmaker[AsyncSession],
    clock: Clock,
    notifier: Notifier,
    candidate_id: uuid.UUID,
    tour_id: uuid.UUID,
    *,
    topic_id: int,
    head: int,
    fields: tuple[TelegramField, ...],
    report: NotifyReport,
    log: structlog.stdlib.BoundLogger,
) -> None:
    async with sessions() as session, session.begin():
        candidate = await lock_candidate(session, candidate_id)
        if candidate is None or candidate.status != CandidateStatus.BEREIT.value:
            return
        view = await candidate_view(session, candidate)
        if view is None:  # offer content deleted: nothing left to show
            return
        message, sent_fields = render_candidate(view, fields)
        notification_id = await _pending(
            session,
            kind=_KINDS[view.outcome].value,
            candidate_id=candidate.id,
            tour_id=tour_id,
            vehicle_id=candidate.vehicle_id,
            chat_id=notifier.chat_id,
            topic_id=topic_id,
            reply_to_message_id=head,
            offer_content_hash=candidate.offer_content_hash,
            fields_sent=[field.value for field in sent_fields],
        )
    message_id = await _send(
        sessions, clock, notifier, notification_id, message,
        topic_id=topic_id, reply_to=head, log=log,
    )  # fmt: skip
    if message_id is None:
        report.failed += 1
        return
    async with sessions() as session, session.begin():
        await _sent(session, clock, notification_id, message_id)
        candidate = await lock_candidate(session, candidate_id)
        if candidate is not None and candidate.status == CandidateStatus.BEREIT.value:
            await change_status(
                session,
                clock,
                candidate,
                CandidateStatus.GEMELDET,
                actor_type=ActorType.SYSTEM,
                tour_id=tour_id,
                details={"notification_id": str(notification_id)},
            )
        else:  # pragma: no cover - re-evaluated by a concurrent search while sending
            log.warning("candidate changed while sending", candidate_id=str(candidate_id))
    report.reported += 1
