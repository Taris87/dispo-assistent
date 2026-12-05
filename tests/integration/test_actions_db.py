"""Buttons and /status against PostgreSQL with a fake Telegram (WP 1.7 "Fertig wenn", T2 to T5):
foreign chat ignored, non-admin denied with audit, a double click acts once, manipulated payloads
rejected; takeover and rejection edit the message; the search of a gap stops and resumes."""

import uuid
from collections.abc import Sequence
from itertools import count

import pytest
from sqlalchemy import func, select

from dispo_assistent.audit.models import AuditEvent
from dispo_assistent.core.logging import get_logger
from dispo_assistent.matching.models import Candidate
from dispo_assistent.offers.models import Offer
from dispo_assistent.telegram.format import Button
from dispo_assistent.telegram.interaction import CallbackInput, CommandInput, Reply
from dispo_assistent.telegram.models import AdminActionRecord, Notification
from dispo_assistent.tours.models import Gap, Tour
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.worker.actions import GAP_TAKEN, Actions
from dispo_assistent.worker.notify import notify_pending

from .conftest import (
    ADMIN_TELEGRAM_ID,
    MEMBER_TELEGRAM_ID,
    TELEGRAM_CHAT_ID,
    TelegramWorld,
)

pytestmark = pytest.mark.integration
LOG = get_logger("dispo_assistent.telegram")
_ids = count(1)


class Bot:
    """The reported world plus the use cases, with helpers to press buttons."""

    def __init__(self, world: TelegramWorld) -> None:
        self.world = world
        self.actions = Actions(
            world.sessions, world.clock, chat_id=TELEGRAM_CHAT_ID, log=LOG, routing=world.routing
        )

    async def press(
        self,
        data: str | None,
        *,
        message_id: int | None,
        user: int = ADMIN_TELEGRAM_ID,
        chat: int = TELEGRAM_CHAT_ID,
        callback_id: str | None = None,
    ) -> Reply | None:
        return await self.actions.callback(
            CallbackInput(
                callback_id=callback_id or f"cb-{next(_ids)}",
                chat_id=chat,
                message_id=message_id,
                telegram_user_id=user,
                data=data,
            )
        )

    async def candidate(self, public_id: str) -> Candidate:
        async with self.world.sessions() as session:
            candidate = await session.scalar(
                select(Candidate)
                .join(Offer, Offer.id == Candidate.offer_id)
                .where(Offer.public_id == public_id)
            )
            assert candidate is not None
            return candidate

    async def message_of(self, public_id: str) -> int:
        candidate = await self.candidate(public_id)
        async with self.world.sessions() as session:
            message_id = await session.scalar(
                select(Notification.message_id).where(Notification.candidate_id == candidate.id)
            )
        assert message_id is not None
        return message_id

    async def tour(self, label: str) -> Tour:
        async with self.world.sessions() as session:
            tour = await session.scalar(select(Tour).where(Tour.source_ref == f"SEED:{label}"))
            assert tour is not None
            return tour

    async def events(self, event_type: str) -> Sequence[AuditEvent]:
        async with self.world.sessions() as session:
            return (
                await session.scalars(select(AuditEvent).where(AuditEvent.event_type == event_type))
            ).all()

    async def actions_recorded(self) -> Sequence[AdminActionRecord]:
        async with self.world.sessions() as session:
            return (await session.scalars(select(AdminActionRecord))).all()


@pytest.fixture
async def bot(telegram_world: TelegramWorld) -> Bot:
    await notify_pending(
        telegram_world.sessions, telegram_world.clock, telegram_world.notifier, log=LOG
    )
    return Bot(telegram_world)


# --- takeover and rejection ---


