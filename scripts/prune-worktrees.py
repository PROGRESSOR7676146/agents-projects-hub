#!/usr/bin/env python3
"""Keep linked Git worktrees from piling up (ADR 0119).

``status`` only reads. ``apply`` removes what the upkeep rules allow:

- a clean worktree whose head is merged into the base and that has been idle
  for at least a day;
- any other worktree idle for at least seven days, after its uncommitted,
  untracked and non-rebuildable ignored files are archived and verified, and
  its head commit is kept reachable by its branch or an archive ref.

It never touches the primary checkout, a locked worktree, a Hub lane path, a
worktree a process is using, or one with a Git operation in progress.
``warn`` prints one line when the number of linked worktrees exceeds the
threshold; the commit gate calls it.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterator

DAY = 86400
DEFAULT_BASE = "origin/main"
DEFAULT_STALE_DAYS = 7
DEFAULT_GRACE_HOURS = 24
DEFAULT_THRESHOLD = 10
DEFAULT_MAX_ARCHIVE_MB = 200
REF_PREFIX = "refs/archive/worktrees"
LANE_ID = re.compile(r"^[a-z][a-z0-9-]{0,47}$")  # hermes_codex_router.worktrees.LANE_ID
REBUILDABLE = frozenset(
    {
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
        ".eggs",
        "build",
        "dist",
    }
)
OPERATION_MARKERS = (
    "rebase-merge",
    "rebase-apply",
    "MERGE_HEAD",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "BISECT_LOG",
)
MAX_STAT_ENTRIES = 20000


class PruneError(RuntimeError):
    pass


def default_archive_dir() -> Path:
    cache = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(cache) / "agents-projects-hub-ops" / "worktree-archive"


def git_env() -> dict[str, str]:
    # A hook exports GIT_DIR and GIT_INDEX_FILE for its own worktree; every
    # command here names its worktree explicitly instead. Optional locks off:
    # reading status must not refresh an index and make the worktree look used.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    return env


def git(cwd: Path, *args: str, check: bool = True, env: dict[str, str] | None = None) -> str:
    completed = subprocess.run(
        ("git", "-C", str(cwd), *args),
        capture_output=True,
        text=True,
        env=env or git_env(),
        check=False,
    )
    if check and completed.returncode != 0:
        raise PruneError(f"git {' '.join(args)} failed in {cwd}: {completed.stderr.strip()}")
    return completed.stdout


def git_ok(cwd: Path, *args: str) -> bool:
    return (
        subprocess.run(
            ("git", "-C", str(cwd), *args), capture_output=True, env=git_env(), check=False
        ).returncode
        == 0
    )


@dataclass
class Entry:
    path: str
    head: str
    branch: str = ""
    locked: str | None = None
    exists: bool = True


def list_worktrees(repo: Path) -> tuple[Path, list[Entry]]:
    out = git(repo, "worktree", "list", "--porcelain")
    blocks = [block for block in out.strip().split("\n\n") if block]
    entries: list[Entry] = []
    for block in blocks:
        fields: dict[str, str | None] = {}
        for line in block.splitlines():
            key, _, value = line.partition(" ")
            fields[key] = value if value or key != "locked" else ""
        path = fields.get("worktree") or ""
        entries.append(
            Entry(
                path=path,
                head=fields.get("HEAD") or "",
                branch=(fields.get("branch") or "").removeprefix("refs/heads/"),
                locked=fields.get("locked"),
                exists=Path(path).is_dir(),
            )
        )
    if not entries:
        raise PruneError("git worktree list returned nothing")
    primary = entries[0]
    return Path(primary.path), entries[1:]


def is_lane_path(primary: Path, path: Path) -> bool:
    """The Hub creates a lane at ``<root>-<lane id>`` next to the project root."""
    prefix = primary.name + "-"
    return (
        path.parent == primary.parent
        and path.name.startswith(prefix)
        and LANE_ID.fullmatch(path.name[len(prefix) :]) is not None
    )


def open_paths() -> list[tuple[int, str, str]] | None:
    """(pid, command, path) for every cwd, executable and open file we can see."""
    proc = Path("/proc")
    if not (proc / "self" / "cwd").exists():
        return None
    found: list[tuple[int, str, str]] = []
    for item in proc.iterdir():
        if not item.name.isdigit():
            continue
        pid = int(item.name)
        try:
            command = (item / "comm").read_text().strip()
        except OSError:
            command = "?"
        links = [item / "cwd", item / "exe"]
        try:
            links.extend((item / "fd").iterdir())
        except OSError:
            pass
        for link in links:
            try:
                found.append((pid, command, os.readlink(link)))
            except OSError:
                continue
    return found


def user_of(path: Path, opened: list[tuple[int, str, str]]) -> str | None:
    roots = {str(path).rstrip("/"), os.path.realpath(path)}
    for pid, command, target in opened:
        target = target.removesuffix(" (deleted)")
        if any(target == root or target.startswith(root + "/") for root in roots):
            return f"pid {pid} ({command})"
    return None


def admin_dir(path: Path) -> Path | None:
    marker = path / ".git"
    try:
        text = marker.read_text().strip()
    except OSError:
        return None
    if not text.startswith("gitdir: "):
        return None
    gitdir = Path(text.removeprefix("gitdir: "))
    return gitdir if gitdir.is_absolute() else (path / gitdir).resolve()


def status_entries(path: Path) -> list[tuple[str, str]]:
    out = git(
        path,
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=all",
        "--ignored=matching",
        "--no-renames",
    )
    entries: list[tuple[str, str]] = []
    for record in out.split("\0"):
        if len(record) > 3:
            entries.append((record[:2], record[3:]))
    return entries


def rebuildable(relative: str) -> bool:
    parts = Path(relative).parts
    return any(part in REBUILDABLE or part.endswith(".egg-info") for part in parts)


def keepable_files(path: Path, entries: list[tuple[str, str]]) -> tuple[list[str], list[str]]:
    """Untracked and non-rebuildable ignored files, and nested repositories.

    Removing the worktree deletes its whole directory, so a nested repository
    or worktree inside it would go too; the caller keeps such a worktree.
    """
    files: list[str] = []
    nested: list[str] = []
    for code, relative in entries:
        if code not in {"??", "!!"} or rebuildable(relative.rstrip("/")):
            continue
        target = path / relative
        if target.is_dir() and not target.is_symlink():
            for root, dirs, names in os.walk(target):
                here = Path(root)
                if (here / ".git").exists():
                    nested.append(str(here.relative_to(path)))
                    dirs[:] = []
                    continue
                dirs[:] = [d for d in dirs if not rebuildable(str((here / d).relative_to(path)))]
                files.extend(str((here / name).relative_to(path)) for name in names)
        elif target.exists() or target.is_symlink():
            files.append(relative)
    return sorted(set(files)), sorted(set(nested))


def read_only_dir(path: Path) -> str | None:
    """A directory the removal could not empty, which would leave a half-removed tree."""
    for root, dirs, _ in os.walk(path):
        if not os.access(root, os.W_OK | os.X_OK):
            return str(Path(root).relative_to(path)) or "."
        dirs[:] = [d for d in dirs if not (Path(root) / d).is_symlink()]
    return None


def last_activity(path: Path, admin: Path | None, entries: list[tuple[str, str]]) -> float:
    candidates = [path]
    if admin is not None:
        candidates += [admin / name for name in ("HEAD", "index", "ORIG_HEAD", "logs/HEAD")]
    candidates += [path / relative for code, relative in entries[:MAX_STAT_ENTRIES] if code != "!!"]
    latest = 0.0
    for candidate in candidates:
        try:
            latest = max(latest, candidate.lstat().st_mtime)
        except OSError:
            continue
    return latest


def head_kept(repo: Path, head: str, base: str) -> bool:
    if not head:
        return True
    if git_ok(repo, "merge-base", "--is-ancestor", head, base):
        return True
    holders = git(
        repo,
        "for-each-ref",
        "--count=1",
        "--contains",
        head,
        "--format=%(refname)",
        "refs/heads",
        "refs/tags",
        REF_PREFIX,
    )
    return bool(holders.strip())


@dataclass
class Decision:
    path: str
    head: str
    branch: str
    action: str  # keep | remove | archive | prune
    reason: str
    idle_days: float | None = None
    changes: int = 0
    files: list[str] = field(default_factory=list, repr=False)
    archive_bytes: int = 0


def classify(
    repo: Path,
    primary: Path,
    entry: Entry,
    *,
    base: str,
    now: float,
    stale_days: float,
    grace_hours: float,
    max_archive_bytes: int,
    opened: list[tuple[int, str, str]] | None,
) -> Decision:
    path = Path(entry.path)
    decision = Decision(
        path=entry.path, head=entry.head, branch=entry.branch, action="keep", reason=""
    )
    if entry.locked is not None:
        decision.reason = f"locked: {entry.locked or 'no reason given'}"
        return decision
    if is_lane_path(primary, path):
        decision.reason = "possible Hub lane; remove it with the Hub lane cleanup"
        return decision
    if not entry.exists:
        decision.action, decision.reason = "prune", "directory is missing"
        return decision
    if opened is None:
        decision.reason = "cannot check for processes using it"
        return decision
    user = user_of(path, opened)
    if user is not None:
        decision.reason = f"in use by {user}"
        return decision
    admin = admin_dir(path)
    if admin is not None and any((admin / name).exists() for name in OPERATION_MARKERS):
        decision.reason = "a Git operation is in progress"
        return decision
    try:
        entries = status_entries(path)
    except PruneError:
        decision.reason = "git status failed; look by hand"
        return decision
    decision.idle_days = round((now - last_activity(path, admin, entries)) / DAY, 1)
    changes = [item for item in entries if item[0] != "!!"]
    decision.changes = len(changes)
    merged = bool(entry.head) and git_ok(repo, "merge-base", "--is-ancestor", entry.head, base)
    idle_seconds = decision.idle_days * DAY
    if not changes and merged and idle_seconds >= grace_hours * 3600:
        decision.action, decision.reason = "remove", "clean and merged"
    elif idle_seconds >= stale_days * DAY:
        decision.action = "archive"
        decision.reason = "idle, " + (
            f"{len(changes)} uncommitted or untracked files" if changes else "clean"
        )
        if not merged:
            decision.reason += ", head not merged"
    else:
        decision.reason = "active" if changes or not merged else "recently used"
        return decision
    decision.files, nested = keepable_files(path, entries)
    if nested:
        decision.action = "keep"
        decision.reason = f"contains a nested repository ({nested[0]}); look by hand"
        return decision
    blocked = read_only_dir(path)
    if blocked is not None:
        decision.action = "keep"
        decision.reason = f"read-only directory {blocked} would block removal; look by hand"
        return decision
    size = 0
    for relative in decision.files:
        try:
            size += (path / relative).lstat().st_size
        except OSError:
            continue
    decision.archive_bytes = size
    if size > max_archive_bytes:
        decision.action = "keep"
        decision.reason = f"{size // (1 << 20)} MB of files to archive; too large, look by hand"
    else:
        decision.action = "archive" if decision.files or decision.changes else "remove"
    return decision


def slug(path: Path, head: str) -> str:
    name = re.sub(r"[^A-Za-z0-9_-]+", "_", path.name).strip("_-") or "worktree"
    return f"{name[:80]}-{head[:8] or 'nohead'}"


def write_archive(repo: Path, decision: Decision, target: Path, now: float) -> dict[str, object]:
    path = Path(decision.path)
    target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    target.mkdir(mode=0o700)
    meta: dict[str, object] = {
        "path": decision.path,
        "head": decision.head,
        "branch": decision.branch,
        "reason": decision.reason,
        "idle_days": decision.idle_days,
        "archived_at": dt.datetime.fromtimestamp(now, dt.timezone.utc).isoformat(),
        "restore": "git worktree add <path> <branch or ref>; git apply uncommitted.patch; "
        "tar -xzf files.tar.gz",
    }
    patch = subprocess.run(
        ("git", "-C", str(path), "diff", "--binary", "HEAD"),
        capture_output=True,
        env=git_env(),
        check=False,
    )
    if patch.returncode != 0:
        raise PruneError(f"git diff failed in {path}: {patch.stderr.decode(errors='replace')}")
    if patch.stdout:
        patch_file = target / "uncommitted.patch"
        patch_file.write_bytes(patch.stdout)
        os.chmod(patch_file, 0o600)
        verify_patch(path, decision.head, patch_file)
        meta["patch_bytes"] = len(patch.stdout)
    if decision.files:
        tar_file = target / "files.tar.gz"
        with tarfile.open(tar_file, "w:gz") as archive:
            for relative in decision.files:
                archive.add(path / relative, arcname=relative, recursive=False)
        os.chmod(tar_file, 0o600)
        with tarfile.open(tar_file) as archive:
            names = set(archive.getnames())
        missing = [name for name in decision.files if name not in names]
        if missing:
            raise PruneError(f"archive of {path} lacks {len(missing)} files, e.g. {missing[0]}")
        meta["files"] = decision.files
    meta_file = target / "meta.json"
    meta_file.write_text(json.dumps(meta, indent=1) + "\n")
    os.chmod(meta_file, 0o600)
    return meta


def verify_patch(path: Path, head: str, patch_file: Path) -> None:
    """The patch must apply to the head commit in a throwaway index."""
    with tempfile.TemporaryDirectory() as scratch:
        env = git_env()
        env["GIT_INDEX_FILE"] = str(Path(scratch) / "index")
        for args in (("read-tree", head), ("apply", "--cached", "--check", str(patch_file))):
            completed = subprocess.run(
                ("git", "-C", str(path), *args), capture_output=True, text=True, env=env
            )
            if completed.returncode != 0:
                raise PruneError(f"archived patch of {path} does not apply: {completed.stderr}")


def keep_head(repo: Path, decision: Decision, base: str, name: str, day: str) -> str | None:
    if head_kept(repo, decision.head, base):
        return None
    ref = f"{REF_PREFIX}/{day}/{name}"
    git(repo, "update-ref", ref, decision.head, "")
    if not head_kept(repo, decision.head, base):
        raise PruneError(f"head {decision.head} of {decision.path} is still unreachable")
    return ref


def scan(repo: Path, args: argparse.Namespace, now: float) -> tuple[Path, list[Decision]]:
    primary, entries = list_worktrees(repo)
    if not git_ok(repo, "rev-parse", "--verify", "--quiet", args.base + "^{commit}"):
        raise PruneError(f"base {args.base} not found; fetch it or pass --base")
    opened = open_paths()
    decisions = [
        classify(
            repo,
            primary,
            entry,
            base=args.base,
            now=now,
            stale_days=args.stale_days,
            grace_hours=args.grace_hours,
            max_archive_bytes=args.max_archive_mb << 20,
            opened=opened,
        )
        for entry in entries
    ]
    return primary, decisions


@contextlib.contextmanager
def locked(repo: Path) -> Iterator[None]:
    common = Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
    handle = open(common / "prune-worktrees.lock", "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise PruneError("another prune-worktrees apply is running") from None
    try:
        yield
    finally:
        handle.close()


def apply(repo: Path, args: argparse.Namespace, now: float) -> tuple[list[Decision], list[dict]]:
    results: list[dict] = []
    with locked(repo):
        primary, decisions = scan(repo, args, now)
        day = dt.datetime.fromtimestamp(now, dt.timezone.utc).strftime("%Y%m%d")
        archive_root = Path(args.archive_dir).expanduser() / day
        missing_kept = False
        to_prune: list[Decision] = []
        for decision in decisions:
            if decision.action == "keep":
                missing_kept |= not Path(decision.path).is_dir()
                continue
            if decision.action == "prune":
                to_prune.append(decision)
                continue
            name = slug(Path(decision.path), decision.head)
            # Re-check right before removal: a process may have started using it.
            current = {e.path: e for e in list_worktrees(repo)[1]}.get(decision.path)
            if current is None:
                results.append({"path": decision.path, "action": "skipped", "reason": "gone"})
                continue
            fresh = classify(
                repo,
                primary,
                current,
                base=args.base,
                now=now,
                stale_days=args.stale_days,
                grace_hours=args.grace_hours,
                max_archive_bytes=args.max_archive_mb << 20,
                opened=open_paths(),
            )
            if fresh.action != decision.action or fresh.files != decision.files:
                results.append(
                    {
                        "path": decision.path,
                        "action": "skipped",
                        "reason": "changed during the sweep",
                    }
                )
                continue
            archive = None
            try:
                if decision.action == "archive":
                    target = archive_root / name
                    suffix = 1
                    while target.exists():  # a rerun after a failed removal
                        suffix += 1
                        target = archive_root / f"{name}-{suffix}"
                    write_archive(repo, decision, target, now)
                    archive = str(target)
                ref = keep_head(repo, decision, args.base, name, day)
                git(repo, "worktree", "remove", "--force", decision.path)
            except (PruneError, OSError) as error:
                # Stop at the first failure; what is archived stays archived.
                results.append(
                    {
                        "path": decision.path,
                        "action": "failed",
                        "archive": archive,
                        "reason": str(error),
                    }
                )
                return decisions, results
            results.append(
                {"path": decision.path, "action": decision.action, "archive": archive, "ref": ref}
            )
        for decision in to_prune:
            if missing_kept:
                # git worktree prune has no per-path form; a kept missing entry blocks it.
                reason = "another missing worktree is kept"
                results.append({"path": decision.path, "action": "skipped", "reason": reason})
                continue
            name = slug(Path(decision.path), decision.head)
            ref = keep_head(repo, decision, args.base, name, day)
            results.append({"path": decision.path, "action": "prune", "ref": ref})
        if to_prune and not missing_kept:
            git(repo, "worktree", "prune")
    return decisions, results


def render(decisions: list[Decision], threshold: int) -> str:
    lines = [f"{len(decisions)} linked worktrees (warning threshold {threshold})"]
    for decision in decisions:
        idle = "" if decision.idle_days is None else f", idle {decision.idle_days:g}d"
        label = decision.branch or (decision.head[:12] if decision.head else "no head")
        lines.append(f"  {decision.action:8} {decision.path} [{label}] {decision.reason}{idle}")
    counts = {
        action: sum(1 for d in decisions if d.action == action)
        for action in ("remove", "archive", "prune", "keep")
    }
    lines.append("  " + ", ".join(f"{key} {value}" for key, value in counts.items()))
    return "\n".join(lines)


def warn(repo: Path, threshold: int) -> int:
    try:
        _, entries = list_worktrees(repo)
    except (PruneError, OSError):
        return 0
    if len(entries) > threshold:
        print(
            f"NOTE: {len(entries)} linked worktrees exceed the upkeep threshold of {threshold}; "
            "run scripts/prune-worktrees.py status (ADR 0119)"
        )
    return 0


def main(argv: list[str] | None = None, *, now: float | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=("status", "apply", "warn"), nargs="?", default="status")
    parser.add_argument("--repo", default=".", help="any checkout of the repository")
    parser.add_argument("--base", default=DEFAULT_BASE, help="merged means reachable from this ref")
    parser.add_argument("--stale-days", type=float, default=DEFAULT_STALE_DAYS)
    parser.add_argument("--grace-hours", type=float, default=DEFAULT_GRACE_HOURS)
    parser.add_argument("--threshold", type=int, default=DEFAULT_THRESHOLD)
    parser.add_argument("--max-archive-mb", type=int, default=DEFAULT_MAX_ARCHIVE_MB)
    parser.add_argument("--archive-dir", default=str(default_archive_dir()))
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--check",
        action="store_true",
        help="status: exit 1 when something is due or over threshold",
    )
    args = parser.parse_args(argv)
    repo = Path(args.repo).expanduser().resolve()
    now = time.time() if now is None else now
    if args.command == "warn":
        return warn(repo, args.threshold)
    try:
        if args.command == "status":
            _, decisions = scan(repo, args, now)
            results: list[dict] = []
        else:
            decisions, results = apply(repo, args, now)
    except PruneError as error:
        print(f"prune-worktrees: {error}", file=sys.stderr)
        return 2
    if args.json:
        payload = {"decisions": [asdict(d) for d in decisions], "results": results}
        print(json.dumps(payload, indent=1))
    else:
        print(render(decisions, args.threshold))
        for result in results:
            extra = " ".join(f"{k}={v}" for k, v in result.items() if k != "path" and v)
            print(f"  done {result['path']} {extra}")
    if any(result["action"] == "failed" for result in results):
        return 1
    if args.command == "status" and args.check:
        due = any(d.action != "keep" for d in decisions)
        return 1 if due or len(decisions) > args.threshold else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
