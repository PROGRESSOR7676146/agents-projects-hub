"""Reserve installation commands only at the owner-authenticated Hub ingress."""

from __future__ import annotations

import logging
import os
import re
import socket
import stat
import time
from dataclasses import asdict
from typing import Any

from . import _build_info
from .attended_install import endpoint, private_directory, read_packet, send_packet
from .hub_config import HubConfig, InstallRoute
from .install_card import InstallCard, InstallOffer, LiveCard, destination, original, resolve_route
from .project_resolution import ProjectResolutionError, resolve_project_context
from .telegram import TelegramError, TopicCallback, TopicMessage

_UNAVAILABLE = "Кнопка недоступна или устарела. Новая установка не запущена."
_NOT_RESERVED = "Новый запуск не подтверждён. План мог быть уже использован. До новой попытки нужна проверка состояния."
_UNKNOWN = (
    "Не удалось подтвердить передачу команды установщику. Не повторяйте её до проверки состояния."
)


def _matches(live: LiveCard, callback: TopicCallback, msg: dict[str, Any]) -> bool:
    offer = live.offer
    return (
        live.current()
        and _build_info.CLEAN_TREE
        and offer.source_sha == _build_info.GIT_SHA
        and tuple(map(int, offer.tag[1:].split(".")))
        > tuple(map(int, _build_info.PACKAGE_VERSION.split(".")))
        and live.token == callback.data
        and live.card.message_id == callback.message_id
        and msg.get("text") == live.text
        and msg.get("reply_markup") == live.markup
    )


def _receipt(service: Any, route: InstallRoute, bot: int, tag: str, message: int) -> int:
    text = (
        f"Проверяю установку Hub {tag}. Дождусь окончания работы. Это ещё не результат обновления."
    )
    result = service.telegram.call("sendMessage", **destination(route), text=text)
    if (
        original(result, route, bot, bot=True)
        and result.get("text") == text
        and result["message_id"] > message
    ):
        return result["message_id"]
    raise ValueError("unconfirmed acknowledgement")


def _submit(
    service: Any,
    m: TopicCallback,
    route: InstallRoute,
    bot: int,
    update: dict[str, Any],
    observed: int,
) -> str | None:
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
                set(hello) != {"nonce", "route", "bot", "offer", "card"}
                or hello["route"] != asdict(route)
                or hello["bot"] != bot
                or not isinstance(nonce, str)
                or not re.fullmatch("[0-9a-f]{32}", nonce)
            ):
                return _UNAVAILABLE
            offer = InstallOffer(**hello["offer"])
            live = LiveCard(route, offer, bot, InstallCard(**hello["card"]))
            if not _matches(live, m, update["callback_query"]["message"]):
                return _UNAVAILABLE
            requested = True
            send_packet(
                conn,
                nonce=nonce,
                update=update["update_id"],
                message=m.message_id,
                observed=observed,
                callback=m.callback_id,
                token=m.data,
            )
            if read_packet(conn) != {"reserved": nonce}:
                return _NOT_RESERVED
            reserved = True
            # The card can be old. Telegram must still accept this exact query now.
            if (
                service.telegram.call(
                    "answerCallbackQuery",
                    callback_query_id=m.callback_id,
                    text="Проверяю установку.",
                )
                is not True
            ):
                raise ValueError("unconfirmed installation callback")
            receipt = _receipt(service, route, bot, offer.tag, m.message_id)
            transferred = True
            send_packet(conn, nonce=nonce, receipt=receipt)
            if read_packet(conn) != {"accepted": nonce}:
                raise ValueError("unconfirmed installation handoff")
    except (ValueError, TypeError, OSError, RecursionError, OverflowError, TelegramError):
        if not reserved:
            return _NOT_RESERVED if requested else _UNAVAILABLE
        # Answering a query is one-shot. Report subsequent failure in the exact topic.
        reason = (
            _UNKNOWN
            if transferred
            else (
                "Telegram не подтвердил нажатие или сообщение в теме. "
                "Установка не запущена. Нужен новый план."
            )
        )
        try:
            service.telegram.send_html(m.chat_id, m.thread_id, reason)
        except (TelegramError, OSError):
            logging.getLogger(__name__).warning("Install outcome notice not confirmed")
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
    service._send_text(
        message, "Установка по текстовой команде выключена. Попросите подготовить кнопку установки."
    )
    return True


def handle_install_press(service: Any, callback: TopicCallback, update: dict[str, Any]) -> bool:
    config = service.config
    route = resolve_route(config, callback.thread_id)
    bot = config.hub_bot.telegram_user_id if config.hub_bot else None
    observed = int(time.time())
    raw = update.get("callback_query") if type(update) is dict else None
    if not isinstance(raw, dict) or not isinstance(raw.get("from"), dict):
        service.telegram.answer_callback(callback.callback_id, _UNAVAILABLE)
        return False
    msg = raw.get("message")
    if (
        getattr(service, "ingress_identity", None) != "hub"
        or getattr(service, "direct_messages_only", False)
        or set(update) != {"update_id", "callback_query"}
        or type(update["update_id"]) is not int
        or not 0 < update["update_id"] < 2**63
        or "inline_message_id" in raw
        or "game_short_name" in raw
        or not re.fullmatch("[!-~]{1,128}", callback.callback_id)
        or not re.fullmatch("hi:[0-9a-f]{40}", callback.data)
        or not route
        or callback.sender_id != route.owner_user_id
        or raw["from"].get("is_bot") is not False
        or type(bot) is not int
        or bot <= 0
        or not isinstance(msg, dict)
        or not original(msg, route, bot, bot=True)
        or type(msg.get("date")) is not int
        or msg["date"] <= 0
    ):
        service.telegram.answer_callback(callback.callback_id, _UNAVAILABLE)
        return False
    if not service.state.claim_callback(callback.callback_id, observer_agent_id="hub"):
        service.telegram.answer_callback(callback.callback_id)
        return False
    try:
        resolve_project_context(
            config, service.state, chat_id=callback.chat_id, expected_project_id=route.project_id
        )
        reason = _submit(service, callback, route, bot, update, observed)
    except ProjectResolutionError:
        reason = _UNAVAILABLE
    if reason:
        service.telegram.answer_callback(callback.callback_id, reason)
    return True
