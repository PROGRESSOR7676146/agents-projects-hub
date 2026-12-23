"""Shared predicate for scheduling and explaining a queued topic's wait."""

from __future__ import annotations

from .personal_chats import PERSONAL_BASE


def _independent_root(topic: str) -> str:
    # General owns the registered root. Only a complete, dedicated lane record
    # admits a sibling. An arbitrary execution_scope is never a parallel grant.
    return f"""({topic}.execution_scope GLOB 'root:/*' AND (
        ({topic}.thread_id=1 AND NOT EXISTS (
            SELECT 1 FROM worktree_lanes l WHERE l.topic_id={topic}.topic_id AND l.status='active'))
        OR ({topic}.thread_id>1 AND EXISTS (
            SELECT 1 FROM worktree_lanes l
            WHERE l.topic_id={topic}.topic_id AND l.project_id={topic}.project_id
              AND l.status='active' AND l.lane_id='hub-topic-' || {topic}.topic_id
              AND l.worktree_path GLOB '*/.hub/topic-worktrees/' || l.lane_id
              AND l.branch_name='hub/topic-' || {topic}.topic_id
              AND {topic}.execution_scope='root:' || l.worktree_path))))"""


def _direct_and_worktree(direct: str, topic: str) -> str:
    # The project DM has no group chat ID. Match the exact managed child of
    # its primary checkout. Both endpoints still need _independent_root proof.
    return f"""(
        {direct}.chat_id > 0 AND {direct}.chat_id < {PERSONAL_BASE}
        AND {direct}.thread_id=1
        AND {topic}.chat_id < 0 AND {topic}.thread_id > 1
        AND {topic}.execution_scope =
            {direct}.execution_scope || '/.hub/topic-worktrees/hub-topic-' || {topic}.topic_id
    )"""


def execution_conflict(active: str, candidate: str, job: str) -> str:
    """SQL aliases are constants. Unknown outcomes retain project-wide exclusion."""
    return f"""(
        COALESCE({active}.execution_scope, 'project:' || {active}.project_id) =
        COALESCE({candidate}.execution_scope, 'project:' || {candidate}.project_id)
        OR ({active}.project_id={candidate}.project_id AND NOT COALESCE((
            {job}.status IN ('executing','leased')
            AND (({active}.chat_id={candidate}.chat_id AND {active}.chat_id<0)
                 OR {_direct_and_worktree(active, candidate)}
                 OR {_direct_and_worktree(candidate, active)})
            AND {active}.topic_id!={candidate}.topic_id
            AND {_independent_root(active)} AND {_independent_root(candidate)}
        ),0))
    )"""
