"""Read the saved Claude usage summary of a session's latest finished turn."""

from __future__ import annotations

from .claude_usage import last_context_tokens, usage_from_metadata
from .state import HubState

_IN_FLIGHT = ("queued", "leased", "executing", "retry_wait")


class ClaudeUsageStatus:
    def __init__(self, state: HubState) -> None:
        self.connection = state._connection

    def last_context(self, session_id: str) -> int | None:
        return last_context_tokens(self.last_usage(session_id))

    def last_usage(self, session_id: str) -> dict[str, object] | None:
        """Read the latest finished turn, including a jointly settled correction.

        A failed, stopped or uncertain latest turn may have changed the context
        without reporting it, so an older successful snapshot is not reused.
        """
        row = self.connection.execute(
            f"""SELECT jobs.status, results.safe_metadata_json
                FROM provider_jobs jobs
                LEFT JOIN claude_input_children child ON child.child_job_id = jobs.job_id
                LEFT JOIN provider_jobs turn
                  ON turn.job_id = COALESCE(child.parent_job_id, jobs.job_id)
                 AND turn.session_id = jobs.session_id AND turn.topic_id = jobs.topic_id
                 AND turn.session_generation = jobs.session_generation
                 AND turn.agent_id = jobs.agent_id AND turn.status IN ('result_ready','completed')
                LEFT JOIN provider_job_results results ON results.job_id = turn.job_id
                WHERE jobs.topic_id = (
                        SELECT topic_id FROM agent_sessions WHERE session_id = ? AND writer_mode='telegram'
                      )
                  AND jobs.session_id = ?
                  AND jobs.topic_sequence > COALESCE((
                        SELECT integer_value FROM runtime_checkpoints
                        WHERE checkpoint_key = 'claude-local-through:' || ?
                      ), 0)
                  AND jobs.status NOT IN ({",".join("?" for _ in _IN_FLIGHT)})
                ORDER BY jobs.topic_sequence DESC LIMIT 1""",
            (session_id, session_id, session_id, *_IN_FLIGHT),
        ).fetchone()
        if row is None or row["status"] not in {"result_ready", "completed"}:
            return None
        return usage_from_metadata(row["safe_metadata_json"])


__all__ = ["ClaudeUsageStatus"]
