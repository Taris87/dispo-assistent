"""The bot role (ARCHITECTURE 3.1, 11): long polling with python-telegram-bot.

A guard runs before every other handler: an update from any chat other than TELEGRAM_CHAT_ID
stops there (logged and audited once per chat, SECURITY T2). Button presses and /status go to
the worker use cases; their `Reply` is applied after the transaction has committed. Only
`message` and `callback_query` updates are requested.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import structlog
from pydantic import SecretStr
from telegram import Update
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    TypeHandler,
)

from dispo_assistent.core.errors import AdapterError
from dispo_assistent.telegram.interaction import Reply
from dispo_assistent.telegram.ptb import PtbTransport, callback_input, command_input
from dispo_assistent.telegram.transport import TelegramTransport
from dispo_assistent.worker.actions import Actions


async def apply_reply(
    transport: TelegramTransport,
    chat_id: int,
    reply: Reply,
    *,
    callback_id: str | None,
    log: structlog.stdlib.BoundLogger,
) -> None:
    """Edit, send and answer as the use case decided; a Telegram failure is only logged."""
    try:
        if reply.edit is not None:
            await transport.edit(chat_id, *reply.edit)
        if reply.send is not None:
            await transport.send(
                chat_id, reply.send, topic_id=reply.topic_id, reply_to=reply.reply_to
            )
        if callback_id is not None and reply.answer is not None:
            await transport.answer_callback(callback_id, reply.answer)
    except AdapterError as error:
        log.warning("telegram reply failed", error=type(error).__name__)


class BotHandlers:
    def __init__(
        self,
        actions: Actions,
        transport: TelegramTransport,
        *,
        chat_id: int,
        log: structlog.stdlib.BoundLogger,
    ) -> None:
        self._actions = actions
        self._transport = transport
        self._chat_id = chat_id
        self._log = log

    async def guard(self, update: Update, _context: Any) -> None:
        """Stop every update that does not come from the one group."""
        chat = update.effective_chat
        if chat is not None and chat.id == self._chat_id:
            return
        if chat is not None:
            await self._actions.ignore_foreign(chat.id)
        raise ApplicationHandlerStop

    async def on_callback(self, update: Update, _context: Any) -> None:
        press = callback_input(update)
        if press is None:
            return
        reply = await self._actions.callback(press)
        if reply is not None:
            await apply_reply(
                self._transport, press.chat_id, reply, callback_id=press.callback_id, log=self._log
            )

    async def on_status(self, update: Update, _context: Any) -> None:
        command = command_input(update)
        if command is None:
            return
        reply = await self._actions.status(command)
        if reply is not None:
            await apply_reply(
                self._transport, command.chat_id, reply, callback_id=None, log=self._log
            )

    async def on_error(self, _update: object, context: Any) -> None:
        error = getattr(context, "error", None)
        self._log.error("telegram handler failed", error=type(error).__name__)


# PTB waits 5 s by default; a send whose answer arrives later is "unclear" and never resent (I61),
# so give Telegram more time before giving up.
CONNECT_TIMEOUT_SECONDS = 10.0
READ_TIMEOUT_SECONDS = 20.0


@dataclass
class TelegramParts:
    """The Telegram side of the process; the default is python-telegram-bot, tests use fakes."""

    transport: TelegramTransport
    start: Callable[[], Awaitable[None]]
    poll: Callable[[asyncio.Event, BotHandlers], Awaitable[None]]
    shutdown: Callable[[], Awaitable[None]]


TelegramFactory = Callable[[SecretStr], TelegramParts]


def ptb_parts(token: SecretStr) -> TelegramParts:
    """Long polling over the Bot API; the token stays inside python-telegram-bot."""
    application = (
        Application.builder()
        .token(token.get_secret_value())
        .connect_timeout(CONNECT_TIMEOUT_SECONDS)
        .read_timeout(READ_TIMEOUT_SECONDS)
        .write_timeout(READ_TIMEOUT_SECONDS)
        .build()
    )

    async def poll(stop: asyncio.Event, handlers: BotHandlers) -> None:
        application.add_handler(TypeHandler(Update, handlers.guard), group=-1)
        application.add_handler(CallbackQueryHandler(handlers.on_callback))
        application.add_handler(CommandHandler("status", handlers.on_status))
        application.add_error_handler(handlers.on_error)
        updater = application.updater
        if updater is None:  # pragma: no cover - the builder always creates one
            raise RuntimeError("python-telegram-bot built no updater")
        await application.start()
        await updater.start_polling(allowed_updates=[Update.MESSAGE, Update.CALLBACK_QUERY])
        try:
            await stop.wait()
        finally:
            await updater.stop()
            await application.stop()

    return TelegramParts(
        transport=PtbTransport(application.bot),
        start=application.initialize,
        poll=poll,
        shutdown=application.shutdown,
    )


async def run_bot(
    stop: asyncio.Event,
    *,
    parts: TelegramParts,
    handlers: BotHandlers,
    log: structlog.stdlib.BoundLogger,
) -> None:
    log.info("bot started: long polling")
    await parts.poll(stop, handlers)
    log.info("bot stopped")
