"""Forward one pressed button as the sender's ordinary text reply.

A press adds no authority: the text enters normal ingress exactly as if the
sender had typed it. The pressed Hub message id is unique in the chat and never
a user message, so durable admission is idempotent per pressed message and a
retried press cannot start a second turn.
"""

from __future__ import annotations

import hashlib
from typing import Any

from .telegram import TopicCallback, _InternalSyntheticTopicUpdate


def forward_press_as_reply(
    service: Any, callback: TopicCallback, project_id: str, text: str
) -> bool:
    """Return whether ingress accepted the reply; nothing is marked here."""
    synthetic_update_id = -(
        int.from_bytes(hashlib.sha256(callback.callback_id.encode("utf-8")).digest()[:4], "big") + 1
    )
    message: dict[str, object] = {
        "message_id": callback.message_id,
        "from": {"id": callback.sender_id, "is_bot": False},
        "chat": {
            "id": callback.chat_id,
            "type": "supergroup",
            "title": project_id,
            "is_forum": True,
        },
        "text": text,
    }
    if callback.thread_id != 1:
        message["message_thread_id"] = callback.thread_id
        message["is_topic_message"] = True
    return bool(
        service.handle_update(
            _InternalSyntheticTopicUpdate(update_id=synthetic_update_id, message=message)
        )
    )
