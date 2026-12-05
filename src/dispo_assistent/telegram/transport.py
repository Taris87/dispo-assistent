"""The port to the Telegram Bot API (ARCHITECTURE 1, ports and adapters).

`PtbTransport` (python-telegram-bot) talks to Telegram; `FakeTelegram` records everything for
tests. Failures are the typed adapter errors of ARCHITECTURE 16 (`ProviderUnavailable`,
`RateLimited`, `InvalidResponse`); a message that was not sent is never reported as sent.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from dispo_assistent.telegram.format import OutgoingMessage


@runtime_checkable
class TelegramTransport(Protocol):
    async def create_topic(self, chat_id: int, name: str) -> int:
        """Create a forum topic; returns its `message_thread_id`."""
        ...

    async def send(
        self,
        chat_id: int,
        message: OutgoingMessage,
        *,
        topic_id: int | None,
        reply_to: int | None,
    ) -> int:
        """Send in HTML mode without link previews; returns the message id."""
        ...

    async def edit(self, chat_id: int, message_id: int, message: OutgoingMessage) -> None:
        """Replace text and buttons of one of the bot's own messages."""
        ...

    async def answer_callback(self, callback_id: str, text: str) -> None:
        """Short notice to the user who pressed a button."""
        ...
