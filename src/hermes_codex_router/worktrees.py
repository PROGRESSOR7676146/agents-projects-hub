from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from .models import Project

if TYPE_CHECKING:
    from .models import ProjectRegistry

LANE_ID = re.compile(r"^[a-z][a-z0-9-]{0,47}$")
Run = Callable[..., subprocess.CompletedProcess[str]]


class WorktreeError(RuntimeError):
    pass


def is_topic_lane(lane_id: str) -> bool:
    return bool(re.fullmatch(r"hub-topic-[1-9][0-9]*", lane_id))


def lane_path(project: Project, lane_id: str) -> Path:
    if not LANE_ID.fullmatch(lane_id):
        raise WorktreeError("invalid lane id")
    if is_topic_lane(lane_id):
        return project.root / ".hub" / "topic-worktrees" / lane_id
    return project.root.parent / f"{project.root.name}-{lane_id}"


def recorded_lane_path(project: Project, lane_id: str, recorded: Path) -> Path:
    # An older manual sibling could already have the now-reserved name.
    # Only the original exact derived sibling is grandfathered.
    expected = lane_path(project, lane_id)
    sibling = project.root.parent / f"{project.root.name}-{lane_id}"
    return sibling if recorded.absolute() == sibling else expected


def create_worktree(
    project: Project,
    lane_id: str,
    *,
    branch_name: str | None = None,
    run: Run = subprocess.run,
) -> tuple[Path, str]:
    path = lane_path(project, lane_id)
    if path.parent != project.root.parent:
        raise WorktreeError("reserved topic lane id")
    branch = branch_name or f"lane/{lane_id}"
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,127}", branch) or ".." in branch:
        raise WorktreeError("invalid branch name")
    if path.exists():
        raise WorktreeError(f"worktree path already exists: {path}")
    run(
        ("git", "-C", str(project.root), "worktree", "add", "-b", branch, str(path)),
        check=True,
        capture_output=True,
        text=True,
    )
    return path.resolve(strict=True), branch


def validate_worktree_execution_root(
    registry: ProjectRegistry,
    project: Project,
    lane_id: str,
    recorded_path: Path,
    *,
    run: Run = subprocess.run,
    expected_branch: str | None = None,
) -> Path:
    """Revalidate an explicitly registered linked worktree before execution."""
    from .registry import ExecutionRootError, validate_execution_root

    try:
        base_root = validate_execution_root(registry, project)
        expected_absolute = recorded_lane_path(project, lane_id, recorded_path).absolute()
        recorded_absolute = recorded_path.expanduser().absolute()
        if recorded_absolute != expected_absolute or recorded_absolute.is_symlink():
            raise ExecutionRootError()
        lane_root = recorded_absolute.resolve(strict=True)
        if lane_root != expected_absolute or not lane_root.is_dir():
            raise ExecutionRootError()
        if not any(
            allowed.resolve(strict=True) == allowed
            and lane_root.is_relative_to(allowed)
            and allowed.is_dir()
            for allowed in registry.allowed_roots
        ):
            raise ExecutionRootError()
        clean_env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        listed = run(
            ("git", "-C", str(base_root), "worktree", "list", "--porcelain"),
            env=clean_env,
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
        # An unrelated worktree may be outside this process's mount namespace
        # (for example a host /tmp path hidden by systemd PrivateTmp).  Only the
        # exact, already-canonical target needs to be visible here.
        registered = {
            Path(line.removeprefix("worktree ")).expanduser().absolute()
            for line in listed.stdout.splitlines()
            if line.startswith("worktree ")
        }
        if lane_root not in registered:
            raise ExecutionRootError()
        top = run(
            ("git", "-C", str(lane_root), "rev-parse", "--show-toplevel"),
            env=clean_env,
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if Path(top.stdout.strip()).resolve(strict=True) != lane_root:
            raise ExecutionRootError()
        if expected_branch is not None:

            def git(directory: Path, *args: str) -> str:
                return run(
                    ("git", "-C", str(directory), *args),
                    env=clean_env,
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=5,
                ).stdout.rstrip("\n")

            common = Path(
                git(base_root, "rev-parse", "--path-format=absolute", "--git-common-dir")
            ).resolve(strict=True)
            linked = Path(git(lane_root, "rev-parse", "--absolute-git-dir"))
            pointer = lane_root / ".git"
            if (
                linked.parent != common / "worktrees"
                or linked.resolve(strict=True) != linked
                or pointer.is_symlink()
                or not pointer.is_file()
                or (linked / (linked / "gitdir").read_text().rstrip("\n")).resolve(strict=True)
                != pointer
                or Path(
                    git(lane_root, "rev-parse", "--path-format=absolute", "--git-common-dir")
                ).resolve(strict=True)
                != common
                or git(lane_root, "symbolic-ref", "HEAD") != "refs/heads/" + expected_branch
            ):
                raise ExecutionRootError()
        return lane_root
    except ExecutionRootError:
        raise
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        raise ExecutionRootError() from None


def cleanup_worktree(
    project: Project,
    lane_id: str,
    *,
    recorded_path: Path,
    run: Run = subprocess.run,
) -> None:
    expected_path = recorded_lane_path(project, lane_id, recorded_path).absolute()
    recorded_absolute = recorded_path.expanduser().absolute()
    if recorded_absolute != expected_path:
        raise WorktreeError("recorded worktree path does not match the derived lane path")
    if recorded_absolute.is_symlink():
        raise WorktreeError("refusing to clean up a symlinked worktree path")
    expected = expected_path.resolve(strict=True)
    actual = recorded_path.expanduser().resolve(strict=True)
    if actual != expected or expected != expected_path:
        raise WorktreeError("recorded worktree path does not match the derived lane path")
    root = project.root.expanduser().resolve(strict=True)
    listed = run(
        ("git", "-C", str(root), "worktree", "list", "--porcelain"),
        check=True,
        capture_output=True,
        text=True,
    )
    registered = {
        Path(line.removeprefix("worktree ")).absolute()
        for line in listed.stdout.splitlines()
        if line.startswith("worktree ")
    }
    if expected_path not in registered:
        raise WorktreeError("derived lane path is not a registered Git worktree")
    run(
        ("git", "-C", str(root), "worktree", "remove", str(actual)),
        check=True,
        capture_output=True,
        text=True,
    )
    run(
        ("git", "-C", str(root), "worktree", "prune"),
        check=True,
        capture_output=True,
        text=True,
    )
