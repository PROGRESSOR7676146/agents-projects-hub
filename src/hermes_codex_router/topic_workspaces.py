"""Create a dedicated linked checkout for a fresh, opted-in numeric topic."""

from __future__ import annotations

import os
import sqlite3
import subprocess
from pathlib import Path

from .hub_config import HubConfig
from .project_admin import registry_lock
from .project_resolution import ProjectResolutionError, resolve_project_context
from .registry import RegistryError, validate_execution_root
from .rotation_note import checked_summary, save_note
from .state import HubState, StateError, TopicRecord
from .state_values import _now
from .worktrees import (
    WorktreeError,
    lane_path,
    validate_worktree_execution_root,
)

WORKTREE_REFUSAL = (
    "Не удалось безопасно подготовить отдельную рабочую копию темы. "
    "Запрос не запущен. Проверьте привязку через /status."
)


def _managed(config: HubConfig, topic: TopicRecord) -> bool:
    return (
        topic.chat_id < 0
        and topic.thread_id > 1
        and topic.project_id in config.topic_worktree_projects
    )


def _existing_native(state: HubState, topic_id: int) -> bool:
    return (
        state._connection.execute(
            """SELECT 1 FROM agent_sessions WHERE topic_id=? AND status IN ('active','satellite')
           AND provider_session_id IS NOT NULL LIMIT 1""",
            (topic_id,),
        ).fetchone()
        is not None
    )


def _explicitly_archived(state: HubState, topic: TopicRecord) -> bool:
    # Archive is a local, idle-checked return to the project's shared checkout.
    # The old branch and unique lane name remain reserved even after cleanup.
    return (
        state._connection.execute(
            """SELECT 1 FROM worktree_lanes WHERE topic_id=? AND project_id=?
           AND lane_id='hub-topic-' || topic_id AND branch_name='hub/topic-' || topic_id
           AND worktree_path=? || '/.hub/topic-worktrees/' || lane_id AND status='archived'""",
            (topic.topic_id, topic.project_id, topic.execution_scope.removeprefix("root:")),
        ).fetchone()
        is not None
    )


def workspace_status(config: HubConfig, state: HubState, topic: TopicRecord) -> str:
    if topic.chat_id >= 0:
        return ""
    lane = state.active_lane_for_topic(topic.topic_id)
    if lane:
        from .topic_execution import resolve_topic_execution_root

        try:
            current = resolve_project_context(
                config, state, chat_id=topic.chat_id, expected_project_id=topic.project_id
            )
            resolve_topic_execution_root(state, current.registry, topic)
        except (RegistryError, ProjectResolutionError, StateError, KeyError):
            return "\nПривязка рабочей копии не подтверждена. Запуск заблокирован."
        return f"\nРабочая копия темы · {lane['branch_name']}"
    if topic.project_id not in config.topic_worktree_projects:
        return ""
    if topic.thread_id == 1:
        return "\nОсновная рабочая копия проекта"
    if _explicitly_archived(state, topic):
        return "\nОбщая копия · отдельная рабочая копия архивирована"
    if _existing_native(state, topic.topic_id):
        return "\nОбщая копия · сохранённые сессии привязаны к прежнему каталогу"
    return "\nОтдельная рабочая копия появится при первом запросе"


def _workspace_parent(root: Path) -> Path:
    # Some installations allow precisely the project directory. Never follow
    # a project-controlled symlink or add a gitlink to the outer repository.
    parent = root
    for part in (".hub", "topic-worktrees"):
        parent /= part
        parent.mkdir(mode=0o700, exist_ok=True)
        if parent.is_symlink() or parent.resolve(strict=True) != parent:
            raise WorktreeError("invalid topic worktree parent")
    ignore = parent / ".gitignore"
    if not os.path.lexists(ignore):
        with ignore.open("x", encoding="utf-8") as stream:
            stream.write("*\n")
    if ignore.is_symlink() or not ignore.is_file():
        raise WorktreeError("invalid worktree exclusion")
    return parent


def _preflight(
    state: HubState, topic: TopicRecord, lane_id: str, expected_session_id: str | None
) -> None:
    live = state.get_topic(topic.topic_id)
    if (live.chat_id, live.thread_id, live.project_id, live.execution_scope) != (
        topic.chat_id,
        topic.thread_id,
        topic.project_id,
        topic.execution_scope,
    ):
        raise StateError("topic binding changed")
    state._lane_state.require_new_topic_lane(
        topic.topic_id, lane_id, rotate=expected_session_id is not None
    )
    if expected_session_id is not None:
        current = state.active_session(topic.topic_id)
        if (
            not current
            or current.session_id != expected_session_id
            or current.agent_id != live.active_agent_id
        ):
            raise StateError("active session changed")
        state._sessions_state._require_no_closeout(topic.topic_id)


