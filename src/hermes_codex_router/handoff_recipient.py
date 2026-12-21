"""A stateless provider picker on a delivered single-session handoff."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from .delivery_receipts import DeliveryReceipts
from .provider_catalog import DEFAULT_CATALOG_TTL, ProviderCatalogError
from .served_models import default_request_served
from .session_handoff import handoff_binding, keyboard
from .state_errors import StateError
from .telegram import TopicCallback

Pair = tuple[str, str]
PAGE = 7


@dataclass(frozen=True)
class Offer:
    agent_id: str
    name: str
    pairs: tuple[Pair, ...]
    catalog: bool

    def destination(self, n: int) -> tuple[str, str, str]:
        return self.agent_id, *self.pairs[n]


def _offer(service: Any, agent: Any, topic_id: int) -> Offer | None:
    default = (agent.default_model, agent.default_effort)
    fallback = Offer(agent.agent_id, agent.display_name, (default,), False)
    try:
        snapshot = service._cached_provider_catalog(agent.agent_id)
        cache = service._catalog_cache()
        if cache.is_stale(agent.agent_id):
            return fallback
    except (ProviderCatalogError, OSError, ValueError):
        return fallback
    now = datetime.now(timezone.utc)
    route = snapshot.route
    if (
        snapshot.agent_id != agent.agent_id
        or not timedelta(0) <= now - snapshot.updated_at <= DEFAULT_CATALOG_TTL
        or snapshot.last_failure_at
        and snapshot.last_failure_at >= snapshot.updated_at
    ):
        return fallback
    if agent.catalog_route_environment is not None and (
        route is None
        or route.route_file != str(agent.catalog_route_environment)
        or not timedelta(0) <= now - route.checked_at <= DEFAULT_CATALOG_TTL
    ):
        return fallback
    pairs = tuple(
        dict.fromkeys(
            (model.model_id, effort)
            for model in snapshot.models
            for effort in model.efforts
            if route is None
            or default_request_served(route.rule, model.model_id, effort, route.served)
        )
    )
    if not pairs:
        return None
    # Session settings include /model choices even before the next request.
    # Never pass a session identity, text or other project data to the picker.
    rows = service.state._connection.execute(
        """SELECT s.model,s.effort FROM agent_sessions s JOIN topics t USING(topic_id)
            WHERE s.agent_id=? AND t.project_id=(SELECT project_id FROM topics WHERE topic_id=?)
            ORDER BY (s.topic_id=?) DESC, s.updated_at DESC, s.generation DESC, s.session_id""",
        (agent.agent_id, topic_id, topic_id),
    )
    preferred = next(
        (tuple(row) for row in rows if tuple(row) in pairs),
        default if default in pairs else pairs[0],
    )
    return Offer(
        agent.agent_id,
        agent.display_name,
        (preferred, *(pair for pair in pairs if pair != preferred)),
        True,
    )


def recipient_choices(service: Any, callback: TopicCallback, card: Any) -> dict[str, Any]:
    """Opaque actions select recomputed offers, never data supplied in callback text."""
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
        offer = _offer(service, agent, source.topic_id)
        if offer is None:
            continue
        identity = (
            "handoff-model-v1",
            offer.pairs,
            offer.catalog,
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
        action = "models" if offer.catalog else "default"
        result[f"ho:{action}:{handoff_binding(card.job.job_id)}:{token}"] = offer
    return result


def picker_markup(card: Any, choices: dict[str, Any], *, back: bool) -> dict[str, object]:
    binding = handoff_binding(card.job.job_id)
    if back:
        return keyboard(card.labels, binding, choose_agent=True)
    rows = [
        [
            {
                "text": f"Передать {agent.name} · {agent.pairs[0][0]} · {agent.pairs[0][1]}",
                "callback_data": action,
            }
        ]
        for action, agent in choices.items()
    ]
    rows.append([{"text": "← Назад", "callback_data": f"ho:topic-back:{binding}"}])
    return {"inline_keyboard": rows}


def _selection(root: str, pair: Pair) -> str:
    # Bind the actual choice separately from navigation, including the whole
    # catalog and proposed order via the parent token.
    digest = hashlib.sha256(json.dumps((root, pair)).encode()).hexdigest()[:24]
    return f"ho:use:{root.split(':')[2]}:{digest}"


def model_step(
    data: str, offers: dict[str, Offer]
) -> tuple[dict[str, object] | None, tuple[str, str, str] | None]:
    """No menu state. Recheck the exact card, proposal and visible catalog each time."""
    parts = data.split(":")
    if len(parts) not in (4, 5):
        return None, None
    _, action, binding, token = parts[:4]
    if action == "default":
        return (None, offers[data].destination(0)) if data in offers else (None, None)
    if action == "use":
        for key, option in offers.items():
            if option.catalog:
                for i, pair in enumerate(option.pairs):
                    if data == _selection(key, pair):
                        return None, option.destination(i)
        return None, None
    root = f"ho:models:{binding}:{token}"
    offer = offers.get(root)
    if offer is None:
        return None, None
    if len(parts) == 5 and (not parts[4].isascii() or not parts[4].isdigit() or len(parts[4]) > 5):
        return None, None
    n = int(parts[4]) if len(parts) == 5 else 0
    if action != "models" or n % PAGE or n >= len(offer.pairs):
        return None, None
    rows = []
    for i, (model, effort) in enumerate(offer.pairs[n : n + PAGE], start=n):
        label = ("Оставить " if i == 0 else "") + f"{model} · {effort}"
        rows.append([{"text": label, "callback_data": _selection(root, (model, effort))}])
    nav = [
        {"text": text, "callback_data": f"{root}:{offset}"}
        for text, offset in (("‹", n - PAGE), ("›", n + PAGE))
        if 0 <= offset < len(offer.pairs)
    ]
    if nav:
        rows.append(nav)
    rows.append([{"text": "← Назад", "callback_data": f"ho:topic-agents:{binding}"}])
    return {"inline_keyboard": rows}, None