async def test_takeover_changes_the_status_and_edits_the_message(bot: Bot) -> None:
    hit = await bot.candidate("MOCK-0001")
    message_id = await bot.message_of("MOCK-0001")
    reply = await bot.press(f"u:{hit.id}", message_id=message_id)
    assert reply is not None and reply.answer == "Übernommen."
    assert reply.edit is not None
    edited_id, edited = reply.edit
    assert edited_id == message_id
    assert edited.text.endswith("<b>Übernommen von Admin (Seed)</b>")
    assert edited.buttons == (
        (
            Button(
                "Angebot in der Frachtbörse öffnen",
                url="https://mock.exchange.test/freight/MOCK-0001",
            ),
        ),
    )
    assert (await bot.candidate("MOCK-0001")).status == "UEBERNOMMEN"
    (change,) = [e for e in await bot.events("CANDIDATE_STATUS_CHANGED") if e.actor_type == "ADMIN"]
    assert (change.status_before, change.status_after) == ("GEMELDET", "UEBERNOMMEN")
    (applied,) = await bot.events("ACTION_APPLIED")
    assert applied.candidate_id == hit.id
    (record,) = await bot.actions_recorded()
    assert (record.action, record.result, record.telegram_user_id) == (
        "UEBERNEHMEN",
        "APPLIED",
        ADMIN_TELEGRAM_ID,
    )
    async with bot.world.sessions() as session:
        status = await session.scalar(
            select(Notification.status).where(Notification.candidate_id == hit.id)
        )
    assert status == "EDITED"


async def test_rejection_changes_the_status_and_edits_the_message(bot: Bot) -> None:
    review = await bot.candidate("MOCK-0003")
    reply = await bot.press(f"a:{review.id}", message_id=await bot.message_of("MOCK-0003"))
    assert reply is not None and reply.answer == "Abgelehnt."
    assert reply.edit is not None and reply.edit[1].text.endswith(
        "<b>Abgelehnt von Admin (Seed)</b>"
    )
    assert reply.edit[1].buttons == ()
    assert (await bot.candidate("MOCK-0003")).status == "ABGELEHNT"


# --- T2: foreign chat ---


async def test_a_foreign_chat_is_ignored_and_audited_once(bot: Bot) -> None:
    hit = await bot.candidate("MOCK-0001")
    message_id = await bot.message_of("MOCK-0001")
    for _ in range(2):
        assert await bot.press(f"u:{hit.id}", message_id=message_id, chat=-100999) is None
    status = await bot.actions.status(
        CommandInput(
            chat_id=-100999, topic_id=None, message_id=1, telegram_user_id=ADMIN_TELEGRAM_ID
        )
    )
    assert status is None
    assert (await bot.candidate("MOCK-0001")).status == "GEMELDET"
    assert await bot.actions_recorded() == []
    (ignored,) = await bot.events("FOREIGN_CHAT_IGNORED")
    assert ignored.details == {"chat_id": -100999}


# --- T3: permissions ---


@pytest.mark.parametrize(
    ("user", "reason"), [(MEMBER_TELEGRAM_ID, "NOT_ALLOWED"), (424242, "UNKNOWN_USER")]
)
async def test_a_non_admin_is_denied_with_audit(bot: Bot, user: int, reason: str) -> None:
    hit = await bot.candidate("MOCK-0001")
    reply = await bot.press(f"u:{hit.id}", message_id=await bot.message_of("MOCK-0001"), user=user)
    assert reply == Reply(answer="Nicht berechtigt.")
    assert (await bot.candidate("MOCK-0001")).status == "GEMELDET"
    (record,) = await bot.actions_recorded()
    assert (record.result, record.payload) == ("DENIED", {"reason": reason})
    (denied,) = await bot.events("ACTION_DENIED")
    assert denied.actor_type == "MITGLIED"
    assert denied.details["telegram_user_id"] == user


# --- T4: double click ---


async def test_the_same_callback_twice_acts_once(bot: Bot) -> None:
    hit = await bot.candidate("MOCK-0001")
    message_id = await bot.message_of("MOCK-0001")
    first = await bot.press(f"u:{hit.id}", message_id=message_id, callback_id="cb-same")
    second = await bot.press(f"u:{hit.id}", message_id=message_id, callback_id="cb-same")
    assert first is not None and first.answer == "Übernommen."
    assert second == Reply(answer="Bereits erledigt.")
    assert len(await bot.actions_recorded()) == 1
    assert len(await bot.events("ACTION_DUPLICATE")) == 1


