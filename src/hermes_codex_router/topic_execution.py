"""Execution-time resolution of a topic's only authorized working root."""

from __future__ import annotations

from pathlib import Path

from .hub_config import HubConfig
from .personal_chats import PERSONAL_BASE, for_chat
from .registry import ExecutionRootError, ProjectRegistry, validate_execution_root
from .state import HubState, SessionRecord, TopicRecord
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


def resolve_local_execution_root(
    config: HubConfig, state: HubState, session: SessionRecord
) -> Path:
    """Check the current folder and bot again when the native CLI actually starts."""
    from .project_resolution import ProjectResolutionError, resolve_project_context
    from .registry import load_registry

    topic = state.get_topic(session.topic_id)
    if topic.chat_id >= PERSONAL_BASE:
        personal = for_chat(config, topic.chat_id)
        if personal is None or personal.agent_id != session.agent_id:
            raise ProjectResolutionError("project_binding_mismatch")
        registry = resolve_project_context(
            config, state, chat_id=topic.chat_id, expected_project_id=topic.project_id
        ).registry
    else:
        registry = load_registry(config.registry_path)
    return resolve_topic_execution_root(state, registry, topic)
