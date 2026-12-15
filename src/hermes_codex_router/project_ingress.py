"""Reconcile group input with the project's one provider before routing."""

from __future__ import annotations

from typing import Any

from .project_agent import project_agent
from .routing import is_emergency_stop, parse_command
from .state_errors import StateError
from .telegram import TopicCallback, TopicMessage


def prepare_recipient(service: Any, topic: Any, message: Any) -> str | None:
    command = None if message.is_forwarded else parse_command(message.text)
    if not message.is_forwarded and (
        is_emergency_stop(message.text)
        or (command and command.name in {"agent", "return", "release", "connect"})
    ):
        return None
    try:
        agent_id = project_agent(service.state._connection, topic.project_id)
        if agent_id is None:
            return None
        agent = service.config.require_agent(agent_id)
        if topic.active_agent_id is not None:
            return None
        service.state._sessions_state.inherit_project(
            topic.topic_id, agent_id, agent.default_model, agent.default_effort
        )
    except StateError as exc:
        if (
            command
            and command.name in {"status", "menu", "accounts"}
            and topic.active_agent_id is not None
        ):
            return None
        return str(exc)
    except KeyError:
        return "Исполнитель проекта недоступен. Выберите другого через /agent."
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
