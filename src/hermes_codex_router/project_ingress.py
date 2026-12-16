"""Validate the selected topic provider before routing group input."""

from __future__ import annotations

from typing import Any

from .routing import is_emergency_stop, parse_command
from .telegram import TopicCallback, TopicMessage


def prepare_recipient(service: Any, topic: Any, message: Any) -> str | None:
    command = None if message.is_forwarded else parse_command(message.text)
    if not message.is_forwarded and (
        is_emergency_stop(message.text)
        or (command and command.name in {"agent", "return", "release", "connect"})
    ):
        return None
    if topic.active_agent_id is None:
        return None
    try:
        service.config.require_agent(topic.active_agent_id)
    except KeyError:
        return "Исполнитель темы недоступен. Выберите другого через /agent."
    return None


def callback_message(callback: TopicCallback, project_id: str) -> TopicMessage:
    return TopicMessage(
        update_id=0,
        message_id=callback.message_id,
        chat_id=callback.chat_id,
        thread_id=callback.thread_id,
        chat_title=project_id,
        sender_id=callback.sender_id,
        text="",
    )
