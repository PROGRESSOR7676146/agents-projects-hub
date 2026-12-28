"""Identify the receiving bot before entering the shared Controller dispatcher."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from typing import Any

from .personal_chats import PERSONAL_BASE, PersonalChat
from .project_resolution import ProjectResolutionError, resolve_project_context
from .routing import is_emergency_stop, parse_command
from .state import HubState, TopicRecord
from .telegram import (
    TopicCallback,
    TopicMessage,
    _InternalSyntheticTopicUpdate,
    parse_direct_callback,
    parse_direct_message,
    parse_topic_callback,
    parse_topic_message,
)


def controller_input(service: Any, update: dict[str, Any]) -> TopicMessage | TopicCallback | bool:
    personal: PersonalChat | None = getattr(service, "personal", None)
    if not getattr(service, "direct_messages_only", False):
        group = parse_topic_callback(update) or parse_topic_message(update)
        if group is not None:
            return group if group.chat_id < PERSONAL_BASE else False
    if personal and isinstance(update, _InternalSyntheticTopicUpdate):
        # Only in-process menu actions and verified choice presses get this type.
        msg = update["message"]
        if msg["chat"]["id"] != personal.chat_id:
            return False
        update = {
            **update,
            "message": {**msg, "chat": {"type": "private", "id": personal.owner_user_id}},
        }
    item = parse_direct_callback(update, personal=personal is not None) or parse_direct_message(
        update
    )
    if item is None or item.chat_id >= PERSONAL_BASE:
        return False
    if personal is None:
        return item
    origin = update["callback_query" if isinstance(item, TopicCallback) else "message"]
    raw = origin["message"] if isinstance(item, TopicCallback) else origin
    if any(
        key in raw for key in ("guest_query_id", "business_connection_id", "via_bot", "sender_chat")
    ):
        return False
    if (
        origin["from"].get("is_bot") is not False
        or item.sender_id != personal.owner_user_id
        or not service.config.is_authorized(item.sender_id, item.chat_id, item.thread_id)
        or type(item.thread_id) is not int
        or item.thread_id <= 0
    ):
        return False
    if isinstance(item, TopicCallback):
        if item.message_sender_id != personal.bot_user_id or not allowed_control(
            personal.agent_id, item.data
        ):
            service.telegram.answer_callback(item.callback_id, "Эта кнопка здесь недоступна.")
            return False
    scoped = replace(item, chat_id=personal.chat_id)
    topic = service.state.find_topic(personal.chat_id, item.thread_id)
    if (
        isinstance(scoped, TopicMessage)
        and not scoped.is_forwarded
        and is_emergency_stop(scoped.text)
        and topic
        and topic.project_id == personal.project_id
        and topic.active_agent_id == personal.agent_id
    ):
        # A missing folder must not take away the owner's stop channel.
        return stop_topic(service, scoped, topic)
    try:
        resolved = resolve_project_context(
            service.config,
            service.state,
            chat_id=personal.chat_id,
            expected_project_id=personal.project_id,
        )
        service.registry = resolved.registry
        if topic and (
            topic.project_id != personal.project_id
            or topic.execution_scope != f"root:{personal.root}"
            or topic.active_agent_id not in (None, personal.agent_id)
        ):
            raise ProjectResolutionError("personal_binding_changed")
    except ProjectResolutionError:
        refusal = "Личная папка недоступна или изменилась. Запуск заблокирован."
        if isinstance(item, TopicCallback):
            service.telegram.answer_callback(item.callback_id, refusal)
        else:
            service._send_text(scoped, refusal)
        return True
    if isinstance(scoped, TopicCallback):
        if topic is None:
            service.telegram.answer_callback(scoped.callback_id, "Эта кнопка устарела.")
            return False
        return scoped
    topic = service._topic(scoped, personal.project_id)
    service._ensure_default_session(topic)
    command = None if scoped.is_forwarded else parse_command(scoped.text)
    if (
        command
        and not is_emergency_stop(scoped.text)
        and command.name
        not in {"menu", "model", "status", "accounts", "new", "local", "return", "goal", "widget"}
    ):
        if not service.state.claim_message(
            scoped.chat_id, scoped.message_id, observer_agent_id=personal.agent_id
        ):
            return False
        text = (
            f"{service.agent.display_name} · личная папка {personal.root.name}\n"
            "Отправьте задачу или файл. /model — модель, /status — состояние. "
            "/widget — пульс сессии. /new начинает новый разговор. Файлы остаются в этой папке."
            if command.name == "start"
            else "Команда недоступна в личном чате. Откройте /menu."
        )
        if scoped.attachments or scoped.unavailable_materials:
            text = "Вложение не принято. Отправьте файл отдельно от команды."
        service._send_text(scoped, text)
        return True
    return scoped


def allowed_control(agent_id: str, data: str) -> bool:
    action = data.split("~", 1)[0]
    if action.startswith(("new:", "ch:", "menu:", "pn:")):
        return True
    if action.startswith("ho:"):
        return action.split(":")[1] in {"0", "1", "2", "3", "4", "5", "6", "done"}
    prefix, _, tail = action.partition(":")
    return (
        prefix in {"provider", "models", "modelrefresh", "choose", "use"}
        and tail.split(":")[0] == agent_id
    )


def callback_receipt_key(callback: TopicCallback) -> str:
    if callback.chat_id < PERSONAL_BASE:
        return callback.callback_id
    return hashlib.sha256(
        f"personal:{callback.chat_id}:{callback.callback_id}".encode()
    ).hexdigest()


def initial_offset(service: Any, identity: str) -> int | None:
    offset = service.state.get_bot_offset(identity)
    if not getattr(service, "personal", None) or service.agent.runtime not in {
        "opencode",
        "antigravity",
    }:
        return offset
    path = service.config.state_path
    previous = path.with_name(f"{path.stem}-{identity}-dm{path.suffix}")
    if previous.is_symlink():
        raise ValueError("invalid legacy personal state")
    if not previous.exists():
        return offset
    legacy = HubState.open_read_only(previous)
    try:
        prior = legacy.get_bot_offset(identity)
    finally:
        legacy.close()
    return max(offset or 0, prior or 0) or None


def stop_topic(service: Any, message: TopicMessage, topic: TopicRecord) -> bool:
    active = service.state.active_session(topic.topic_id)
    target_agent_id = active.agent_id if active is not None else service.agent.agent_id
    request_id, cancelled, pending = service.state.request_emergency_stop(
        topic_id=topic.topic_id,
        chat_id=message.chat_id,
        message_id=message.message_id,
        target_agent_id=target_agent_id,
        prepare_notice=(
            service.config.hub_bot is not None and service.config.outbox_runtime == "external"
        ),
    )
    discarded_materials = service._discard_pending_materials(topic, keep_session=None)
    discarded_materials += service._discard_terminal_materials(topic)
    detail = "Останавливаю активную работу" if pending else "Активной работы нет"
    if cancelled:
        detail += f"; отменено задач в очереди: {cancelled}"
    if message.attachments or message.unavailable_materials:
        detail += "; вложения в команде остановки не приняты и не прочитаны"
    if discarded_materials:
        detail += f"; удалено ожидающих материалов: {discarded_materials}"
    detail += "."
    durable = (
        service.config.hub_bot is not None
        and service.config.outbox_runtime == "external"
        and bool(service.state.task_notices.notices_for_stop(request_id))
    )
    if not durable:
        service._send_text(message, detail)
    return True
