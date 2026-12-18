"""One live offer and its exact Hub-bot publication. No persisted authority."""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import asdict, dataclass, replace
from typing import Any

from .hub_config import HubConfig, InstallRoute


@dataclass(frozen=True)
class InstallOffer:
    tag: str
    source_sha: str
    target_sha: str
    plan_sha256: str
    ready_at: int
    expires_at: int

    def valid(self, now: int) -> bool:
        return bool(
            re.fullmatch(r"v(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}", self.tag)
            and re.fullmatch("[0-9a-f]{40}", self.source_sha)
            and re.fullmatch("[0-9a-f]{40}", self.target_sha)
            and self.source_sha != self.target_sha
            and re.fullmatch("[0-9a-f]{64}", self.plan_sha256)
            and type(self.ready_at) is int
            and type(self.expires_at) is int
            and self.ready_at <= now < self.expires_at <= self.ready_at + 86400
        )


@dataclass(frozen=True)
class InstallCard:
    request_id: int
    message_id: int
    issued_at: int
    salt: str


def resolve_route(config: HubConfig, thread: int | None) -> InstallRoute | None:
    route = config.attended_install
    if (
        route
        and type(thread) is int
        and thread > 0
        and route.telegram_thread_id in (None, thread)
        and route.owner_user_id in config.owner_user_ids
        and config.dispatch_mode == "queue"
        and config.queue_runtime == "external"
        and config.outbox_runtime == "external"
    ):
        return replace(route, telegram_thread_id=thread)
    return None


@dataclass(frozen=True)
class LiveCard:
    route: InstallRoute
    offer: InstallOffer
    bot: int
    card: InstallCard
    deadline: float

    @property
    def token(self) -> str:
        evidence = [
            asdict(self.route),
            asdict(self.offer),
            self.bot,
            self.card.request_id,
            self.card.issued_at,
            self.card.salt,
        ]
        data = json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode("ascii")
        return "hi:" + hashlib.sha256(data).hexdigest()[:40]

    @property
    def text(self) -> str:
        return f"Установить Hub {self.offer.tag}? Кнопка действует до 90 секунд."

    @property
    def markup(self) -> dict[str, Any]:
        return {
            "inline_keyboard": [
                [{"text": f"Установить {self.offer.tag}", "callback_data": self.token}]
            ]
        }

    def current(self) -> bool:
        now = int(time.time())
        card = self.card
        return (
            type(card.issued_at) is int
            and self.offer.valid(now)
            and self.offer.ready_at <= card.issued_at <= now < card.issued_at + 90
            and time.monotonic() < self.deadline
            and type(card.request_id) is int
            and type(card.message_id) is int
            and 0 < card.request_id < card.message_id < 2**63
            and bool(re.fullmatch("[0-9a-f]{32}", card.salt))
        )


def destination(route: InstallRoute) -> dict[str, int]:
    result = {"chat_id": route.telegram_chat_id}
    if route.telegram_thread_id is not None and route.telegram_thread_id != 1:
        result["message_thread_id"] = route.telegram_thread_id
    return result


def in_topic(msg: dict[str, Any], route: InstallRoute) -> bool:
    chat = msg.get("chat")
    if (
        not isinstance(chat, dict)
        or chat.get("type") != "supergroup"
        or type(chat.get("id")) is not int
        or chat["id"] != route.telegram_chat_id
    ):
        return False
    if route.telegram_thread_id == 1:
        return (
            chat.get("is_forum") is True
            and "message_thread_id" not in msg
            and not msg.get("is_topic_message")
        )
    return (
        type(msg.get("message_thread_id")) is int
        and msg["message_thread_id"] == route.telegram_thread_id
        and msg.get("is_topic_message") is True
    )


def original(msg: Any, route: InstallRoute, sender_id: int, *, bot: bool) -> bool:
    if not isinstance(msg, dict) or not in_topic(msg, route):
        return False
    sender = msg.get("from")
    return bool(
        isinstance(sender, dict)
        and sender.get("is_bot") is bot
        and type(sender.get("id")) is int
        and sender["id"] == sender_id
        and type(msg.get("message_id")) is int
        and 0 < msg["message_id"] < 2**63
        and not (
            {
                "sender_chat",
                "via_bot",
                "edit_date",
                "is_automatic_forward",
                "business_connection_id",
            }
            & msg.keys()
        )
        and not any(k.startswith("forward_") for k in msg)
    )
