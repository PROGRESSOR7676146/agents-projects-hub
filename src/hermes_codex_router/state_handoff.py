"""Model-selection provenance for a delivered session handoff."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .state_sessions import SessionRecord


@dataclass(frozen=True, slots=True)
class HandoffAdmission:
    source_session_id: str
    source_sequence: int
    # The delivered source job. Without it every later job counts as later input.
    source_job_id: str | None = None
    destination: tuple[str, str, str] | None = None


def _prefix(topic_id: int) -> str:
    return f"handoff-model:{topic_id}:"


def clear_model_handoff(db: sqlite3.Connection, topic_id: int) -> None:
    db.execute(
        "DELETE FROM runtime_checkpoints WHERE checkpoint_key GLOB ?",
        (_prefix(topic_id) + "*",),
    )


def model_handoff_source_generation(db: sqlite3.Connection, target: SessionRecord) -> int | None:
    if target.agent_id != "codex" or target.provider_session_id is not None:
        return None
    row = db.execute(
        """SELECT checkpoint.integer_value FROM runtime_checkpoints AS checkpoint
           JOIN agent_sessions AS session ON session.session_id = ?
           WHERE checkpoint.checkpoint_key = ? AND session.updated_at = checkpoint.updated_at
             AND NOT EXISTS (
                 SELECT 1 FROM provider_jobs WHERE topic_id = ? AND session_id = ?
             )""",
        (
            target.session_id,
            _prefix(target.topic_id) + target.session_id,
            target.topic_id,
            target.session_id,
        ),
    ).fetchone()
    return None if row is None else int(row[0])


def remember_model_handoff(
    db: sqlite3.Connection, target: SessionRecord, source_generation: int
) -> None:
    """Keep one origin per topic, including across successive empty model changes."""
    clear_model_handoff(db, target.topic_id)
    # Older runtimes do not clear the checkpoint on provider switches, but do
    # update the session row. The original row timestamp makes that fail closed.
    db.execute(
        """INSERT INTO runtime_checkpoints(checkpoint_key, integer_value, updated_at)
           SELECT ?, ?, updated_at FROM agent_sessions WHERE session_id = ?""",
        (_prefix(target.topic_id) + target.session_id, source_generation, target.session_id),
    )


def is_model_handoff_successor(
    db: sqlite3.Connection, source: SessionRecord, target: SessionRecord
) -> bool:
    return (
        source.topic_id == target.topic_id
        and source.agent_id == "codex"
        and source.status == "archived"
        and target.status == "active"
        and model_handoff_source_generation(db, target) == source.generation
    )


# Input that the source turn itself took in (a Codex steer or a Claude stream
# follow-up) has a higher topic sequence but belongs to that turn's answer, so
# it is not later input. Every part must hold, from durable state and without
# comparing clocks: the later job is completed, has no answer of its own and
# shares the source job's topic, session and generation; the source job has a
# saved result; and the job was absorbed into exactly the source job:
# - Codex: the absorption names the provider turn recorded for the source job,
#   the very turn that produced the result. An absorption is written only
#   while its parent executes, and a result commit leaves the executing state in
#   the same transaction, so a steer cannot be absorbed after the result.
# - Claude: the parent's completion was validated and the follow-up's terminal
#   receipt lies inside the parent's terminal count. A follow-up is completed
#   only inside the parent's result transaction, after that validation.
# Anything unknown (NULL) counts as later input.
_ABSORBED_INTO_SOURCE = """
    (:source IS NOT NULL AND later.status = 'completed'
     AND NOT EXISTS (SELECT 1 FROM provider_job_results own WHERE own.job_id = later.job_id)
     AND EXISTS (
        SELECT 1 FROM provider_jobs source
        JOIN provider_job_results result ON result.job_id = source.job_id
        WHERE source.job_id = :source AND source.topic_sequence = :sequence
          AND source.topic_id = later.topic_id AND source.session_id = later.session_id
          AND source.session_generation = later.session_generation
          AND (EXISTS (
                SELECT 1 FROM provider_job_absorptions absorption
                JOIN provider_execution_checkpoints turn ON turn.job_id = source.job_id
                WHERE absorption.child_job_id = later.job_id
                  AND absorption.parent_job_id = source.job_id
                  AND turn.provider_turn_id IS NOT NULL
                  AND turn.provider_turn_id = absorption.provider_turn_id)
               {claude})))"""
_CLAUDE_ABSORBED = """
               OR EXISTS (
                SELECT 1 FROM claude_input_children child
                JOIN claude_input_runs run ON run.parent_job_id = child.parent_job_id
                WHERE child.child_job_id = later.job_id AND child.parent_job_id = source.job_id
                  AND run.completion_validated = 1 AND child.receipt_terminal IS NOT NULL
                  AND child.receipt_terminal <= run.terminal_count)"""


def has_later_handoff_input(
    db: sqlite3.Connection,
    topic_id: int,
    handoff: HandoffAdmission,
    *,
    whole_topic: bool = False,
    except_job: str | None = None,
) -> bool:
    claude_tables = (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='claude_input_children'"
        ).fetchone()
        is not None
    )
    absorbed = _ABSORBED_INTO_SOURCE.format(claude=_CLAUDE_ABSORBED if claude_tables else "")
    row = db.execute(
        f"""SELECT 1 FROM provider_jobs later
            WHERE later.topic_id = :topic AND (:whole_topic OR later.session_id = :session)
              AND later.job_id IS NOT :except_job
              AND later.topic_sequence > :sequence
              AND COALESCE({absorbed}, 0) = 0 LIMIT 1""",
        {
            "topic": topic_id,
            "session": handoff.source_session_id,
            "whole_topic": whole_topic,
            "except_job": except_job,
            "sequence": handoff.source_sequence,
            "source": handoff.source_job_id,
        },
    ).fetchone()
    return row is not None
