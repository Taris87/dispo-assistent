"""python-telegram-bot adapter: the transport on a real `telegram.Bot` and the translation of
incoming updates into the use-case inputs (ARCHITECTURE 11, WP 1.7).

Messages go out in HTML mode without link previews. PTB errors become the typed adapter errors
of ARCHITECTURE 16. An edit that changes nothing ("message is not modified") is not an error.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from telegram import (
    Bot,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
    ReplyParameters,
    Update,
)
from telegram.constants import ParseMode
from telegram.error import BadRequest, NetworkError, RetryAfter, TelegramError, TimedOut

from dispo_assistent.core.errors import (
    InvalidResponse,
    ProviderUnavailable,
    RateLimited,
    ResultUnknown,
)
from dispo_assistent.telegram.format import OutgoingMessage
from dispo_assistent.telegram.interaction import CallbackInput, CommandInput

_NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


def keyboard(message: OutgoingMessage) -> InlineKeyboardMarkup | None:
    if not message.buttons:
        return None
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(button.text, url=button.url)
                if button.url
                else InlineKeyboardButton(button.text, callback_data=button.callback_data)
                for button in row
            ]
            for row in message.buttons
        ]
    )


async def _call[T](call: Callable[[], Awaitable[T]]) -> T:
    try:
        return await call()
    except RetryAfter as error:
        raise RateLimited("telegram asks to wait (flood control)") from error
    except TimedOut as error:  # the request may have been carried out
        raise ResultUnknown("telegram did not answer in time") from error
    except NetworkError as error:  # includes TimedOut; BadRequest is handled below
        if isinstance(error, BadRequest):
            raise InvalidResponse(f"telegram rejected the request: {error.message}") from error
        raise ProviderUnavailable(f"telegram unreachable: {type(error).__name__}") from error
    except TelegramError as error:
        raise InvalidResponse(f"telegram error: {type(error).__name__}") from error


class PtbTransport:
    def __init__(self, bot: Bot) -> None:
        self._bot = bot

    async def create_topic(self, chat_id: int, name: str) -> int:
        topic = await _call(lambda: self._bot.create_forum_topic(chat_id=chat_id, name=name))
        return int(topic.message_thread_id)

    async def send(
        self,
        chat_id: int,
        message: OutgoingMessage,
        *,
        topic_id: int | None,
        reply_to: int | None,
    ) -> int:
        sent = await _call(
            lambda: self._bot.send_message(
                chat_id=chat_id,
                text=message.text,
                parse_mode=ParseMode.HTML,
                message_thread_id=topic_id,
                reply_parameters=ReplyParameters(message_id=reply_to) if reply_to else None,
                reply_markup=keyboard(message),
                link_preview_options=_NO_PREVIEW,
            )
        )
        return int(sent.message_id)

    async def edit(self, chat_id: int, message_id: int, message: OutgoingMessage) -> None:
        try:
            await _call(
                lambda: self._bot.edit_message_text(
                    text=message.text,
                    chat_id=chat_id,
                    message_id=message_id,
                    parse_mode=ParseMode.HTML,
                    reply_markup=keyboard(message),
                    link_preview_options=_NO_PREVIEW,
                )
            )
        except InvalidResponse as error:
            if "not modified" in str(error).lower():
                return  # the message already shows this content
            raise

    async def answer_callback(self, callback_id: str, text: str) -> None:
        await _call(
            lambda: self._bot.answer_callback_query(callback_query_id=callback_id, text=text)
        )


# --- incoming updates ---


def callback_input(update: Update) -> CallbackInput | None:
    """The button press of an update; None if it is not one we can attribute to a chat."""
    query = update.callback_query
    if query is None:
        return None
    message = query.message
    chat_id = message.chat.id if message is not None else None
    if chat_id is None:  # inline-mode callbacks have no chat: never ours
        return None
    return CallbackInput(
        callback_id=query.id,
        chat_id=chat_id,
        message_id=message.message_id if isinstance(message, Message) else None,
        telegram_user_id=query.from_user.id,
        data=query.data,
    )


def command_input(update: Update) -> CommandInput | None:
    """A command message: chat, topic (None in the general topic), sender."""
    message = update.effective_message
    user = update.effective_user
    if message is None or user is None:
        return None
    return CommandInput(
        chat_id=message.chat.id,
        topic_id=message.message_thread_id if message.is_topic_message else None,
        message_id=message.message_id,
        telegram_user_id=user.id,
    )
