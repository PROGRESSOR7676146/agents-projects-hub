"""Follow owner renames of bound forum topics; titles are display metadata only."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .hub_config import HubConfig
from .project_resolution import ProjectResolutionError, resolve_project_context
from .state import HubState
from .telegram import TopicRename, is_topic_edit, parse_topic_rename


def observe_topic_rename(config: HubConfig, state: HubState, rename: TopicRename) -> bool:
    """Store an authorized rename of a topic in a bound project group.

    Topic identity stays the numeric (chat_id, thread_id); routing, sessions and
    execution scope never depend on the title, so a rename changes display only.
    """
    if not config.is_authorized(rename.sender_id, rename.chat_id, rename.thread_id):
        return False
    try:
        resolved = resolve_project_context(config, state, chat_id=rename.chat_id)
    except ProjectResolutionError:
        return False
    existing = state.find_topic(rename.chat_id, rename.thread_id)
    if existing is not None and existing.project_id != resolved.project.project_id:
        return False
    # An existing topic keeps its execution scope: only the title changes.
    state.observe_topic(
        project_id=resolved.project.project_id,
        chat_id=rename.chat_id,
        thread_id=rename.thread_id,
        title=rename.title,
        execution_root=resolved.project.root if existing is None else None,
    )
    return True


def observe_forum_event(
    config: HubConfig, state: HubState, update: dict[str, Any], ingress: str | None
) -> bool | None:
    if is_topic_edit(update):
        rename = parse_topic_rename(update)
        return rename is not None and observe_topic_rename(config, state, rename)
    message = update.get("message")
    if not isinstance(message, dict) or "forum_topic_reopened" not in message:
        return None
    chat, actor = message.get("chat"), message.get("from")
    thread, mid = message.get("message_thread_id", 1), message.get("message_id")
    if (
        ingress != "hub"
        or not isinstance(chat, dict)
        or chat.get("type") != "supergroup"
        or chat.get("is_forum") is not True
        or type(chat.get("id")) is not int
        or not isinstance(actor, dict)
        or type(actor.get("id")) is not int
        or actor["id"] not in config.owner_user_ids
        or actor.get("is_bot") is not False
        or type(thread) is not int
        or thread <= 0
        or type(mid) is not int
        or mid <= 0
        or message.get("forum_topic_reopened") != {}
        or "forward_origin" in message
    ):
        return False
    topic = state.find_topic(chat["id"], thread)
    if not topic:
        return False
    try:
        resolve_project_context(
            config, state, chat_id=chat["id"], expected_project_id=topic.project_id
        )
    except ProjectResolutionError:
        return False
    return state.delivery.rescue.reopen(chat["id"], thread, mid, datetime.now(timezone.utc))
