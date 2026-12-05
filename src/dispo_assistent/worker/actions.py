"""Use cases behind the Telegram buttons and commands (ARCHITECTURE 11.3, WP 1.7, J45).

Order of checks for every button press:

1. Foreign chat: ignored; logged and audited once per chat and process (SECURITY T2).
2. Payload not exactly "<code>:<uuid>": rejected (T5).
3. `callback_id` already handled: duplicate, nothing changes (T4).
4. Permission from the table, server side (T3): "Nicht berechtigt", audited.
5. The target must exist and belong to the pressed message (T5); its state is checked under a
   row lock (T4): a second click on the same decision is "nicht mehr möglich".
6. Status change, `admin_actions` row and audit in one transaction (RULES.md rule 8); only
   then the message is edited.

"Übernehme ich" and "Ablehnen" run through the use case the web app uses as well
(`worker.decisions`, WP 2.4), stopping and resuming the search of a gap through the tour control
(`worker.tour_control`, WP 2.7); this module adds the check of the pressed message and the edit.
"""

from __future__ import annotations

import uuid
from typing import Any

import structlog
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dispo_assistent.audit import service as audit
from dispo_assistent.audit.schemas import ActorType, AuditEventType
from dispo_assistent.core.clock import Clock
from dispo_assistent.matching.models import Candidate
from dispo_assistent.matching.schemas import CandidateStatus
from dispo_assistent.persons.models import Person
from dispo_assistent.persons.permissions import check_permission
from dispo_assistent.persons.schemas import AdminAction
from dispo_assistent.routing.profiles import profile_for
from dispo_assistent.routing.protocols import RoutingProvider
from dispo_assistent.settings.service import SettingsService
from dispo_assistent.telegram.format import (
    OutgoingMessage,
    TourReport,
    VehicleOverview,
    render_decided,
    render_overview,
    render_tour_header,
    render_vehicle_status,
)
from dispo_assistent.telegram.interaction import CallbackInput, CommandInput, Reply
from dispo_assistent.telegram.models import Notification
from dispo_assistent.telegram.payloads import CallbackAction, decode_callback
from dispo_assistent.telegram.schemas import (
    ActionResult,
    ActionSource,
    NotificationStatus,
    TelegramField,
)
from dispo_assistent.tours.control import TourControl
from dispo_assistent.tours.models import Gap, Tour
from dispo_assistent.tours.schemas import GapStatus
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.vehicles.repository import load_vehicle_profile
from dispo_assistent.worker import decisions, repository, tour_control
from dispo_assistent.worker.decisions import Decision, Origin
from dispo_assistent.worker.tours import cached_routing
from dispo_assistent.worker.views import candidate_counts, candidate_view, taken_over, tour_view

NOT_ALLOWED = "Nicht berechtigt."
INVALID = "Ungültige Aktion."
DUPLICATE = "Bereits erledigt."
_DONE = {
    CallbackAction.UEBERNEHMEN: "Übernommen.",
    CallbackAction.ABLEHNEN: "Abgelehnt.",
    CallbackAction.SUCHE_ABBRECHEN: "Suche für diesen Abschnitt beendet.",
    CallbackAction.SUCHE_FORTSETZEN: "Suche läuft wieder.",
}
GAP_TAKEN = "Nicht mehr möglich: Auf dieser Strecke ist schon ein Auftrag übernommen."
_STATUS_DE = {
    CandidateStatus.UEBERNOMMEN: "übernommen",
    CandidateStatus.ABGELEHNT: "abgelehnt",
    CandidateStatus.ABGELAUFEN: "abgelaufen",
    CandidateStatus.VERGEBEN: "vergeben",
    CandidateStatus.IN_TOUR: "in der Tour",
}


