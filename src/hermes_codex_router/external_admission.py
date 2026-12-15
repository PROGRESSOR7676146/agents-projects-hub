from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .state import HubState, StateError


@dataclass(frozen=True, slots=True)
class PendingHandoff:
    handoff_id: str
    source_agent_id: str
    text: str


@dataclass(frozen=True, slots=True)
class VisibleContext:
    text: str
    last_turn_id: int


def _topic_agent_session(
    connection: sqlite3.Connection,
    chat_id: int,
    thread_id: int,
    agent_id: str,
) -> str | None:
    row = connection.execute(
        """SELECT s.session_id FROM agent_sessions s
           JOIN topics t ON t.topic_id = s.topic_id
           WHERE t.chat_id = ? AND t.thread_id = ? AND s.agent_id = ?
             AND s.status IN ('active', 'satellite')
           ORDER BY s.generation DESC LIMIT 1""",
        (chat_id, thread_id, agent_id),
    ).fetchone()
    return None if row is None else str(row[0])


def telegram_contract_required(
    state_path: Path,
    chat_id: int,
    thread_id: int,
    *,
    agent_id: str,
    version: int,
) -> bool:
    """Whether an external provider session still needs the full contract."""
    if version <= 0 or not agent_id:
        return True
    path = state_path.expanduser().resolve()
    if not path.is_file():
        return True
    connection: sqlite3.Connection | None = None
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=0.2)
        session_id = _topic_agent_session(connection, chat_id, thread_id, agent_id)
        if session_id is None:
            return True
        row = connection.execute(
            "SELECT integer_value FROM runtime_checkpoints WHERE checkpoint_key = ?",
            (f"telegram-contract:{session_id}",),
        ).fetchone()
        current = 0 if row is None else max(0, int(row[0]))
        return current < version
    except (OSError, sqlite3.Error, ValueError):
        return True
    finally:
        if connection is not None:
            connection.close()


def acknowledge_telegram_contract_for_topic(
    state_path: Path,
    chat_id: int,
    thread_id: int,
    *,
    agent_id: str,
    version: int,
) -> bool:
    """Acknowledge a contract only after an external provider completed."""
    if version <= 0 or not agent_id:
        return False
    path = state_path.expanduser().resolve()
    if not path.is_file():
        return False
    connection: sqlite3.Connection | None = None
    try:
        connection = sqlite3.connect(path, timeout=0.5)
        with connection:
            session_id = _topic_agent_session(connection, chat_id, thread_id, agent_id)
            if session_id is None:
                return False
            connection.execute(
                """INSERT INTO runtime_checkpoints
                   (checkpoint_key, integer_value, updated_at)
                   VALUES (?, ?, datetime('now'))
                   ON CONFLICT(checkpoint_key) DO UPDATE SET
                     integer_value = MAX(integer_value, excluded.integer_value),
                     updated_at = excluded.updated_at""",
                (f"telegram-contract:{session_id}", version),
            )
        return True
    except (OSError, sqlite3.Error):
        return False
    finally:
        if connection is not None:
            connection.close()


def gateway_binding(
    state_path: Path, chat_id: int, thread_id: int, *, agent_id: str
) -> Literal["active", "awaiting_topic", "denied"]:
    """One read snapshot. Agreement across the project permits waiting, never execution."""
    if chat_id >= 0 or thread_id <= 0 or not agent_id:
        return "denied"
    connection = None
    try:
        path = state_path.expanduser().resolve()
        if not path.is_file():
            return "denied"
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=0.2)
        row = connection.execute(
            """WITH project AS (
            SELECT MIN(project_id) AS id FROM topics WHERE chat_id=? HAVING COUNT(DISTINCT project_id)=1
        ) SELECT MIN(active_agent_id),MAX(active_agent_id),
            MAX(CASE WHEN chat_id=? AND thread_id=? THEN active_agent_id END)
            FROM topics JOIN project ON topics.project_id=project.id WHERE chat_id<0""",
            (chat_id, chat_id, thread_id),
        ).fetchone()
        if not row or row[0] != agent_id or row[1] != agent_id:
            return "denied"
        return "active" if row[2] == agent_id else "awaiting_topic"
    except (OSError, RuntimeError, sqlite3.Error):
        return "denied"
    finally:
        if connection is not None:
            connection.close()


