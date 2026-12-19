"""Execution-time resolution of a topic's only authorized working root."""

from __future__ import annotations

from pathlib import Path

from .registry import ExecutionRootError, ProjectRegistry, validate_execution_root
from .state import HubState, TopicRecord
from .worktrees import is_topic_lane, lane_path, validate_worktree_execution_root


def require_inline_topic(state: HubState, topic: TopicRecord) -> None:
    """Legacy inline consumers cannot execute a retained worktree binding."""
    if state.active_lane_for_topic(topic.topic_id) is not None:
        raise ExecutionRootError()


def resolve_topic_execution_root(
    state: HubState, registry: ProjectRegistry, topic: TopicRecord
) -> Path:
    """Return the validated base root or the topic's explicit bound lane root.

    A topic scope is durable ownership evidence, not filesystem authorization.
    The registry and (for a lane) the persisted binding still have to prove the
    path immediately before provider, staging, recovery, or local-resume use.
    """
    project = registry.require_project(topic.project_id)
    base_root = validate_execution_root(registry, project)
    lane = state.active_lane_for_topic(topic.topic_id)
    if lane is None:
        if topic.execution_scope not in {
            f"root:{base_root}",
            f"project:{project.project_id}",
        }:
            raise ExecutionRootError()
        return base_root
    lane_topic_id = lane["topic_id"]
    if (
        str(lane["project_id"]) != project.project_id
        or not isinstance(lane_topic_id, int)
        or lane_topic_id != topic.topic_id
    ):
        raise ExecutionRootError()
    lane_id = str(lane["lane_id"])
    managed = is_topic_lane(lane_id) and str(lane["worktree_path"]) == str(
        lane_path(project, lane_id)
    )
    if managed and (
        lane["lane_id"] != f"hub-topic-{topic.topic_id}"
        or lane["branch_name"] != f"hub/topic-{topic.topic_id}"
        or topic.chat_id >= 0
        or topic.thread_id == 1
    ):
        raise ExecutionRootError()
    lane_root = validate_worktree_execution_root(
        registry,
        project,
        str(lane["lane_id"]),
        Path(str(lane["worktree_path"])),
        expected_branch=str(lane["branch_name"]) if managed else None,
    )
    if topic.execution_scope != f"root:{lane_root}":
        raise ExecutionRootError()
    return lane_root
