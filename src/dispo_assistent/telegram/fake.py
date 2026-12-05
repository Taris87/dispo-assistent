"""In-memory Telegram for tests (WP 1.7): records topics, messages, edits and
callback answers; can be told to fail. Never used by the running application."""

from __future__ import annotations

from dataclasses import dataclass, field

from dispo_assistent.core.errors import AdapterError, ProviderUnavailable
from dispo_assistent.telegram.format import OutgoingMessage


@dataclass
class SentMessage:
    chat_id: int
    message_id: int
    topic_id: int | None
    reply_to: int | None
    message: OutgoingMessage
    edits: list[OutgoingMessage] = field(default_factory=list)

    @property
    def current(self) -> OutgoingMessage:
        return self.edits[-1] if self.edits else self.message


class FakeTelegram:
    """Topics and messages get increasing ids; `fail_next` makes the next call raise."""

    def __init__(self) -> None:
        self.topics: dict[int, tuple[int, str]] = {}  # topic id -> (chat id, name)
        self.messages: dict[int, SentMessage] = {}
        self.answers: list[tuple[str, str]] = []
        self.fail_next: AdapterError | None = None
        self._next_id = 100

    def _maybe_fail(self) -> None:
        if self.fail_next is not None:
            error, self.fail_next = self.fail_next, None
            raise error

    def _new_id(self) -> int:
        self._next_id += 1
        return self._next_id

    async def create_topic(self, chat_id: int, name: str) -> int:
        self._maybe_fail()
        topic_id = self._new_id()
        self.topics[topic_id] = (chat_id, name)
        return topic_id

    async def send(
        self,
        chat_id: int,
        message: OutgoingMessage,
        *,
        topic_id: int | None,
        reply_to: int | None,
    ) -> int:
        self._maybe_fail()
        message_id = self._new_id()
        self.messages[message_id] = SentMessage(chat_id, message_id, topic_id, reply_to, message)
        return message_id

    async def edit(self, chat_id: int, message_id: int, message: OutgoingMessage) -> None:
        self._maybe_fail()
        sent = self.messages.get(message_id)
        if sent is None or sent.chat_id != chat_id:
            raise ProviderUnavailable("message to edit not found")
        sent.edits.append(message)

    async def answer_callback(self, callback_id: str, text: str) -> None:
        self._maybe_fail()
        self.answers.append((callback_id, text))

    def in_topic(self, topic_id: int) -> list[SentMessage]:
        return [sent for sent in self.messages.values() if sent.topic_id == topic_id]