def is_active_agent(state_path: Path, chat_id: int, thread_id: int, *, agent_id: str) -> bool:
    return gateway_binding(state_path, chat_id, thread_id, agent_id=agent_id) == "active"


def is_hub_chat(state_path: Path, chat_id: int) -> bool:
    """Whether Hub routes this group chat; an unreadable state counts as Hub's.

    Hermes uses this to keep out of bare commands and the command menu in Hub
    project groups (REQ-CMD-005). A missing state means no Hub is installed.
    """
    if chat_id >= 0:
        return False
    connection: sqlite3.Connection | None = None
    try:
        # Every file-system step stays inside the guard: an inaccessible path
        # must fail closed, and an exception here would let the update reach
        # Hermes' own handlers.
        path = state_path.expanduser().resolve()
        if not path.exists():
            return False
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=0.2)
        row = connection.execute(
            "SELECT 1 FROM topics WHERE chat_id = ? LIMIT 1", (chat_id,)
        ).fetchone()
        return row is not None
    except (OSError, RuntimeError, sqlite3.Error, StateError):
        return True
    finally:
        if connection is not None:
            connection.close()


def peek_pending_handoff(
    state_path: Path,
    chat_id: int,
    thread_id: int,
    *,
    target_agent_id: str,
) -> PendingHandoff | None:
    path = state_path.expanduser().resolve()
    if not path.is_file():
        return None
    connection: sqlite3.Connection | None = None
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=0.2)
        row = connection.execute(
            """SELECT h.handoff_id, h.source_agent_id, h.text
               FROM pending_handoffs h
               JOIN topics t ON t.topic_id = h.topic_id
               WHERE t.chat_id = ? AND t.thread_id = ? AND h.target_agent_id = ?""",
            (chat_id, thread_id, target_agent_id),
        ).fetchone()
        if row is None:
            return None
        return PendingHandoff(str(row[0]), str(row[1]), str(row[2]))
    except (OSError, sqlite3.Error, StateError):
        return None
    finally:
        if connection is not None:
            connection.close()


def consume_pending_handoff(state_path: Path, handoff_id: str) -> bool:
    path = state_path.expanduser().resolve()
    if not path.is_file() or not handoff_id:
        return False
    connection: sqlite3.Connection | None = None
    try:
        connection = sqlite3.connect(path, timeout=0.2)
        with connection:
            cursor = connection.execute(
                "DELETE FROM pending_handoffs WHERE handoff_id = ?", (handoff_id,)
            )
        return cursor.rowcount == 1
    except (OSError, sqlite3.Error, StateError):
        return False
    finally:
        if connection is not None:
            connection.close()


def peek_unseen_visible_context(
    state_path: Path,
    chat_id: int,
    thread_id: int,
    *,
    observer_agent_id: str,
) -> VisibleContext | None:
    path = state_path.expanduser().resolve()
    if not path.is_file() or not observer_agent_id:
        return None
    state: HubState | None = None
    try:
        state = HubState.open(path)
        topic = state.find_topic(chat_id, thread_id)
        if topic is None:
            return None
        text, last_turn_id = state.unseen_visible_context(topic.topic_id, observer_agent_id)
        if text is None or last_turn_id is None:
            return None
        return VisibleContext(text, last_turn_id)
    except (OSError, sqlite3.Error, StateError):
        return None
    finally:
        if state is not None:
            state.close()


def peek_unseen_forwarded_context(
    state_path: Path,
    chat_id: int,
    thread_id: int,
    *,
    observer_agent_id: str,
) -> VisibleContext | None:
    path = state_path.expanduser().resolve()
    if not path.is_file() or not observer_agent_id:
        return None
    state: HubState | None = None
    try:
        state = HubState.open(path)
        topic = state.find_topic(chat_id, thread_id)
        if topic is None:
            return None
        text, last_turn_id = state.unseen_forwarded_context(topic.topic_id, observer_agent_id)
        if text is None or last_turn_id is None:
            return None
        return VisibleContext(text, last_turn_id)
    except (OSError, sqlite3.Error, StateError):
        return None
    finally:
        if state is not None:
            state.close()


