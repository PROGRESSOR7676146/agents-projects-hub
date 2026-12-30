"""Check Telegram's own message order before admitting an opened personal inbox."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from typing import Any

from .controller_input import stop_topic
from .personal_chats import PersonalChat
from .routing import is_emergency_stop
from .telegram import TelegramError, parse_direct_message

Row = dict[str, Any]
PAUSED = 3
_OPENING = "Проверяю приём личных сообщений. Дождитесь подтверждения открытия чата."
_WARNING = (
    "Приём задач приостановлен. Очередь заполнена. Для аварийной остановки отправьте "
    "новое сообщение /stop в нужной теме и закрепите его для обоих участников. "
    "Дождитесь подтверждения остановки."
)


def _identity(value: Any, expected: int, *, bot: bool | None = None) -> bool:
    if not isinstance(value, dict) or type(value.get("id")) is not int or value["id"] != expected:
        return False
    return value.get("type") == "private" if bot is None else value.get("is_bot") is bot


def _positive(value: Any, bits: int) -> bool:
    return type(value) is int and 0 < value < 1 << bits


@dataclass(frozen=True)
class Boundary:
    date: int
    message_id: int

    @classmethod
    def read(cls, body: Any) -> Boundary | None:
        if (
            isinstance(body, dict)
            and _positive(body.get("date"), 32)
            and _positive(body.get("message_id"), 31)
        ):
            return cls(body["date"], body["message_id"])
        return None

    def after(self, other: Boundary) -> bool:
        return self.date > other.date and self.message_id > other.message_id

    def packed(self) -> int:
        # One signed SQLite integer. Never combine halves from different openings.
        return (self.date << 31) | self.message_id

    @classmethod
    def unpack(cls, value: int | None) -> Boundary | None:
        if value is None:
            return None
        date, mid = divmod(value, 1 << 31)
        return cls.read(dict(date=date, message_id=mid))


def _mark(service: Any, text: str) -> Boundary | None:
    personal: PersonalChat = service.personal
    try:
        result = service.telegram.call(
            "sendMessage", chat_id=personal.chat_id, text=text, disable_notification=True
        )
    except TelegramError:
        return None  # Delivery unknown. Never automatically send another marker.
    if (
        not isinstance(result, dict)
        or result.get("text") != text
        or not _identity(result.get("chat"), personal.owner_user_id)
        or not _identity(result.get("from"), personal.bot_user_id, bot=True)
    ):
        return None
    return Boundary.read(result)


def _ordered(page: list[Row], offset: int | None) -> bool:
    if len(page) > 100:
        return False
    previous = (offset or 0) - 1
    for row in page:
        uid = row.get("update_id")
        if type(uid) is not int or not previous < uid < (1 << 63) - 1:
            return False
        previous = uid
    return True


def _fresh(row: Row, owner: int, opening: Boundary) -> bool:
    if set(row) == {"update_id", "message"}:
        message = row["message"]
    elif set(row) == {"update_id", "callback_query"} and isinstance(row["callback_query"], dict):
        message = row["callback_query"].get("message")
    else:
        return False
    if not isinstance(message, dict) or not isinstance(chat := message.get("chat"), dict):
        return False
    if type(chat.get("id")) is not int:
        return False
    if chat["id"] != owner:
        return True  # Not this personal destination. Normal routing still rejects it.
    mark = Boundary.read(message)
    return _identity(chat, owner) and mark is not None and mark.after(opening)


class PersonalInbox:
    """One reader. Paused is durable and never advances the Telegram cursor."""

    def __init__(self, service: Any, key: str, *, paused: bool) -> None:
        self.service = service
        self.personal: PersonalChat = service.personal
        self.key = key
        self.paused = paused
        self.marker = f"personal-marker:{self.personal.project_id}"
        self.warning = f"personal-warning:{self.personal.project_id}"
        self.opening = Boundary.unpack(service.state.runtime_counter(self.marker))
        self.failed_at: int | None = None

    def mark_opening(self) -> bool:
        mark = _mark(self.service, _OPENING)
        if not mark or (self.opening and not mark.after(self.opening)):
            return False
        state = self.service.state
        state.replace_runtime_counter(self.warning, 0)
        state.replace_runtime_counter(self.marker, mark.packed())
        self.opening = mark
        return True

    def admit(self, page: list[Row], offset: int | None) -> bool:
        if self.service._stop.is_set() and page:
            return False
        assert self.opening is not None
        ordered = _ordered(page, offset)
        if (
            not self.paused
            and ordered
            and not self._message_ids(page)[1]
            and all(_fresh(row, self.personal.owner_user_id, self.opening) for row in page)
        ):
            return True
        self.pause()
        if ordered:
            self._stops(page)
        return False

    def failed(self, page: list[Row], index: int) -> None:
        # A transient fault may retry at its unchanged cursor. An overtaking
        # stop must freeze earlier work before cancellation, even across death.
        first = page[index]["update_id"]
        if self.failed_at == first and len(page) == 100:
            self.pause()
        self.failed_at = first
        self._stops(page[index:])

    def pause(self) -> None:
        if not self.paused:
            self.service.state.replace_runtime_counter(self.key, PAUSED)
            self.paused = True
        self.service._health_last_error_code = "personal_inbox_paused"
        self.service._publish_runtime_health(force=True)

    def _message_ids(self, page: list[Row]) -> tuple[int, set[int]]:
        seen: set[int] = set()
        repeated: set[int] = set()
        for row in page:
            msg = row.get("message")
            if isinstance(msg, dict) and _identity(msg.get("chat"), self.personal.owner_user_id):
                mid = msg.get("message_id")
                if type(mid) is int:
                    if mid in seen:
                        repeated.add(mid)
                    seen.add(mid)
        return max(seen, default=0), repeated

    def _stops(self, page: list[Row]) -> None:
        assert self.opening is not None
        highest, repeated = self._message_ids(page)
        for row in page:
            if set(row) == {"update_id", "message"}:
                self._stop(row["message"], self.opening, repeated)
        if self.paused and len(page) == 100 and not self.service._stop.is_set():
            self._pinned_stop(highest)

    def _stop(self, body: Any, boundary: Boundary, excluded: set[int]) -> None:
        mark = Boundary.read(body)
        owner = self.personal.owner_user_id
        if (
            not mark
            or not mark.after(boundary)
            or mark.message_id in excluded
            or not _identity(body.get("chat"), owner)
            or not _identity(body.get("from"), owner, bot=False)
            or not _positive(body.get("message_thread_id", 1), 52)
            or set(body)
            - {
                "from",
                "chat",
                "date",
                "message_id",
                "message_thread_id",
                "is_topic_message",
                "text",
                "entities",
                "reply_to_message",
                "quote",
            }
            or not isinstance(body.get("text"), str)
            or "@" in body["text"]
            or not is_emergency_stop(body["text"])
        ):
            return
        service = self.service
        # Replies, topic anchors and selected quotes confer no authority.
        outer = {k: v for k, v in body.items() if k not in {"reply_to_message", "quote"}}
        message = parse_direct_message({"update_id": 0, "message": outer})
        if not message or not service.config.is_authorized(owner, owner, message.thread_id):
            return
        chat = self.personal.chat_id
        topic = service.state.find_topic(chat, message.thread_id)
        if (
            not topic
            or topic.project_id != self.personal.project_id
            or topic.active_agent_id != self.personal.agent_id
            or topic.execution_scope != f"root:{self.personal.root}"
            or service.state.message_already_observed(chat, mark.message_id)
        ):
            return
        self.pause()
        try:
            stop_topic(service, replace(message, chat_id=chat), topic)
        except (sqlite3.Error, TelegramError):
            # Redelivery at this cursor checks the existing stop receipt.
            service._health_last_error_code = "personal_stop_unconfirmed"
            service._publish_runtime_health(force=True)

    def _pinned_stop(self, highest: int) -> None:
        # Telegram exposes at most 100 unacknowledged events. getChat reads
        # only the current pin and cannot acknowledge any of them.
        state = self.service.state
        token = state.runtime_counter(self.warning)
        if token == 0:
            state.replace_runtime_counter(self.warning, 1)
            mark = _mark(self.service, _WARNING)
            if (
                not mark
                or not self.opening
                or not mark.after(self.opening)
                or mark.message_id <= highest
            ):
                return
            token = mark.packed()
            state.replace_runtime_counter(self.warning, token)
        warning = Boundary.unpack(token)
        if not warning or not self.opening or not warning.after(self.opening):
            return
        try:
            chat = self.service.telegram.call("getChat", chat_id=self.personal.chat_id)
        except TelegramError:
            return
        if _identity(chat, self.personal.owner_user_id):
            pin = chat.get("pinned_message")
            if isinstance(pin, dict) and pin.get("text") == "/stop":
                self._stop(pin, Boundary(warning.date, max(warning.message_id, highest)), set())
