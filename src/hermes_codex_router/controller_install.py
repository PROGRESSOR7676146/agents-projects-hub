"""Reserve installation commands only at the owner-authenticated Hub ingress."""

from __future__ import annotations

import os
import re
import socket
import stat
import time
from dataclasses import asdict
from typing import Any

from . import _build_info
from .attended_install import InstallOffer, endpoint, private_directory, read_packet, send_packet
from .hub_config import HubConfig, InstallRoute
from .project_resolution import ProjectResolutionError, resolve_project_context
from .telegram import TelegramError, TopicMessage

_UNAVAILABLE = "Новая установка не запущена. Проверьте номер версии и готовность плана."
_NOT_RESERVED = "Новый запуск не подтверждён. План мог быть уже использован. До новой попытки нужна проверка состояния."
_REFUSED = "Установка не запущена. Нужна отдельная команда владельца в настроенной теме Hub с точным номером версии."
_UNKNOWN = (
    "Не удалось подтвердить передачу команды установщику. Не повторяйте её до проверки состояния."
)


def _plain(update: dict[str, Any], m: TopicMessage) -> bool:
    raw = update["message"]
    # Only a genuine text update. The automatic topic anchor is not a user Reply.
    if (
        type(update) is not dict
        or set(update) != {"update_id", "message"}
        or m.update_id <= 0
        or m.message_id <= 0
        or raw["from"].get("is_bot") is not False
        or raw.get("is_topic_message") is not True
        or raw.get("message_thread_id") != m.thread_id
        or set(raw)
        - {
            "from",
            "chat",
            "date",
            "message_id",
            "message_thread_id",
            "is_topic_message",
            "text",
            "reply_to_message",
            "entities",
            "has_protected_content",
        }
        or raw.get("text") != m.text
        or type(raw.get("date")) is not int
        or not 0 <= int(time.time()) - raw["date"] <= 90
    ):
        return False
    if "reply_to_message" in raw:
        reply = raw["reply_to_message"]
        if not (
            isinstance(reply, dict)
            and reply.get("message_id") == m.thread_id
            and isinstance(reply.get("forum_topic_created"), dict)
        ):
            return False
    if "entities" in raw and raw["entities"] != []:
        return m.text.startswith("/install ") and raw["entities"] == [
            {"offset": 0, "length": 8, "type": "bot_command"}
        ]
    return True


def _matches(offer: InstallOffer, text: str, date: int) -> bool:
    if (
        not offer.valid(int(time.time()))
        or date < offer.ready_at
        or not _build_info.CLEAN_TREE
        or offer.source_sha != _build_info.GIT_SHA
    ):
        return False
    version = tuple(map(int, offer.tag[1:].split(".")))
    current = tuple(map(int, _build_info.PACKAGE_VERSION.split(".")))
    if version <= current:
        return False
    return text == f"/install {offer.tag}" or (
        version[:2] == current[:2] and text in (f"Ставь .{version[2]}", f"ставь .{version[2]}")
    )


def _receipt(service: Any, route: InstallRoute, bot: int, tag: str, message: int) -> int:
    text = (
        f"Проверяю установку Hub {tag}. Дождусь окончания работы. Это ещё не результат обновления."
    )
    result = service.telegram.call(
        "sendMessage",
        chat_id=route.telegram_chat_id,
        message_thread_id=route.telegram_thread_id,
        text=text,
    )
    if isinstance(result, dict):
        sender, chat, receipt = result.get("from"), result.get("chat"), result.get("message_id")
        if (
            type(receipt) is int
            and message < receipt < 2**63
            and result.get("text") == text
            and isinstance(sender, dict)
            and sender.get("is_bot") is True
            and type(sender.get("id")) is int
            and sender.get("id") == bot
            and isinstance(chat, dict)
            and chat.get("type") == "supergroup"
            and type(chat.get("id")) is int
            and chat.get("id") == route.telegram_chat_id
            and type(result.get("message_thread_id")) is int
            and result.get("message_thread_id") == route.telegram_thread_id
        ):
            return receipt
    raise ValueError("unconfirmed acknowledgement")


def _submit(service: Any, m: TopicMessage, route: InstallRoute, bot: int, date: int) -> str | None:
    path = endpoint(service.config.state_path)
    transferred = False
    requested = False
    reserved = False
    try:
        private_directory(path.parent)
        info = path.lstat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
            return _UNAVAILABLE
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as conn:
            conn.settimeout(2)
            conn.connect(str(path))
            hello = read_packet(conn)
            nonce = hello.get("nonce")
            if (
                set(hello) != {"nonce", "route", "bot", "offer"}
                or hello["route"] != asdict(route)
                or hello["bot"] != bot
                or not isinstance(nonce, str)
                or not re.fullmatch("[0-9a-f]{32}", nonce)
            ):
                return _UNAVAILABLE
            offer = InstallOffer(**hello["offer"])
            if not _matches(offer, m.text, date):
                return _UNAVAILABLE
            requested = True
            send_packet(conn, nonce=nonce, update=m.update_id, message=m.message_id, date=date)
            if read_packet(conn) != {"reserved": nonce}:
                return _NOT_RESERVED
            reserved = True
            receipt = _receipt(service, route, bot, offer.tag, m.message_id)
            transferred = True
            send_packet(conn, nonce=nonce, receipt=receipt)
            if read_packet(conn) != {"accepted": nonce}:
                return _UNKNOWN
    except (ValueError, TypeError, OSError, RecursionError, OverflowError, TelegramError):
        if transferred:
            return _UNKNOWN
        if reserved:
            return "Установка не запущена: Telegram не подтвердил сообщение в нужной теме. План повторно не используется."
        return _NOT_RESERVED if requested else _UNAVAILABLE
    return None


def try_install(service: Any, message: TopicMessage, update: dict[str, Any]) -> bool | None:
    text = message.text.strip()
    config: HubConfig = service.config
    route = getattr(config, "attended_install", None)
    if message.is_forwarded or not (
        re.match(r"/install(?:\W|$)", text, re.ASCII)
        or (route and re.fullmatch(r"[Сс]тавь\s+\.[0-9]+", text))
    ):
        return None
    if getattr(service, "ingress_identity", None) != "hub" or getattr(
        service, "direct_messages_only", False
    ):
        return None
    if not service.state.claim_message(
        message.chat_id, message.message_id, observer_agent_id="hub"
    ):
        return False
    bot = config.hub_bot.telegram_user_id if config.hub_bot else None
    reason: str | None = _REFUSED if route else "Установка по команде выключена в настройках Hub."
    if (
        route
        and type(bot) is int
        and bot > 0
        and message.sender_id in config.owner_user_ids
        and (message.sender_id, message.chat_id, message.thread_id)
        == (route.owner_user_id, route.telegram_chat_id, route.telegram_thread_id)
        and config.dispatch_mode == "queue"
        and config.queue_runtime == "external"
        and config.outbox_runtime == "external"
        and _plain(update, message)
        and re.fullmatch(r"(?:/install v[0-9]+\.[0-9]+\.[0-9]+|[Сс]тавь \.[0-9]+)", message.text)
    ):
        try:
            resolve_project_context(
                config, service.state, chat_id=message.chat_id, expected_project_id=route.project_id
            )
            reason = _submit(service, message, route, bot, update["message"]["date"])
        except ProjectResolutionError:
            pass
    if reason:
        service._send_text(message, reason)
    return True
