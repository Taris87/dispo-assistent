"""python-telegram-bot adapter and bot handlers without network: transport calls and error
mapping, translation of real update JSON, the foreign-chat guard, applying replies."""

import asyncio
import io
import uuid
import warnings
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, cast

import pytest
from pydantic import SecretStr
from telegram import Bot, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TimedOut
from telegram.ext import ApplicationHandlerStop
from telegram.warnings import PTBDeprecationWarning

from dispo_assistent.core.errors import (
    InvalidResponse,
    ProviderUnavailable,
    RateLimited,
    ResultUnknown,
)
from dispo_assistent.core.logging import configure_logging, get_logger
from dispo_assistent.telegram.fake import FakeTelegram
from dispo_assistent.telegram.format import Button, OutgoingMessage
from dispo_assistent.telegram.handlers.bot import (
    BotHandlers,
    TelegramParts,
    apply_reply,
    ptb_parts,
    run_bot,
)
from dispo_assistent.telegram.interaction import CallbackInput, CommandInput, Reply
from dispo_assistent.telegram.ptb import PtbTransport, callback_input, command_input

CHAT = -1001234567890
LOG = get_logger("dispo_assistent.telegram")
MESSAGE = OutgoingMessage(
    "<b>Treffer</b>",
    buttons=((Button("Übernehme ich", callback_data="u:x"), Button("Link", url="https://x.test")),),
)


class StubBot:
    """Records the calls of the transport; `error` makes the next call raise it."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.error: Exception | None = None

    async def _record(self, name: str, kwargs: dict[str, Any]) -> Any:
        self.calls.append((name, kwargs))
        if self.error is not None:
            error, self.error = self.error, None
            raise error
        return SimpleNamespace(message_id=55, message_thread_id=77)

    async def create_forum_topic(self, **kwargs: Any) -> Any:
        return await self._record("create_forum_topic", kwargs)

    async def send_message(self, **kwargs: Any) -> Any:
        return await self._record("send_message", kwargs)

    async def edit_message_text(self, **kwargs: Any) -> Any:
        return await self._record("edit_message_text", kwargs)

    async def answer_callback_query(self, **kwargs: Any) -> Any:
        return await self._record("answer_callback_query", kwargs)


def transport() -> tuple[PtbTransport, StubBot]:
    stub = StubBot()
    return PtbTransport(cast(Bot, stub)), stub


# --- transport ---


async def test_send_uses_html_topic_reply_buttons_and_no_preview() -> None:
    ptb, stub = transport()
    assert await ptb.send(CHAT, MESSAGE, topic_id=7, reply_to=9) == 55
    ((name, kwargs),) = stub.calls
    assert name == "send_message"
    assert kwargs["chat_id"] == CHAT
    assert kwargs["parse_mode"] is ParseMode.HTML
    assert kwargs["message_thread_id"] == 7
    assert kwargs["reply_parameters"].message_id == 9
    assert kwargs["link_preview_options"].is_disabled is True
    markup: InlineKeyboardMarkup = kwargs["reply_markup"]
    (row,) = markup.inline_keyboard
    assert [(b.text, b.callback_data, b.url) for b in row] == [
        ("Übernehme ich", "u:x", None),
        ("Link", None, "https://x.test"),
    ]


async def test_send_without_buttons_or_reply() -> None:
    ptb, stub = transport()
    await ptb.send(CHAT, OutgoingMessage("x"), topic_id=None, reply_to=None)
    kwargs = stub.calls[0][1]
    assert (kwargs["reply_markup"], kwargs["reply_parameters"], kwargs["message_thread_id"]) == (
        None,
        None,
        None,
    )


async def test_topics_edits_and_answers() -> None:
    ptb, stub = transport()
    assert await ptb.create_topic(CHAT, "XX-TS 001") == 77
    await ptb.edit(CHAT, 5, OutgoingMessage("neu"))
    await ptb.answer_callback("cb-1", "Übernommen.")
    assert [name for name, _ in stub.calls] == [
        "create_forum_topic",
        "edit_message_text",
        "answer_callback_query",
    ]
    assert stub.calls[0][1] == {"chat_id": CHAT, "name": "XX-TS 001"}
    assert stub.calls[1][1]["message_id"] == 5
    assert stub.calls[1][1]["reply_markup"] is None  # removes the buttons
    assert stub.calls[2][1] == {"callback_query_id": "cb-1", "text": "Übernommen."}


def _retry_after() -> Exception:
    """PTB warns about a future type of `retry_after` when the error is built; not our concern."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", PTBDeprecationWarning)
        return RetryAfter(30)


