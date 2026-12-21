"""The Hub bot can privately offer an unavailable topic's saved text to its author."""

from __future__ import annotations

import html
import sqlite3
from datetime import datetime, timezone
from typing import Any

from .hub_config import HubConfig
from .project_resolution import ProjectResolutionError, resolve_project_context
from .registry import RegistryError
from .state import HubState, StateError
from .telegram import TelegramError, TopicCallback
from .telegram_delivery_hold_ingress import send_private_copy
from .topic_execution import resolve_topic_execution_root
from .topic_rescue_state import Rescue

RESCUE_PREFIX = "saved:"


def _current(config: HubConfig, state: HubState, rescue: Rescue) -> bool:
    hub = config.hub_bot
    if (
        not config.hub_delivery_hold_recovery_enabled
        or hub is None
        or rescue.bot != hub.telegram_user_id
        or rescue.owner not in config.owner_user_ids
    ):
        return False
    try:
        resolved = resolve_project_context(
            config, state, chat_id=rescue.chat, expected_project_id=rescue.project
        )
        resolve_topic_execution_root(state, resolved.registry, state.get_topic(rescue.topic))
    except (ProjectResolutionError, RegistryError, StateError, KeyError):
        return False
    return True


def send_notice(config: HubConfig, state: HubState, telegram: Any, now: datetime) -> bool:
    rescue = state.delivery.rescue.claim(now)
    if not rescue:
        return False
    if not _current(config, state, rescue):
        return True
    try:
        message = telegram.send_html(
            rescue.owner,
            1,
            f"Тема «{html.escape(rescue.title[:128])}» недоступна. Ответ сохранён. "
            "Очередь этой темы приостановлена. Копия доступна 7 дней."
            + (" Кнопка вернёт текст без вложений." if rescue.attachments else ""),
            reply_markup={
                "inline_keyboard": [
                    [{"text": "Получить результат", "callback_data": RESCUE_PREFIX + rescue.token}]
                ]
            },
        )
    except TelegramError:
        # The attempt was fenced before I/O. Never retry or route to another chat.
        return True
    state.delivery.rescue.receipt(rescue.token, message)
    return True


def handle_press(service: Any, callback: TopicCallback, update: dict[str, Any]) -> bool:
    answer = "Кнопка уже не действует."
    hub = service.config.hub_bot
    message = update["callback_query"]["message"]
    if (
        getattr(service, "ingress_identity", None) == "hub"
        and not getattr(service, "direct_messages_only", False)
        and hub is not None
        and hub.telegram_user_id is not None
        and callback.message_sender_id == hub.telegram_user_id
        and callback.sender_id in service.config.owner_user_ids
        and callback.chat_id == callback.sender_id
        and callback.thread_id == 1
        and message["chat"]["type"] == "private"
        and callback.callback_id
        and type(message.get("message_id")) is int
        and type(update["callback_query"]["from"].get("id")) is int
        and update["callback_query"]["from"].get("is_bot") is False
        and not any(field.startswith("forward_") for field in message)
        and service.state.claim_callback(callback.callback_id, observer_agent_id="hub")
    ):
        try:
            rescue = service.state.delivery.rescue.copy(
                callback.data.removeprefix(RESCUE_PREFIX),
                callback.message_id,
                callback.sender_id,
                hub.telegram_user_id,
                datetime.now(timezone.utc),
            )
            if rescue and _current(service.config, service.state, rescue):
                label = f"Копия ответа из темы «{html.escape(rescue.title[:128])}»."
                if rescue.attachments:
                    label += " Вложения оригинала не включены."
                send_private_copy(service.telegram, rescue.owner, label, rescue.text)
                answer = "Копия отправлена."
        except (OSError, TelegramError):
            answer = "Доставка копии не подтверждена. Можно запросить её ещё раз."
        except (StateError, sqlite3.Error):
            answer = "Не удалось проверить сохранённый ответ."
    service.telegram.answer_callback(callback.callback_id, answer)
    return True