def read_visible_context_snapshot(
    state_path: Path,
    chat_id: int,
    thread_id: int,
    *,
    observer_agent_id: str,
    source_agent_id: str | None = None,
    limit: int = 8,
) -> str | None:
    """Read bounded topic history only for an explicit user-issued request."""
    path = state_path.expanduser().resolve()
    if not path.is_file() or not observer_agent_id or not 1 <= limit <= 20:
        return None
    state: HubState | None = None
    try:
        state = HubState.open(path)
        topic = state.find_topic(chat_id, thread_id)
        if topic is None:
            return None
        return state.visible_context_snapshot(
            topic.topic_id,
            observer_agent_id,
            source_agent_id=source_agent_id,
            limit=limit,
        )
    except (OSError, sqlite3.Error, StateError):
        return None
    finally:
        if state is not None:
            state.close()


def acknowledge_unseen_visible_context(
    state_path: Path,
    chat_id: int,
    thread_id: int,
    *,
    observer_agent_id: str,
) -> bool:
    visible = peek_unseen_visible_context(
        state_path,
        chat_id,
        thread_id,
        observer_agent_id=observer_agent_id,
    )
    if visible is None:
        return False
    state: HubState | None = None
    try:
        state = HubState.open(state_path)
        topic = state.find_topic(chat_id, thread_id)
        if topic is None:
            return False
        state.acknowledge_visible_context(topic.topic_id, observer_agent_id, visible.last_turn_id)
        return True
    except (OSError, sqlite3.Error, StateError):
        return False
    finally:
        if state is not None:
            state.close()


def acknowledge_visible_context_through(
    state_path: Path,
    chat_id: int,
    thread_id: int,
    *,
    observer_agent_id: str,
    last_turn_id: int,
) -> bool:
    """Advance a cursor only through the exact context already enqueued."""
    state: HubState | None = None
    try:
        state = HubState.open(state_path)
        topic = state.find_topic(chat_id, thread_id)
        if topic is None:
            return False
        state.acknowledge_visible_context(topic.topic_id, observer_agent_id, last_turn_id)
        return True
    except (OSError, sqlite3.Error, StateError):
        return False
    finally:
        if state is not None:
            state.close()


def record_external_turn(
    state_path: Path,
    *,
    chat_id: int,
    thread_id: int,
    agent_id: str,
    provider_session_id: str | None,
    model: str | None,
    provider: str,
    user_excerpt: str,
    response_excerpt: str,
) -> bool:
    """Persist a bounded visible turn for active or satellite agents."""
    path = state_path.expanduser().resolve()
    if not path.is_file() or not user_excerpt.strip() or not response_excerpt.strip():
        return False
    connection: sqlite3.Connection | None = None
    try:
        connection = sqlite3.connect(path, timeout=0.5)
        with connection:
            row = connection.execute(
                "SELECT topic_id FROM topics WHERE chat_id = ? AND thread_id = ?",
                (chat_id, thread_id),
            ).fetchone()
            if row is None:
                return False
            connection.execute(
                """INSERT INTO external_turn_excerpts
                   (topic_id, agent_id, provider_session_id, model, provider,
                    user_excerpt, response_excerpt, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now'))""",
                (
                    row[0],
                    agent_id,
                    (provider_session_id or "")[:200],
                    (model or "unknown")[:200],
                    provider[:200],
                    user_excerpt.strip()[:500],
                    response_excerpt.strip()[:500],
                ),
            )
            connection.execute(
                """DELETE FROM external_turn_excerpts
                   WHERE topic_id = ? AND agent_id = ? AND turn_id NOT IN (
                     SELECT turn_id FROM external_turn_excerpts
                     WHERE topic_id = ? AND agent_id = ?
                     ORDER BY turn_id DESC LIMIT 20
                   )""",
                (row[0], agent_id, row[0], agent_id),
            )
        return True
    except (OSError, sqlite3.Error):
        return False
    finally:
        if connection is not None:
            connection.close()