@pytest.mark.parametrize(
    ("make", "expected"),
    [
        (_retry_after, RateLimited),
        (TimedOut, ResultUnknown),  # Telegram may have delivered it: never resend blindly
        (lambda: NetworkError("down"), ProviderUnavailable),
        (lambda: BadRequest("Chat not found"), InvalidResponse),
        (lambda: Forbidden("bot was kicked"), InvalidResponse),
    ],
)
async def test_telegram_errors_become_adapter_errors(
    make: Callable[[], Exception], expected: type[Exception]
) -> None:
    ptb, stub = transport()
    stub.error = make()
    with pytest.raises(expected):
        await ptb.send(CHAT, MESSAGE, topic_id=None, reply_to=None)


async def test_an_edit_that_changes_nothing_is_fine_other_bad_requests_are_not() -> None:
    ptb, stub = transport()
    stub.error = BadRequest("Message is not modified: specified new message content ...")
    await ptb.edit(CHAT, 5, MESSAGE)
    stub.error = BadRequest("Message to edit not found")
    with pytest.raises(InvalidResponse):
        await ptb.edit(CHAT, 5, MESSAGE)


# --- incoming updates ---

USER = {"id": 42, "is_bot": False, "first_name": "TEST"}
GROUP = {"id": CHAT, "type": "supergroup", "title": "TEST", "is_forum": True}


def update(data: dict[str, Any]) -> Update:
    parsed = Update.de_json({"update_id": 1, **data}, None)
    assert parsed is not None
    return parsed


def test_a_button_press_becomes_a_callback_input() -> None:
    target = uuid.uuid4()
    press = callback_input(
        update(
            {
                "callback_query": {
                    "id": "cb-9",
                    "from": USER,
                    "chat_instance": "1",
                    "data": f"u:{target}",
                    "message": {"message_id": 10, "date": 0, "chat": GROUP},
                }
            }
        )
    )
    assert press == CallbackInput(
        callback_id="cb-9", chat_id=CHAT, message_id=10, telegram_user_id=42, data=f"u:{target}"
    )


def test_inline_mode_callbacks_and_other_updates_are_not_presses() -> None:
    inline = {"callback_query": {"id": "cb", "from": USER, "chat_instance": "1", "data": "x"}}
    assert callback_input(update(inline)) is None
    assert callback_input(update({"message": {"message_id": 1, "date": 0, "chat": GROUP}})) is None


@pytest.mark.parametrize(
    ("topic", "expected"),
    [({"message_thread_id": 7, "is_topic_message": True}, 7), ({}, None)],
)
def test_status_commands_know_their_topic(topic: dict[str, Any], expected: int | None) -> None:
    message = {"message_id": 5, "date": 0, "chat": GROUP, "from": USER, "text": "/status", **topic}
    assert command_input(update({"message": message})) == CommandInput(
        chat_id=CHAT, topic_id=expected, message_id=5, telegram_user_id=42
    )


def test_an_update_without_message_or_sender_is_no_command() -> None:
    assert command_input(update({})) is None
    channel_post = {"message_id": 5, "date": 0, "chat": GROUP, "text": "/status"}
    assert command_input(update({"channel_post": channel_post})) is None


# --- handlers ---


class StubActions:
    def __init__(self, reply: Reply | None) -> None:
        self.reply = reply
        self.ignored: list[int] = []
        self.inputs: list[object] = []

    async def ignore_foreign(self, chat_id: int) -> None:
        self.ignored.append(chat_id)

    async def callback(self, press: CallbackInput) -> Reply | None:
        self.inputs.append(press)
        return self.reply

    async def status(self, command: CommandInput) -> Reply | None:
        self.inputs.append(command)
        return self.reply


def handlers(reply: Reply | None) -> tuple[BotHandlers, StubActions, FakeTelegram]:
    actions = StubActions(reply)
    telegram = FakeTelegram()
    return BotHandlers(actions, telegram, chat_id=CHAT, log=LOG), actions, telegram  # type: ignore[arg-type]


