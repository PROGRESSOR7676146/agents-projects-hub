"""A stateless provider picker on a delivered single-session handoff."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from .delivery_receipts import DeliveryReceipts
from .session_handoff import handoff_binding, keyboard
from .state_errors import StateError
from .telegram import TopicCallback


def recipient_choices(service: Any, callback: TopicCallback, card: Any) -> dict[str, Any]:
    """Opaque actions select configured defaults, never data supplied in callback text."""
    config = service.config
    source = card.source
    if (
        source.session_id != card.target.session_id
        or callback.sender_id not in config.owner_user_ids
        or config.dispatch_mode != "queue"
        or config.queue_runtime != "external"
        or config.outbox_runtime != "external"
        or source.agent_id not in config.external_worker_agent_ids
    ):
        return {}
    db = service.state._connection
    outbox = db.execute(
        """SELECT outbox_id FROM telegram_outbox WHERE job_id=? AND
            purpose='provider_result' AND sender_agent_id=? AND chat_id=? AND thread_id=?""",
        (card.job.job_id, source.agent_id, callback.chat_id, callback.thread_id),
    ).fetchall()
    if len(outbox) != 1 or not DeliveryReceipts(db, StateError).terminal_outbox_is_receipt_verified(
        outbox[0][0]
    ):
        return {}
    result = {}
    for agent in config.agents:
        if (
            agent.managed_externally
            or agent.agent_id == source.agent_id
            or agent.agent_id not in config.external_worker_agent_ids
        ):
            continue
        identity = (
            "topic-only",  # A project-wide reader must refuse this final action after rollback.
            card.job.job_id,
            source.session_id,
            callback.chat_id,
            callback.thread_id,
            callback.message_id,
            callback.sender_id,
            agent.agent_id,
            agent.runtime,
            agent.default_model,
            agent.default_effort,
            config.codex_permission_profile,
        )
        token = hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:24]
        result[f"ho:to:{handoff_binding(card.job.job_id)}:{token}"] = agent
    return result


def picker_markup(card: Any, choices: dict[str, Any], *, back: bool) -> dict[str, object]:
    binding = handoff_binding(card.job.job_id)
    if back:
        return keyboard(card.labels, binding, choose_agent=True)
    rows = [
        [
            {
                "text": f"Передать {agent.display_name} · {agent.default_model}",
                "callback_data": action,
            }
        ]
        for action, agent in choices.items()
    ]
    rows.append([{"text": "← Назад", "callback_data": f"ho:topic-back:{binding}"}])
    return {"inline_keyboard": rows}
