"""Topic recipient checks and the shared project/root dispatch guard."""

from __future__ import annotations

import sqlite3
from typing import Any

from .state_errors import StateError
from .state_values import _now


class RecipientChanged(StateError):
    """A message must not follow a selection changed during admission."""


def require_recipient(db: sqlite3.Connection, topic_id: int, agent: str, session: str) -> None:
    """Check the live group recipient under the same lock as the write."""
    row = db.execute(
        """SELECT 1 FROM topics t JOIN agent_sessions s USING(topic_id)
        WHERE t.topic_id=? AND s.session_id=? AND s.status='active' AND t.active_agent_id=?
         AND s.agent_id=t.active_agent_id""",
        (topic_id, session, agent),
    ).fetchone()
    if not row:
        raise RecipientChanged("Исполнитель изменился. Проверьте /status.")


def connected_instead(db: sqlite3.Connection, topic_id: int, session_id: str | None) -> bool:
    """Whether the topic now belongs to a completed /connect instead of this session."""
    row = db.execute(
        """SELECT 1 FROM agent_sessions s JOIN session_connect_workflows w
             ON w.result_session_id=s.session_id AND w.stage='completed'
           WHERE s.topic_id=? AND s.status='active' AND s.session_id IS NOT ?""",
        (topic_id, session_id),
    ).fetchone()
    return row is not None


def require_dispatch_slot(state: Any, topic_id: int, agent: str) -> None:
    """Inline dispatch participates in the same exclusion as a worker lease."""
    from .codex_control_predicates import control_owner_for_topic
    from .root_blockers import persistent_root_blocker

    if control_owner_for_topic(state._connection, topic_id) is not None:
        raise StateError("native control operation has not confirmed quiescence")

    db = state._connection
    topic = state.get_topic(topic_id)
    if topic.chat_id < 0 and topic.active_agent_id not in (None, agent):
        raise RecipientChanged("Исполнитель изменился. Проверьте /status.")
    if (
        persistent_root_blocker(db, topic_id=topic_id, inline=True)
        or db.execute(
            """SELECT 1 FROM topics t WHERE (t.project_id=? OR t.execution_scope=?) AND (
          EXISTS(SELECT 1 FROM turn_dispatches d WHERE d.topic_id=t.topic_id AND d.status='running')
          OR EXISTS(SELECT 1 FROM provider_jobs j WHERE j.topic_id=t.topic_id AND (j.status='executing' OR (j.status='leased' AND j.lease_expires_at>?)))
        ) LIMIT 1""",
            (topic.project_id, topic.execution_scope, _now()),
        ).fetchone()
    ):
        raise StateError("Project or execution root is busy; inspect /status")