async def test_the_guard_passes_the_group_and_stops_everything_else() -> None:
    bot, actions, _ = handlers(None)
    group_message = {"message": {"message_id": 1, "date": 0, "chat": GROUP}}
    await bot.guard(update(group_message), None)
    foreign = {"message": {"message_id": 1, "date": 0, "chat": {"id": 99, "type": "private"}}}
    with pytest.raises(ApplicationHandlerStop):
        await bot.guard(update(foreign), None)
    with pytest.raises(ApplicationHandlerStop):
        await bot.guard(update({}), None)
    assert actions.ignored == [99]


async def test_a_press_is_handed_over_and_its_reply_applied() -> None:
    bot, actions, telegram = handlers(None)
    message_id = await telegram.send(CHAT, MESSAGE, topic_id=7, reply_to=None)
    bot._actions.reply = Reply(answer="Übernommen.", edit=(message_id, OutgoingMessage("neu")))  # type: ignore[attr-defined]
    press = {
        "callback_query": {
            "id": "cb-1",
            "from": USER,
            "chat_instance": "1",
            "data": "u:x",
            "message": {"message_id": message_id, "date": 0, "chat": GROUP},
        }
    }
    await bot.on_callback(update(press), None)
    assert telegram.messages[message_id].current.text == "neu"
    assert telegram.answers == [("cb-1", "Übernommen.")]
    assert len(actions.inputs) == 1


async def test_nothing_happens_without_a_press_or_a_reply() -> None:
    bot, actions, telegram = handlers(None)
    await bot.on_callback(update({}), None)
    assert actions.inputs == []
    press = {
        "callback_query": {
            "id": "cb",
            "from": USER,
            "chat_instance": "1",
            "data": "x",
            "message": {"message_id": 1, "date": 0, "chat": GROUP},
        }
    }
    await bot.on_callback(update(press), None)
    await bot.on_status(update({}), None)
    status = {"message": {"message_id": 5, "date": 0, "chat": GROUP, "from": USER, "text": "/s"}}
    await bot.on_status(update(status), None)
    assert telegram.messages == {} and telegram.answers == []


async def test_status_replies_in_the_topic() -> None:
    bot, _, telegram = handlers(
        Reply(send=OutgoingMessage("<b>Status</b>"), topic_id=7, reply_to=5)
    )
    message = {"message_id": 5, "date": 0, "chat": GROUP, "from": USER, "text": "/status",
               "message_thread_id": 7, "is_topic_message": True}  # fmt: skip
    await bot.on_status(update({"message": message}), None)
    (sent,) = telegram.messages.values()
    assert (sent.topic_id, sent.reply_to, sent.message.text) == (7, 5, "<b>Status</b>")


async def test_a_failed_reply_is_logged_not_raised() -> None:
    buffer = io.StringIO()
    configure_logging("INFO", stream=buffer)
    telegram = FakeTelegram()
    telegram.fail_next = ProviderUnavailable("down")
    await apply_reply(telegram, CHAT, Reply(answer="x"), callback_id="cb", log=LOG)
    assert "telegram reply failed" in buffer.getvalue()
    bot, _, _ = handlers(None)
    await bot.on_error(None, SimpleNamespace(error=ValueError("boom")))
    assert "telegram handler failed" in buffer.getvalue()
    assert "boom" not in buffer.getvalue()  # the error text may contain update content


# --- runtime ---


def test_the_default_parts_build_without_network() -> None:
    parts = ptb_parts(SecretStr("123456:TEST-token-for-the-builder-only"))
    assert isinstance(parts.transport, PtbTransport)


async def test_run_bot_polls_until_stopped() -> None:
    buffer = io.StringIO()
    configure_logging("INFO", stream=buffer)
    stop = asyncio.Event()

    async def noop() -> None:
        return None

    async def poll(event: asyncio.Event, _handlers: BotHandlers) -> None:
        await event.wait()

    parts = TelegramParts(transport=FakeTelegram(), start=noop, poll=poll, shutdown=noop)
    bot, _, _ = handlers(None)
    task = asyncio.create_task(run_bot(stop, parts=parts, handlers=bot, log=LOG))
    await asyncio.sleep(0.01)
    assert not task.done()
    stop.set()
    await asyncio.wait_for(task, timeout=1)
    assert '"bot started: long polling"' in buffer.getvalue()
    assert '"bot stopped"' in buffer.getvalue()
