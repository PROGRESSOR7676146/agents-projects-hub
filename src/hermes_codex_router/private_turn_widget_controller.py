"""Explicit owner selection for the Hub bot's personal current-turn card."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .private_turn_widget_state import PrivateWidgetStore
from .project_resolution import (
    ProjectResolutionError,
    list_resolved_project_groups,
    resolve_project_context,
    resolve_project_group,
)
from .registry import PROJECT_ID
from .telegram import TopicMessage
from .telegram_multipart import split_telegram_html

if TYPE_CHECKING:
    from .service import ProjectHubService


def try_handle_private_widget_command(
    service: ProjectHubService, message: TopicMessage, raw: object
) -> bool | None:
    tokens = message.text.split()
    if not tokens:
        return None
    command, separator, addressed = tokens[0].casefold().partition("@")
    bot = service.config.hub_bot
    if command != "/widget" or bot is None:
        return None
    if separator and addressed != bot.telegram_username.casefold():
        return False if message.chat_id == message.sender_id else None
    if getattr(service, "ingress_identity", service.agent.agent_id) != "hub":
        return False
    if message.sender_id not in service.config.owner_user_ids or message.is_forwarded:
        return False
    if not isinstance(raw, dict):
        return False
    # Guest- and business-bot chats can reuse a real DM's numeric chat ID.
    if any(
        key in raw for key in ("guest_query_id", "business_connection_id", "via_bot", "sender_chat")
    ):
        return False
    if any(
        type(value) is not int or value <= 0 for value in (raw["from"]["id"], raw["message_id"])
    ):
        return False
    if message.chat_id != message.sender_id:
        try:
            resolve_project_context(service.config, service.state, chat_id=message.chat_id)
        except ProjectResolutionError:
            return False
    if not service.state.claim_message(
        message.chat_id, message.message_id, observer_agent_id="hub"
    ):
        return False
    if raw["chat"].get("type") != "private" or message.chat_id != message.sender_id:
        service._send_text(message, "Откройте личный чат с Hub и отправьте /widget.")
        return True
    if message.attachments or message.unavailable_materials or message.text_source != "text":
        service._send_text(message, "Отправьте /widget отдельным текстовым сообщением.")
        return True

    arguments = tokens[1:]
    if arguments == ["off"]:
        PrivateWidgetStore(service.state).disable(message.sender_id)
        service._send_text(message, "Обновление карточки выключено.")
        return True
    if (
        type(bot.telegram_user_id) is not int
        or bot.telegram_user_id <= 0
        or service.config.dispatch_mode != "queue"
        or service.config.queue_runtime != "external"
        or service.config.outbox_runtime != "external"
    ):
        service._send_text(
            message, "Для отправки карточки нужны настроенный Hub-бот и внешняя очередь отправки."
        )
        return True
    if not arguments:
        groups = list_resolved_project_groups(service.config, service.state)
        choices = sorted(item.project.project_id for item in groups if item.chat_id < 0)
        if choices:
            commands = [
                f"<code>/widget {project}</code>"
                if project != "off"
                else "<code>/widget project off</code>"
                for project in choices
            ]
            listing = (
                "Выберите проект для карточки «Текущий ход». Отправьте одну из команд.\n\n"
                + "\n".join(commands)
            )
            for part in split_telegram_html(listing + "\n\nОстановить обновления — /widget off."):
                service.telegram.send_html(message.chat_id, message.thread_id, part)
        else:
            service._send_text(message, "Нет доступных проектов с привязанной группой Telegram.")
        return True
    # “off” is also a valid registered project ID.
    if len(arguments) == 2 and arguments[0] == "project":
        arguments = arguments[1:]
    if len(arguments) != 1 or not PROJECT_ID.fullmatch(arguments[0]):
        service._send_text(message, "Список доступных проектов — /widget.")
        return True
    project_id = arguments[0]
    try:
        target = resolve_project_group(service.config, service.state, project_id=project_id)
    except ProjectResolutionError:
        target = None
    if target is None or target.chat_id >= 0:
        service._send_text(message, "Этот проект недоступен. Список доступных проектов — /widget.")
        return True
    PrivateWidgetStore(service.state).select(
        message.sender_id, project_id, target.chat_id, bot_id=bot.telegram_user_id
    )
    service._send_text(message, f"Выбран проект {project_id} для карточки «Текущий ход».")
    return True