async def test_a_second_click_on_a_decided_candidate_changes_nothing(bot: Bot) -> None:
    hit = await bot.candidate("MOCK-0001")
    message_id = await bot.message_of("MOCK-0001")
    await bot.press(f"u:{hit.id}", message_id=message_id)
    again = await bot.press(f"a:{hit.id}", message_id=message_id)
    assert again == Reply(answer="Nicht mehr möglich: übernommen.")
    assert (await bot.candidate("MOCK-0001")).status == "UEBERNOMMEN"
    results = sorted(record.result for record in await bot.actions_recorded())
    assert results == ["APPLIED", "INVALID_STATE"]
    assert len(await bot.events("ACTION_INVALID_STATE")) == 1


# --- T5: manipulated payloads ---


@pytest.mark.parametrize("data", [None, "", "u:not-a-uuid", "x:" + str(uuid.uuid4()), "drop table"])
async def test_a_malformed_payload_is_rejected(bot: Bot, data: str | None) -> None:
    reply = await bot.press(data, message_id=await bot.message_of("MOCK-0001"))
    assert reply == Reply(answer="Ungültige Aktion.")
    assert await bot.actions_recorded() == []
    (denied,) = await bot.events("ACTION_DENIED")
    assert denied.details["reason"] == "INVALID_PAYLOAD"


async def test_a_well_formed_payload_must_match_the_pressed_message(bot: Bot) -> None:
    hit = await bot.candidate("MOCK-0001")
    discarded = await bot.candidate("MOCK-0011")  # never reported
    other_message = await bot.message_of("MOCK-0003")
    cases = [
        (f"u:{uuid.uuid4()}", other_message),  # unknown candidate
        (f"u:{hit.id}", other_message),  # button copied onto another message
        (f"u:{discarded.id}", other_message),  # candidate without a message
        (f"u:{hit.id}", None),  # no message at all
        (f"s:{uuid.uuid4()}", other_message),  # unknown gap
    ]
    for data, message_id in cases:
        assert await bot.press(data, message_id=message_id) == Reply(answer="Ungültige Aktion.")
    assert (await bot.candidate("MOCK-0001")).status == "GEMELDET"
    records = await bot.actions_recorded()
    assert [(r.result, r.payload) for r in records] == [("DENIED", {"reason": "TARGET"})] * 5


# --- J43/J45: stop and resume the search of a gap ---


async def test_the_search_of_a_gap_stops_and_resumes_from_the_head_message(bot: Bot) -> None:
    tour = await bot.tour("T-01")
    assert tour.telegram_message_id is not None
    async with bot.world.sessions() as session:
        gap = await session.scalar(select(Gap).where(Gap.tour_id == tour.id))
    assert gap is not None
    stop = await bot.press(f"s:{gap.id}", message_id=tour.telegram_message_id)
    assert stop is not None and stop.answer == "Suche für diesen Abschnitt beendet."
    assert stop.edit is not None
    assert stop.edit[1].text.endswith("Suche beendet bis zum Endpunkt")
    assert stop.edit[1].buttons[0][0].callback_data == f"r:{gap.id}"
    async with bot.world.sessions() as session:
        stopped = await session.get(Gap, gap.id)
        assert stopped is not None and stopped.search_stopped_at == bot.world.clock.now()
        assert stopped.search_stopped_by is not None

    twice = await bot.press(f"s:{gap.id}", message_id=tour.telegram_message_id)
    assert twice == Reply(answer="Nicht mehr möglich.")

    resume = await bot.press(f"r:{gap.id}", message_id=tour.telegram_message_id)
    assert resume is not None and resume.answer == "Suche läuft wieder."
    assert resume.edit is not None and resume.edit[1].text.endswith("Suche läuft")
    async with bot.world.sessions() as session:
        resumed = await session.get(Gap, gap.id)
        assert resumed is not None and resumed.search_stopped_at is None

    wrong = await bot.press(f"s:{gap.id}", message_id=await bot.message_of("MOCK-0001"))
    assert wrong == Reply(answer="Ungültige Aktion.")
    member = await bot.press(
        f"s:{gap.id}", message_id=tour.telegram_message_id, user=MEMBER_TELEGRAM_ID
    )
    assert member == Reply(answer="Nicht berechtigt.")