def _create(
    config: HubConfig,
    state: HubState,
    topic: TopicRecord,
    *,
    expected_session_id: str | None = None,
    summary: str | None = None,
) -> None:
    current = resolve_project_context(
        config, state, chat_id=topic.chat_id, expected_project_id=topic.project_id
    )
    project = current.project
    root = validate_execution_root(current.registry, project)
    if topic.execution_scope != f"root:{root}":
        # Historical archives could leave a topic pointing at their old scope.
        # Only an explicit local rotation may retire this exact recorded link.
        if (
            not expected_session_id
            or not state._connection.execute(
                """SELECT 1 FROM worktree_lanes WHERE topic_id=? AND project_id=?
               AND status='archived' AND 'root:' || worktree_path=?""",
                (topic.topic_id, topic.project_id, topic.execution_scope),
            ).fetchone()
        ):
            raise WorktreeError("topic scope changed")
    lane_id = f"hub-topic-{topic.topic_id}"
    branch = f"hub/topic-{topic.topic_id}"
    path = lane_path(project, lane_id)
    with state._immediate_transaction():
        _preflight(state, topic, lane_id, expected_session_id)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"

    def git(*args: str) -> str:
        return subprocess.run(
            ("git", "-C", str(root), "-c", "core.hooksPath=/dev/null", *args),
            check=True,
            env=env,
            timeout=15,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
        ).stdout.strip()

    if git("ls-files", "--", ".hub/topic-worktrees"):
        raise WorktreeError("tracked topic directory")
    head = git("rev-parse", "--verify", "HEAD^{commit}")
    if _workspace_parent(root) != path.parent or os.path.lexists(path):
        raise WorktreeError("topic worktree path occupied")
    git("check-ignore", "-q", "--", str(path))
    git("worktree", "add", "-b", branch, str(path), head)
    validate_worktree_execution_root(
        current.registry, project, lane_id, path, expected_branch=branch
    )
    # No SQLite lock spans Git operations. Recheck idleness and the exact
    # numeric binding at commit. Never delete or adopt an orphan on failure.
    with state._immediate_transaction():
        _preflight(state, topic, lane_id, expected_session_id)
        if expected_session_id is not None:
            successor = state._sessions_state.rotate_active_session_in_transaction(
                topic.topic_id, expected_session_id=expected_session_id
            )
            if summary is not None:
                if state._state_path is None:
                    raise StateError("rotation summary requires persistent state")
                save_note(state._state_path, topic, successor, summary)
            state._connection.execute(
                """UPDATE agent_sessions SET status='archived',updated_at=?
                   WHERE topic_id=? AND status='satellite'""",
                (_now(), topic.topic_id),
            )
        state._lane_state.register_in_transaction(
            lane_id=lane_id,
            project_id=topic.project_id,
            worktree_path=str(path),
            branch_name=branch,
            topic_id=topic.topic_id,
            now=_now(),
        )


def isolate_topic(
    config: HubConfig,
    state: HubState,
    topic: TopicRecord,
    *,
    expected_session_id: str,
    summary: str | None = None,
) -> None:
    """Local explicit transition. Never resume a provider thread under another cwd."""
    if not _managed(config, topic) or not expected_session_id:
        raise StateError(
            "isolation requires an opted-in secondary topic and an exact active session"
        )
    if summary is not None:
        summary = checked_summary(summary)
    try:
        with registry_lock(config.registry_path):
            _create(config, state, topic, expected_session_id=expected_session_id, summary=summary)
    except (sqlite3.IntegrityError, subprocess.SubprocessError) as exc:
        raise WorktreeError("topic worktree creation failed; inspect before retrying") from exc


def prepare_topic_workspace(
    config: HubConfig, state: HubState, topic: TopicRecord, sender: int
) -> bool:
    if not _managed(config, topic) or state.active_lane_for_topic(topic.topic_id):
        return True
    # Existing threads, including temporarily deselected providers, keep their
    # original cwd. New work in that shared root still serializes.
    if _existing_native(state, topic.topic_id) or _explicitly_archived(state, topic):
        return True
    if sender not in config.owner_user_ids:
        return False
    try:
        with registry_lock(config.registry_path):
            current = state.find_topic(topic.chat_id, topic.thread_id)
            if (
                not current
                or current.topic_id != topic.topic_id
                or current.project_id != topic.project_id
            ):
                return False
            if not state.active_lane_for_topic(topic.topic_id):
                _create(config, state, current)
            return True
    except (
        OSError,
        RegistryError,
        ProjectResolutionError,
        WorktreeError,
        StateError,
        sqlite3.IntegrityError,
        subprocess.SubprocessError,
    ):
        return False