class Actions:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        clock: Clock,
        *,
        chat_id: int,
        log: structlog.stdlib.BoundLogger,
        routing: RoutingProvider | None = None,
    ) -> None:
        self._sessions = sessions
        self._clock = clock
        self._chat_id = chat_id
        self._log = log
        self._routing = routing  # /status: chained approach between taken-over orders (J47)
        self._ignored_chats: set[int] = set()

    # --- common -------------------------------------------------------------------------------

    async def ignore_foreign(self, chat_id: int) -> None:
        """Ignore the update; log and audit the chat once per process (SECURITY T2)."""
        if chat_id in self._ignored_chats:
            return
        self._ignored_chats.add(chat_id)
        self._log.warning("update from a foreign chat ignored", chat_id=chat_id)
        async with self._sessions() as session, session.begin():
            await audit.record(
                session,
                self._clock,
                event_type=AuditEventType.FOREIGN_CHAT_IGNORED,
                actor_type=ActorType.SYSTEM,
                details={"chat_id": chat_id},
            )

    async def _record(
        self,
        session: AsyncSession,
        *,
        callback_id: str | None,
        telegram_user_id: int,
        action: AdminAction,
        result: ActionResult,
        user: Person | None,
        candidate_id: uuid.UUID | None = None,
        tour_id: uuid.UUID | None = None,
        vehicle_id: uuid.UUID | None = None,
        gap_id: uuid.UUID | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        origin = Origin.of(ActionSource.TELEGRAM, callback_id, user, telegram_user_id)
        await decisions.record(
            session,
            self._clock,
            origin,
            action,
            result,
            candidate_id=candidate_id,
            tour_id=tour_id,
            vehicle_id=vehicle_id,
            gap_id=gap_id,
            payload=payload,
        )

    # --- buttons -------------------------------------------------------------------------------

    async def callback(self, press: CallbackInput) -> Reply | None:
        """Handle a button press; None means the update is ignored (foreign chat)."""
        if press.chat_id != self._chat_id:
            await self.ignore_foreign(press.chat_id)
            return None
        try:
            async with self._sessions() as session, session.begin():
                return await self._callback(session, press)
        except IntegrityError:  # the same callback_id arrived twice at the same time
            decoded = decode_callback(press.data)
            if decoded is not None:
                async with self._sessions() as session, session.begin():
                    origin = Origin(ActionSource.TELEGRAM, press.callback_id, None)
                    await decisions.record_duplicate(
                        session, self._clock, origin, decoded[0].admin_action
                    )
            return Reply(answer=DUPLICATE)

    async def _callback(self, session: AsyncSession, press: CallbackInput) -> Reply:
        decoded = decode_callback(press.data)
        if decoded is None:
            await audit.record(
                session,
                self._clock,
                event_type=AuditEventType.ACTION_DENIED,
                actor_type=ActorType.MITGLIED,
                details={"reason": "INVALID_PAYLOAD", "telegram_user_id": press.telegram_user_id},
            )
            return Reply(answer=INVALID)
        action, target = decoded
        if action in (CallbackAction.UEBERNEHMEN, CallbackAction.ABLEHNEN):
            return await self._decide(session, press, action, target)
        return await self._toggle(session, press, action, target)

    async def _decide(
        self,
        session: AsyncSession,
        press: CallbackInput,
        action: CallbackAction,
        candidate_id: uuid.UUID,
    ) -> Reply:
        """Through the use case shared with the web app (`worker.decisions`); the pressed message
        must be the one that reported the candidate (T5)."""
        decision = Decision(action.admin_action.value)
        check = await check_permission(session, press.telegram_user_id, decision.action)
        origin = Origin.of(
            ActionSource.TELEGRAM, press.callback_id, check.person, press.telegram_user_id
        )
        pressed: list[Notification] = []

        async def is_pressed_message(candidate: Candidate) -> bool:
            notification = await session.scalar(
                select(Notification).where(
                    Notification.candidate_id == candidate.id,
                    Notification.chat_id == press.chat_id,
                    Notification.message_id == press.message_id,
                    Notification.status.in_(
                        [NotificationStatus.SENT.value, NotificationStatus.EDITED.value]
                    ),
                )
            )
            if notification is None or press.message_id is None:
                return False
            pressed.append(notification)
            return True

        result = await decisions.decide(
            session, self._clock, origin, decision, candidate_id, check, target=is_pressed_message
        )
        if result.result is ActionResult.DUPLICATE:
            return Reply(answer=DUPLICATE)
        if result.result is ActionResult.DENIED:
            return Reply(answer=INVALID if result.reason == decisions.TARGET else NOT_ALLOWED)
        if result.result is ActionResult.INVALID_STATE:
            if result.gap_replaced:
                return Reply(answer="Nicht mehr möglich: Die Tour wurde geändert.")
            if result.gap_taken:  # J44: the first order taken plans this stretch
                return Reply(answer=GAP_TAKEN)
            status = result.status
            assert status is not None  # noqa: S101 - set for every invalid state
            return Reply(answer=f"Nicht mehr möglich: {_STATUS_DE.get(status, status.value)}.")
        candidate, (notification,) = result.candidate, pressed
        message_id = press.message_id
        assert candidate is not None and check.person is not None  # noqa: S101 - applied
        assert message_id is not None  # noqa: S101 - checked with the pressed message
        notification.status = NotificationStatus.EDITED.value
        view = await candidate_view(session, candidate)
        if view is None:  # pragma: no cover - offer content deleted on the loading day
            return Reply(answer=_DONE[action])
        fields = [TelegramField(value) for value in notification.fields_sent]
        taken_over = decision is Decision.UEBERNEHMEN
        edited = render_decided(view, fields, taken_over=taken_over, by=check.person.display_name)
        return Reply(answer=_DONE[action], edit=(message_id, edited))

    async def _toggle(
        self,
        session: AsyncSession,
        press: CallbackInput,
        action: CallbackAction,
        gap_id: uuid.UUID,
    ) -> Reply:
        """Stop or resume the search of a gap through the tour control shared with the web app
        (`worker.tour_control`); the pressed message must be the tour's head message (T5)."""
        check = await check_permission(session, press.telegram_user_id, action.admin_action)
        origin = Origin.of(
            ActionSource.TELEGRAM, press.callback_id, check.person, press.telegram_user_id
        )

        async def is_head_message(tour: Tour, _gap: Gap | None) -> bool:
            return press.message_id is not None and tour.telegram_message_id == press.message_id

        result = await tour_control.control(
            session,
            self._clock,
            origin,
            TourControl(action.admin_action.value),
            gap_id,
            check,
            target=is_head_message,
        )
        if result.result is ActionResult.DUPLICATE:
            return Reply(answer=DUPLICATE)
        if result.result is ActionResult.DENIED:
            return Reply(answer=INVALID if result.reason == decisions.TARGET else NOT_ALLOWED)
        if result.result is ActionResult.INVALID_STATE:
            return Reply(answer="Nicht mehr möglich.")
        tour = await session.get(Tour, result.tour_id)
        assert tour is not None and press.message_id is not None  # noqa: S101 - checked above
        plate = await session.scalar(select(Vehicle.plate).where(Vehicle.id == tour.vehicle_id))
        header = render_tour_header(await tour_view(session, tour, plate or ""))
        return Reply(answer=_DONE[action], edit=(press.message_id, header))

    # --- /status ---------------------------------------------------------------------------------

    async def status(self, command: CommandInput) -> Reply | None:
        """/status: the plate topic's vehicle, elsewhere an overview of all vehicles (J45)."""
        if command.chat_id != self._chat_id:
            await self.ignore_foreign(command.chat_id)
            return None
        async with self._sessions() as session, session.begin():
            check = await check_permission(
                session, command.telegram_user_id, AdminAction.STATUS_ABRUFEN
            )
            common: dict[str, Any] = {
                "callback_id": None,
                "telegram_user_id": command.telegram_user_id,
                "action": AdminAction.STATUS_ABRUFEN,
                "user": check.person,
            }
            reply: dict[str, Any] = {"topic_id": command.topic_id, "reply_to": command.message_id}
            if not check.allowed:
                await self._record(
                    session,
                    result=ActionResult.DENIED,
                    payload={"reason": check.reason.value if check.reason else None},
                    **common,
                )
                return Reply(send=OutgoingMessage(NOT_ALLOWED), **reply)
            vehicle = None
            if command.topic_id is not None:
                vehicle = await session.scalar(
                    select(Vehicle).where(Vehicle.telegram_topic_id == command.topic_id)
                )
            if vehicle is not None:
                tours = await repository.planned_tours_of(session, vehicle.id)
                routing = (
                    await cached_routing(session, self._clock, self._routing, vehicle_id=vehicle.id)
                    if self._routing is not None
                    else None
                )
                profile = profile_for(await load_vehicle_profile(session, vehicle.id))
                fields = (
                    await SettingsService(session, self._clock).require(
                        "telegram.fields", vehicle_id=vehicle.id
                    )
                ).value
                rows = [
                    TourReport(
                        tour=await tour_view(session, tour, vehicle.plate),
                        counts=await candidate_counts(session, tour.id),
                        taken=await taken_over(session, tour.id, routing=routing, profile=profile),
                    )
                    for tour in tours
                ]
                message = render_vehicle_status(
                    vehicle.plate, rows, [TelegramField(value) for value in fields]
                )
            else:
                message = render_overview(await self._overview(session))
            await self._record(
                session,
                result=ActionResult.APPLIED,
                vehicle_id=vehicle.id if vehicle is not None else None,
                **common,
            )
            return Reply(send=message, **reply)

    async def _overview(self, session: AsyncSession) -> list[VehicleOverview]:
        vehicles = (
            await session.scalars(
                select(Vehicle).where(Vehicle.is_active.is_(True)).order_by(Vehicle.plate)
            )
        ).all()
        overview = []
        for vehicle in vehicles:
            tours = await repository.planned_tours_of(session, vehicle.id)
            stopped = await session.scalar(
                select(func.count())
                .select_from(Gap)
                .where(
                    Gap.tour_id.in_([tour.id for tour in tours]),
                    Gap.status == GapStatus.OFFEN.value,
                    Gap.search_stopped_at.is_not(None),
                )
            )
            due = [tour.next_search_at for tour in tours if tour.next_search_at is not None]
            overview.append(
                VehicleOverview(
                    plate=vehicle.plate,
                    tours=len(tours),
                    stopped_gaps=int(stopped or 0),
                    next_search_at=min(due) if due else None,
                )
            )
        return overview