# --- /status ---


async def test_status_in_the_plate_topic_and_overview_elsewhere(bot: Bot) -> None:
    async with bot.world.sessions() as session:
        topic = await session.scalar(
            select(Vehicle.telegram_topic_id).where(Vehicle.plate == "XX-TS 001")
        )
    in_topic = await bot.actions.status(
        CommandInput(
            chat_id=TELEGRAM_CHAT_ID,
            topic_id=topic,
            message_id=77,
            telegram_user_id=ADMIN_TELEGRAM_ID,
        )
    )
    assert in_topic is not None and in_topic.send is not None
    assert (in_topic.topic_id, in_topic.reply_to) == (topic, 77)
    assert in_topic.send.text.startswith("<b>Status XX-TS 001</b>\n\nHaupttour · aktiv")
    assert "Gemeldet: 5 · wartend: 0 · übernommen: 0 · abgelehnt: 0" in in_topic.send.text
    assert "Übernommen:" not in in_topic.send.text

    first = await bot.candidate("MOCK-0001")
    await bot.press(f"u:{first.id}", message_id=await bot.message_of("MOCK-0001"))
    # J44: the order plans the stretch; a second offer of the same gap is no longer possible.
    second = await bot.candidate("MOCK-0003")
    refused = await bot.press(f"u:{second.id}", message_id=await bot.message_of("MOCK-0003"))
    assert refused == Reply(answer=GAP_TAKEN)
    after = await bot.actions.status(
        CommandInput(
            chat_id=TELEGRAM_CHAT_ID,
            topic_id=topic,
            message_id=80,
            telegram_user_id=ADMIN_TELEGRAM_ID,
        )
    )
    assert after is not None and after.send is not None
    taken = [line for line in after.send.text.splitlines() if line.startswith("Übernommen:")]
    # J47: mock routing 100 km per leg: the order from the main tour's unloading place (Köln).
    assert len(taken) == 1
    assert " · Anfahrt ab Köln 100 km · " in taken[0]
    assert "Gemeldet: 4 · wartend: 0 · übernommen: 1 · abgelehnt: 0" in after.send.text

    general = await bot.actions.status(
        CommandInput(
            chat_id=TELEGRAM_CHAT_ID,
            topic_id=None,
            message_id=78,
            telegram_user_id=ADMIN_TELEGRAM_ID,
        )
    )
    assert general is not None and general.send is not None
    assert general.send.text.splitlines()[:3] == [
        "<b>Status aller Fahrzeuge</b>",
        # J44: the order's new gap is searched right away, not only at the next Takt.
        "XX-TS 001: 1 Tour · nächste Suche Mo 07.12. 10:00",
        "XX-TS 002: 1 Tour · nächste Suche Mo 07.12. 10:00",
    ]
    denied = await bot.actions.status(
        CommandInput(
            chat_id=TELEGRAM_CHAT_ID,
            topic_id=topic,
            message_id=79,
            telegram_user_id=MEMBER_TELEGRAM_ID,
        )
    )
    assert (
        denied is not None and denied.send is not None and denied.send.text == "Nicht berechtigt."
    )
    async with bot.world.sessions() as session:
        results = (
            await session.execute(
                select(AdminActionRecord.result, func.count())
                .where(AdminActionRecord.action == "STATUS_ABRUFEN")
                .group_by(AdminActionRecord.result)
            )
        ).all()
    assert dict(results) == {"APPLIED": 3, "DENIED": 1}
