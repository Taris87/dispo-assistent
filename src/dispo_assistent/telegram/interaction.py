"""What arrives from Telegram and what the bot does in return, free of python-telegram-bot.

The PTB adapter fills the inputs; the worker use cases return a `Reply`; the handlers apply it.
"""

from __future__ import annotations

from dataclasses import dataclass

from dispo_assistent.telegram.format import OutgoingMessage


@dataclass(frozen=True)
class CallbackInput:
    callback_id: str
    chat_id: int
    message_id: int | None
    telegram_user_id: int
    data: str | None


@dataclass(frozen=True)
class CommandInput:
    chat_id: int
    topic_id: int | None
    message_id: int
    telegram_user_id: int


@dataclass(frozen=True)
class Reply:
    """What the bot does on Telegram after the transaction has committed."""

    answer: str | None = None
    edit: tuple[int, OutgoingMessage] | None = None
    send: OutgoingMessage | None = None
    topic_id: int | None = None
    reply_to: int | None = None
