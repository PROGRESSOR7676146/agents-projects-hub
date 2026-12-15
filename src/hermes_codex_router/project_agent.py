"""One group recipient per project; existing topic session rows own the choice."""

from __future__ import annotations

import sqlite3
from typing import Any

from .custom_choice_wait import pending_card
from .state_errors import StateError
from .state_handoff import clear_model_handoff
from .state_values import _now

CONFLICT = "В темах проекта разные исполнители. Выберите одного через /agent."
BUSY = "В другой теме проекта есть работа, ожидание ответа или локальная сессия. Завершите её перед сменой агента."


def project_agent(db: sqlite3.Connection, project_id: str) -> str | None:
    rows = db.execute(
        """SELECT DISTINCT active_agent_id FROM topics
        WHERE project_id=? AND chat_id<0 AND active_agent_id IS NOT NULL LIMIT 2""",
        (project_id,),
    ).fetchall()
    if len(rows) > 1:
        raise StateError(CONFLICT)
    return str(rows[0][0]) if rows else None


def select_project(sessions: Any, topic_id: int, agent_id: str, model: str, effort: str) -> None:
    """Join the caller's write transaction. Never move queued jobs or copy histories."""
    db = sessions._connection
    if not db.in_transaction:
        raise StateError("project selection requires the session transaction")
    topic = sessions._get_topic(topic_id)
    if topic.chat_id > 0:
        return
    siblings = db.execute(
        """SELECT topic_id,chat_id,thread_id,active_agent_id FROM topics
        WHERE project_id=? AND chat_id<0 AND topic_id!=?""",
        (topic.project_id, topic_id),
    ).fetchall()
    if topic.active_agent_id in (None, agent_id) and all(
        r[3] in (None, agent_id) for r in siblings
    ):
        return
    if db.execute(
        """SELECT 1 FROM runtime_checkpoints c JOIN provider_jobs j
        ON c.checkpoint_key='handoff-close:'||j.job_id JOIN topics t ON t.topic_id=j.topic_id
        WHERE t.project_id=? AND t.chat_id<0 LIMIT 1""",
        (topic.project_id,),
    ).fetchone():
        raise StateError("Завершите ранее принятую передачу перед сменой исполнителя.")
    for peer, chat, thread, old in siblings:
        if (
            sessions._topic_has_running_dispatch(peer)
            or sessions._topic_has_pending_provider_job(peer)
            or pending_card(sessions, chat, thread) is not None
            or db.execute(
                "SELECT 1 FROM agent_sessions WHERE topic_id=? AND status!='archived' AND writer_mode!='telegram'",
                (peer,),
            ).fetchone()
        ):
            raise StateError(BUSY)
        if old in (None, agent_id):
            continue
        current = sessions.active_session(peer)
        if current is None:
            raise StateError(CONFLICT)
        sessions._require_control_snapshot(peer, current.session_id)
        clear_model_handoff(db, peer)
        sessions._select_session(peer, agent_id, model, effort, control_only=True)


class RecipientChanged(StateError):
    """A message must not follow a selection changed during admission."""


def require_recipient(db: sqlite3.Connection, topic_id: int, agent: str, session: str) -> None:
    """Check the live group recipient under the same lock as the write."""
    row = db.execute(
        """SELECT t.project_id FROM topics t JOIN agent_sessions s USING(topic_id)
        WHERE t.topic_id=? AND s.session_id=? AND s.status='active' AND t.active_agent_id=?
         AND s.agent_id=t.active_agent_id""",
        (topic_id, session, agent),
    ).fetchone()
    if not row or project_agent(db, row[0]) != agent:
        raise RecipientChanged("Исполнитель изменился. Проверьте /status.")


def require_dispatch_slot(state: Any, topic_id: int, agent: str) -> None:
    """Inline dispatch participates in the same exclusion as a worker lease."""
    from .codex_control_predicates import control_owner_for_topic
    from .root_blockers import persistent_root_blocker

    if control_owner_for_topic(state._connection, topic_id) is not None:
        raise StateError("native control operation has not confirmed quiescence")

    db = state._connection
    topic = state.get_topic(topic_id)
    if topic.chat_id < 0 and project_agent(db, topic.project_id) not in (None, agent):
        raise StateError(CONFLICT)
    if (
        persistent_root_blocker(db, topic_id=topic_id)
        or db.execute(
            """SELECT 1 FROM topics t WHERE (t.project_id=? OR t.execution_scope=?) AND (
          EXISTS(SELECT 1 FROM turn_dispatches d WHERE d.topic_id=t.topic_id AND d.status='running')
          OR EXISTS(SELECT 1 FROM provider_jobs j WHERE j.topic_id=t.topic_id AND (j.status='executing' OR (j.status='leased' AND j.lease_expires_at>?)))
        ) LIMIT 1""",
            (topic.project_id, topic.execution_scope, _now()),
        ).fetchone()
    ):
        raise StateError("Project or execution root is busy; inspect /status")
