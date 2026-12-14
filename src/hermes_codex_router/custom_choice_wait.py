"""The owner's pending «Свой вариант» of a handoff card (ADR 0114, ADR 0097).

A press of «Свой вариант» never reaches a model. Hub asks the owner to type the
variant and leaves one passive mark for the topic: the next plain text of the
owner is that variant. The mark lives in append-only ``observed_callbacks`` rows
(``hwait:`` opens, ``hwend:`` closes), so it needs no schema change and an
earlier release simply ignores it. The latest opened mark of a topic is the only
pending one: a newer press supersedes an older one. The mark has no expiry, never
blocks the queue or a session, and survives a restart.
"""

from __future__ import annotations

from typing import Any

from .state_values import _now

_OPEN = "hwait"
_CLOSE = "hwend"
_REMINDED = "hwrem"


def _key(kind: str, chat_id: int, thread_id: int, card_id: int | None = None) -> str:
    base = f"{kind}:{chat_id}:{thread_id}:"
    return base if card_id is None else f"{base}{card_id}"


def _attempts(state: Any, chat_id: int, thread_id: int, card_id: int) -> int:
    row = state._connection.execute(
        "SELECT COUNT(*) FROM observed_callbacks WHERE callback_id LIKE ?",
        (_key(_OPEN, chat_id, thread_id, card_id) + ":%",),
    ).fetchone()
    return int(row[0])


def mark_wait_in_transaction(
    state: Any, chat_id: int, thread_id: int, card_id: int, *, opening: bool
) -> bool:
    """Pair choice and its generic wait must commit together with the owner's claim."""
    db = state._connection
    if not db.in_transaction:
        raise RuntimeError("missing variant transaction")
    attempt = _attempts(state, chat_id, thread_id, card_id) - (0 if opening else 1)
    key = _key(_OPEN if opening else _CLOSE, chat_id, thread_id, card_id)
    return bool(
        db.execute(
            "INSERT OR IGNORE INTO observed_callbacks VALUES (?, 'hub', ?)",
            (f"{key}:{attempt}", _now()),
        ).rowcount
    )


def open_wait(state: Any, chat_id: int, thread_id: int, card_id: int, *, observer: str) -> None:
    """Mark that the owner is expected to type a variant for this card.

    Every opening has its own numbered key, so a card whose earlier mark was
    closed (a crash, then a withdrawal) can open a fresh one.
    """
    attempt = _attempts(state, chat_id, thread_id, card_id)
    state.claim_callback(
        f"{_key(_OPEN, chat_id, thread_id, card_id)}:{attempt}", observer_agent_id=observer
    )


def pending_card(state: Any, chat_id: int, thread_id: int) -> int | None:
    """The card whose variant is awaited in this topic, or ``None``."""
    row = state._connection.execute(
        "SELECT callback_id FROM observed_callbacks WHERE callback_id LIKE ? "
        "ORDER BY rowid DESC LIMIT 1",
        (_key(_OPEN, chat_id, thread_id) + "%",),
    ).fetchone()
    if row is None:
        return None
    _, _, _, card, attempt = str(row[0]).split(":")
    closed = state._connection.execute(
        "SELECT 1 FROM observed_callbacks WHERE callback_id = ?",
        (f"{_key(_CLOSE, chat_id, thread_id, int(card))}:{attempt}",),
    ).fetchone()
    return None if closed is not None else int(card)


def close_wait(state: Any, chat_id: int, thread_id: int, card_id: int, *, observer: str) -> bool:
    """Close the card's latest mark; only the first closer gets ``True``."""
    attempt = max(_attempts(state, chat_id, thread_id, card_id) - 1, 0)
    return bool(
        state.claim_callback(
            f"{_key(_CLOSE, chat_id, thread_id, card_id)}:{attempt}", observer_agent_id=observer
        )
    )


def cancel_wait(state: Any, chat_id: int, thread_id: int, *, observer: str) -> None:
    """Any other input of the owner withdraws a pending mark."""
    card_id = pending_card(state, chat_id, thread_id)
    if card_id is not None:
        close_wait(state, chat_id, thread_id, card_id, observer=observer)


def remind_once(state: Any, chat_id: int, thread_id: int, card_id: int, *, observer: str) -> bool:
    """Whether the «text needed» reminder of this mark may be sent now (once)."""
    return bool(
        state.claim_callback(
            _key(_REMINDED, chat_id, thread_id, card_id), observer_agent_id=observer
        )
    )


__all__ = [
    "cancel_wait",
    "close_wait",
    "open_wait",
    "pending_card",
    "remind_once",
]
