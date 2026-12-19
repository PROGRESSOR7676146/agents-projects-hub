#!/usr/bin/env python3
"""Keep linked Git worktrees from piling up (ADR 0119).

``status`` only reads. ``apply`` removes what the upkeep rules allow:

- a clean worktree whose head is merged into the base and that has been idle
  for at least a day;
- any other worktree idle for at least seven days, after its staged and
  unstaged changes, untracked files and non-rebuildable ignored files are
  archived and verified, and every commit of its head and reflog is kept
  reachable by a branch, a tag, the base or an archive ref.

It keeps and reports the primary checkout, locked and protected worktrees,
possible Hub lanes, missing directories, worktrees a process uses, Git
operations in progress, submodules, nested repositories, index flags that can
hide changes, read-only directories and archives over the size limit.
``warn`` prints one line when more worktrees are linked than the threshold;
the commit gate calls it.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat as stat_mode
import subprocess
import sys
import tarfile
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

DAY = 86400.0
DEFAULT_BASE = "origin/main"
DEFAULT_STALE_DAYS = 7.0
DEFAULT_GRACE_HOURS = 24.0
DEFAULT_THRESHOLD = 10
DEFAULT_MAX_ARCHIVE_MB = 200
REF_PREFIX = "refs/archive/worktrees"
LANE_ID = re.compile(r"^[a-z][a-z0-9-]{0,47}$")  # hermes_codex_router.worktrees.LANE_ID
# Ignored directories whose contents are rebuilt from lock files or sources.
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


class PruneError(RuntimeError):
    pass


class Keep(Exception):
    """A worktree that must stay; the message says why."""


def default_archive_dir() -> Path:
    cache = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(cache) / "agents-projects-hub-ops" / "worktree-archive"


def git_env(index: Path | None = None) -> dict[str, str]:
    # A hook exports GIT_DIR and GIT_INDEX_FILE for its own worktree; every
    # command here names its worktree explicitly instead. Optional locks off:
    # reading must not refresh an index and make the worktree look used.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    return env


def run_git(
    cwd: Path,
    *args: str,
    index: Path | None = None,
    timeout: float = 600,
    stdin: bytes | None = None,
) -> bytes:
    """Raw stdout bytes: no newline translation, so any file name survives."""
    try:
        completed = subprocess.run(
            ("git", "-C", str(cwd), *args),
            input=stdin,
            capture_output=True,
            env=git_env(index),
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise PruneError(f"git {args[0]} failed in {cwd}: {error}") from None
    if completed.returncode != 0:
        detail = completed.stderr.decode(errors="replace").strip()
        raise PruneError(f"git {' '.join(args[:3])} failed in {cwd}: {detail}")
    return completed.stdout


def git_text(cwd: Path, *args: str, index: Path | None = None) -> str:
    return run_git(cwd, *args, index=index).decode().strip()


def git_ok(cwd: Path, *args: str) -> bool:
    try:
        run_git(cwd, *args)
    except PruneError:
        return False
    return True


def filtered_paths(cwd: Path) -> list[str]:
    """Tracked files whose configured clean filter rewrites content before Git compares it.

    A driver configured for everything (such as Git LFS) matters only for the
    paths whose ``filter`` attribute names it.
    """
    completed = subprocess.run(
        (
            "git",
            "-C",
            str(cwd),
            "config",
            "--name-only",
            "--get-regexp",
            r"^filter\..*\.(clean|process)$",
        ),
        capture_output=True,
        env=git_env(),
        timeout=60,
        check=False,
    )
    if completed.returncode not in (0, 1):  # 1 means none configured
        raise PruneError(f"git config failed in {cwd}")
    drivers = {
        line.removeprefix("filter.").rsplit(".", 1)[0]
        for line in os.fsdecode(completed.stdout).splitlines()
    }
    if not drivers:
        return []
    tracked = run_git(cwd, "ls-files", "-z")
    fields = run_git(cwd, "check-attr", "--stdin", "-z", "filter", stdin=tracked).split(b"\0")
    return [
        os.fsdecode(fields[i])
        for i in range(0, len(fields) - 2, 3)
        if os.fsdecode(fields[i + 2]) in drivers
    ]


def nul_paths(raw: bytes) -> list[str]:
    return [os.fsdecode(item) for item in raw.split(b"\0") if item]


@dataclass
class Entry:
    path: str
    head: str
    branch: str = ""
    locked: str | None = None


def list_worktrees(repo: Path) -> tuple[Path, list[Entry]]:
    raw = run_git(repo, "worktree", "list", "--porcelain", "-z", timeout=30)
    entries: list[Entry] = []
    current: dict[str, str] = {}
    for item in raw.split(b"\0") + [b""]:
        if item:
            key, _, value = os.fsdecode(item).partition(" ")
            current[key] = value
            continue
        if "worktree" in current and "bare" not in current:
            entries.append(
                Entry(
                    path=current["worktree"],
                    head=current.get("HEAD", ""),
                    branch=current.get("branch", "").removeprefix("refs/heads/"),
                    locked=current.get("locked"),
                )
            )
        current = {}
    if not entries:
        raise PruneError("git worktree list returned nothing")
    return Path(entries[0].path), entries[1:]


def lane_owner(path: Path, roots: list[Path]) -> Path | None:
    """Keep explicit sibling lanes and numeric topic worktrees inside a project."""
    for root in roots:
        if path.parent == root / ".hub" / "topic-worktrees":
            return root
        prefix = root.name + "-"
        if (
            path != root
            and path.parent == root.parent
            and path.name.startswith(prefix)
            and LANE_ID.fullmatch(path.name[len(prefix) :])
        ):
            return root
    return None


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
    try:
        text = (path / ".git").read_text().strip()
    except OSError:
        return None
    if not text.startswith("gitdir: "):
        return None
    gitdir = Path(text.removeprefix("gitdir: "))
    return gitdir if gitdir.is_absolute() else (path / gitdir).resolve()


def rebuildable(relative: str) -> bool:
    return any(part in REBUILDABLE or part.endswith(".egg-info") for part in Path(relative).parts)


def signature(path: Path) -> tuple[int, int, int]:
    try:
        stat = path.lstat()
    except OSError:
        return (-1, -1, -1)
    return (stat.st_size, stat.st_mtime_ns, stat.st_mode)


@dataclass
class Snapshot:
    head: str
    staged: bytes
    unstaged: bytes
    untracked: list[str]
    files: list[str]  # untracked and non-rebuildable ignored files to archive
    nested: list[str]
    stats: dict[str, tuple[int, int, int]]
    index: tuple[int, int, int]
    activity: float

    @property
    def clean(self) -> bool:
        return not (self.staged or self.unstaged or self.untracked)

    @property
    def archive_bytes(self) -> int:
        sizes = (self.stats[name][0] for name in self.files)
        return len(self.staged) + len(self.unstaged) + sum(max(size, 0) for size in sizes)

    def fingerprint(self) -> str:
        digest = hashlib.sha256()
        for part in (self.head.encode(), self.staged, self.unstaged):
            digest.update(len(part).to_bytes(8, "big") + part)
        listing = [sorted(self.stats.items()), self.index, self.untracked, self.nested]
        digest.update(json.dumps(listing, ensure_ascii=True).encode())
        return digest.hexdigest()


def snapshot(path: Path, admin: Path) -> Snapshot:
    head = git_text(path, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    filtered = filtered_paths(path)
    if filtered:
        raise Keep(f"a clean filter applies to {filtered[0]} and can hide changes; look by hand")
    if any(
        item.startswith(b"160000 ") for item in run_git(path, "ls-files", "-s", "-z").split(b"\0")
    ):
        raise Keep("has submodules; look by hand")
    flags = run_git(path, "ls-files", "-v", "-z")
    if any(item[:1].islower() or item[:1] == b"S" for item in flags.split(b"\0") if item):
        raise Keep("assume-unchanged or skip-worktree entries can hide changes; look by hand")
    if run_git(path, "ls-files", "-u", "-z"):
        raise Keep("the index has unmerged entries")
    staged = run_git(path, "diff", "--cached", "--binary", "--no-ext-diff", "--no-textconv")
    unstaged = run_git(path, "diff", "--binary", "--no-ext-diff", "--no-textconv")
    changed = nul_paths(run_git(path, "diff", "--name-only", "-z", "--no-renames", "HEAD"))
    changed += nul_paths(run_git(path, "diff", "--cached", "--name-only", "-z", "--no-renames"))
    untracked = nul_paths(run_git(path, "ls-files", "-z", "--others", "--exclude-standard"))
    ignored = nul_paths(
        run_git(path, "ls-files", "-z", "--others", "--ignored", "--exclude-standard")
    )
    # Git lists a nested repository as ``dir/`` instead of descending into it.
    nested = sorted(name for name in untracked + ignored if name.endswith("/"))
    files = sorted(
        {name for name in untracked if not name.endswith("/")}
        | {name for name in ignored if not name.endswith("/") and not rebuildable(name)}
    )
    stats = {name: signature(path / name) for name in sorted(set(files) | set(changed))}
    index = signature(admin / "index")
    activity = max(
        [path.lstat().st_mtime]
        + [stat[1] / 1e9 for stat in [*stats.values(), index] if stat[1] >= 0]
        + [
            (admin / name).lstat().st_mtime
            for name in ("HEAD", "ORIG_HEAD", "logs/HEAD")
            if (admin / name).exists()
        ]
    )
    return Snapshot(head, staged, unstaged, untracked, files, nested, stats, index, activity)


def removal_blocker(path: Path) -> str | None:
    """Why ``git worktree remove`` could fail halfway and leave a half-removed tree."""
    uid = os.getuid()

    def blocked(directory: Path, label: str) -> str | None:
        info = directory.lstat()
        if info.st_uid != uid:
            return f"{label} is owned by another user"
        if not os.access(directory, os.W_OK | os.X_OK):
            return f"{label} is read-only"
        return None

    parent = path.parent.lstat()
    if not os.access(path.parent, os.W_OK | os.X_OK):
        return "the parent directory is read-only"
    if parent.st_mode & stat_mode.S_ISVTX and path.lstat().st_uid != uid:
        return "the worktree is owned by another user in a sticky directory"
    for root, dirs, names in os.walk(path):
        here = Path(root)
        reason = blocked(here, f"directory {here.relative_to(path)}")
        if reason:
            return reason
        if here.lstat().st_mode & stat_mode.S_ISVTX:
            for name in dirs + names:
                if (here / name).lstat().st_uid != uid:
                    return f"{(here / name).relative_to(path)} is owned by another user"
        dirs[:] = [name for name in dirs if not (here / name).is_symlink()]
    return None


@dataclass
class Decision:
    path: str
    head: str
    branch: str
    action: str  # keep | remove | archive
    reason: str
    idle_days: float | None = None
    archive_bytes: int = 0
    snap: Snapshot | None = field(default=None, repr=False)

    def public(self) -> dict[str, object]:
        return {
            "path": self.path,
            "head": self.head,
            "branch": self.branch,
            "action": self.action,
            "reason": self.reason,
            "idle_days": self.idle_days,
            "archive_bytes": self.archive_bytes,
        }


@dataclass
class Options:
    base: str
    now: float
    stale_days: float
    grace_hours: float
    max_archive_bytes: int
    roots: list[Path]  # every worktree and protected path, for the lane rule
    protected: set[Path]


def classify(
    repo: Path, entry: Entry, opts: Options, opened: list[tuple[int, str, str]] | None
) -> Decision:
    path = Path(entry.path)
    decision = Decision(entry.path, entry.head, entry.branch, "keep", "")
    try:
        if entry.locked is not None:
            raise Keep(f"locked: {entry.locked or 'no reason given'}")
        if path in opts.protected or path.resolve() in opts.protected:
            raise Keep("protected by --protect")
        owner = lane_owner(path, opts.roots)
        if owner is not None:
            raise Keep(f"possible Hub lane of {owner.name}; remove it with the Hub lane cleanup")
        if not path.is_dir():
            raise Keep("directory is missing; recover it, or run git worktree prune by hand")
        if opened is None:
            raise Keep("cannot check for processes using it")
        user = user_of(path, opened)
        if user is not None:
            raise Keep(f"in use by {user}")
        admin = admin_dir(path)
        if admin is None:
            raise Keep("no readable Git metadata")
        if any((admin / name).exists() for name in OPERATION_MARKERS):
            raise Keep("a Git operation is in progress")
        if (admin / "modules").exists():
            raise Keep("has submodules; look by hand")
        if not entry.head:
            raise Keep("no commit yet")
        snap = snapshot(path, admin)
    except Keep as keep:
        decision.reason = str(keep)
        return decision
    except PruneError as error:
        decision.reason = f"cannot inspect: {error}"
        return decision
    idle = opts.now - snap.activity
    decision.idle_days = round(idle / DAY, 1)
    merged = git_ok(repo, "merge-base", "--is-ancestor", snap.head, opts.base)
    if snap.clean and merged and idle >= opts.grace_hours * 3600:
        decision.reason = "clean and merged"
    elif idle >= opts.stale_days * DAY:
        decision.reason = "idle, " + (
            "clean" if snap.clean else "with uncommitted or untracked work"
        )
        if not merged:
            decision.reason += ", head not merged"
    else:
        decision.reason = "recently used" if snap.clean and merged else "active"
        return decision
    if snap.nested:
        decision.reason = f"contains a nested repository ({snap.nested[0]}); look by hand"
        return decision
    blocked = removal_blocker(path)
    if blocked is not None:
        decision.reason = f"{blocked}; removal could stop halfway, look by hand"
        return decision
    decision.archive_bytes = snap.archive_bytes
    if decision.archive_bytes > opts.max_archive_bytes:
        size = decision.archive_bytes // (1 << 20)
        decision.reason = f"{size} MB to archive; too large, look by hand"
        return decision
    decision.snap = snap
    decision.action = "archive" if snap.staged or snap.unstaged or snap.files else "remove"
    return decision


def verify_tracked(path: Path, snap: Snapshot) -> None:
    """HEAD plus the two patches must rebuild the exact index and tracked worktree trees."""
    admin = admin_dir(path)
    assert admin is not None
    with tempfile.TemporaryDirectory() as scratch:
        index, work, rebuilt = (Path(scratch) / name for name in ("index", "work", "rebuilt"))
        shutil.copyfile(admin / "index", index)
        shutil.copyfile(admin / "index", work)
        index_tree = git_text(path, "write-tree", index=index)
        run_git(path, "add", "-u", "--", ".", index=work)
        work_tree = git_text(path, "write-tree", index=work)
        run_git(path, "read-tree", snap.head, index=rebuilt)
        for patch, expected in ((snap.staged, index_tree), (snap.unstaged, work_tree)):
            if patch:
                patch_file = Path(scratch) / "patch"
                patch_file.write_bytes(patch)
                run_git(path, "apply", "--cached", "--binary", str(patch_file), index=rebuilt)
            if git_text(path, "write-tree", index=rebuilt) != expected:
                raise PruneError("the patches do not rebuild the index and worktree exactly")


def write_archive(decision: Decision, target: Path) -> None:
    snap = decision.snap
    assert snap is not None
    path = Path(decision.path)
    target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    target.mkdir(mode=0o700)
    steps = [f"git worktree add --detach <new path> {snap.head}", "cd <new path>"]
    for name, data, step in (
        ("staged.patch", snap.staged, "git apply --index staged.patch"),
        ("unstaged.patch", snap.unstaged, "git apply unstaged.patch"),
    ):
        if data:
            (target / name).write_bytes(data)
            os.chmod(target / name, 0o600)
            steps.append(step)
    if snap.files:
        tar_path = target / "files.tar.gz"
        with tarfile.open(tar_path, "w:gz", format=tarfile.PAX_FORMAT) as archive:
            for name in snap.files:
                archive.add(path / name, arcname=name, recursive=False)
        os.chmod(tar_path, 0o600)
        with tarfile.open(tar_path) as archive:
            members = {member.name: member for member in archive.getmembers()}
        for name in snap.files:
            member = members.get(name)
            if member is None or (member.isfile() and member.size != snap.stats[name][0]):
                raise PruneError(f"archive of {path} does not hold {name!r} intact")
        steps.append("tar -xzf files.tar.gz")
    if decision.branch:
        steps.append(f"git switch {decision.branch}  # only if its tip is still {snap.head}")
    meta = {
        "path": decision.path,
        "head": snap.head,
        "branch": decision.branch,
        "reason": decision.reason,
        "idle_days": decision.idle_days,
        "files": snap.files,
        "restore": steps,
    }
    (target / "meta.json").write_text(json.dumps(meta, indent=1) + "\n")
    os.chmod(target / "meta.json", 0o600)


def unreachable(repo: Path, commit: str, base: str) -> bool:
    out = run_git(
        repo,
        "rev-list",
        "--max-count=1",
        commit,
        "--not",
        "--branches",
        "--tags",
        f"--glob={REF_PREFIX}/*",
        base,
        "--",
    )
    return bool(out.strip())


def keep_commits(repo: Path, decision: Decision, base: str, day: str, name: str) -> list[str]:
    """Pin the head and every reflog commit that no branch, tag, base or archive ref holds."""
    path = Path(decision.path)
    assert decision.snap is not None
    admin = admin_dir(path)
    has_reflog = admin is not None and (admin / "logs" / "HEAD").exists()
    # A reflog that cannot be read is an error, never an empty one.
    reflog = git_text(path, "log", "-g", "--format=%H", "HEAD").split() if has_reflog else []
    refs: list[str] = []
    for commit in dict.fromkeys([decision.snap.head, *reflog]):
        if not unreachable(repo, commit, base):
            continue
        ref = f"{REF_PREFIX}/{day}/{name}-{commit[:12]}"
        run_git(repo, "update-ref", ref, commit, "")
        if unreachable(repo, commit, base):
            raise PruneError(f"commit {commit} of {path} is still unreachable")
        refs.append(ref)
    return refs


def slug(path: Path) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", path.name).strip("_-")[:80] or "worktree"


def scan(repo: Path, opts: Options) -> list[Decision]:
    if not git_ok(repo, "rev-parse", "--verify", "--quiet", opts.base + "^{commit}"):
        raise PruneError(f"base {opts.base} not found; fetch it or pass --base")
    primary, entries = list_worktrees(repo)
    opts.roots = [primary, *(Path(entry.path) for entry in entries), *opts.protected]
    opened = open_paths()
    return [classify(repo, entry, opts, opened) for entry in entries]


@contextlib.contextmanager
def exclusive(repo: Path) -> Iterator[None]:
    common = Path(git_text(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    with open(common / "prune-worktrees.lock", "w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise PruneError("another prune-worktrees apply is running") from None
        yield


def remove_one(repo: Path, decision: Decision, opts: Options, archive_root: Path) -> dict:
    path = Path(decision.path)
    result: dict[str, object] = {"path": decision.path, "action": "skipped"}
    if archive_root.resolve().is_relative_to(path.resolve()):
        result["reason"] = "the archive directory is inside this worktree"
        return result
    # Decide again on fresh state: a process or an edit may have arrived since the scan.
    current = {entry.path: entry for entry in list_worktrees(repo)[1]}.get(decision.path)
    fresh = None if current is None else classify(repo, current, opts, open_paths())
    if fresh is None or fresh.action != decision.action or fresh.snap is None:
        result["reason"] = "changed since the scan"
        return result
    snap = fresh.snap
    try:
        verify_tracked(path, snap)
    except PruneError as error:
        result["reason"] = str(error)
        return result
    day = dt.datetime.fromtimestamp(opts.now, dt.timezone.utc).strftime("%Y%m%d")
    name = slug(path)
    if fresh.action == "archive":
        target = archive_root / day / f"{name}-{snap.head[:8]}"
        suffix = 1
        while target.exists():  # a rerun after an earlier failure keeps both
            suffix += 1
            target = archive_root / day / f"{name}-{snap.head[:8]}-{suffix}"
        write_archive(fresh, target)
        result["archive"] = str(target)
    result["refs"] = keep_commits(repo, fresh, opts.base, day, name)
    # Last look right before removal; the archive and refs stay either way.
    admin = admin_dir(path)
    opened = open_paths()
    try:
        final = None if admin is None else snapshot(path, admin).fingerprint()
    except (Keep, PruneError):
        final = None
    if opened is None or user_of(path, opened) is not None or final != snap.fingerprint():
        result["reason"] = "changed during the sweep; archive and refs kept"
        return result
    try:
        run_git(repo, "worktree", "remove", "--force", decision.path)
    except PruneError as error:
        result.update(
            action="failed",
            reason=str(error),
            remnant=path.exists(),
            registered=any(e.path == decision.path for e in list_worktrees(repo)[1]),
        )
        return result
    result["action"] = fresh.action
    return result


def apply(repo: Path, opts: Options, archive_root: Path) -> tuple[list[Decision], list[dict]]:
    results: list[dict] = []
    with exclusive(repo):
        decisions = scan(repo, opts)
        for decision in decisions:
            if decision.action == "keep":
                continue
            try:
                result = remove_one(repo, decision, opts, archive_root)
            except (PruneError, OSError) as error:
                result = {"path": decision.path, "action": "failed", "reason": str(error)}
            results.append(result)
            if result["action"] == "failed":
                break  # stop at the first failure; finished archives and refs stay
    return decisions, results


def render(decisions: list[Decision], results: list[dict], threshold: int) -> str:
    lines = [f"{len(decisions)} linked worktrees (warning threshold {threshold})"]
    for decision in decisions:
        idle = "" if decision.idle_days is None else f", idle {decision.idle_days:g}d"
        label = decision.branch or decision.head[:12] or "no head"
        lines.append(f"  {decision.action:8} {decision.path} [{label}] {decision.reason}{idle}")
    for result in results:
        extra = " ".join(f"{k}={v}" for k, v in result.items() if k not in {"path"} and v)
        lines.append(f"  done     {result['path']} {extra}")
    counts = {
        action: sum(1 for d in decisions if d.action == action)
        for action in ("remove", "archive", "keep")
    }
    lines.append("  " + ", ".join(f"{key} {value}" for key, value in counts.items()))
    return "\n".join(lines)


def warn(repo: Path, threshold: int) -> int:
    """Count only: no per-worktree status, process scan or file walk."""
    try:
        raw = run_git(repo, "worktree", "list", "--porcelain", "-z", timeout=5)
    except PruneError:
        return 0
    linked = sum(1 for item in raw.split(b"\0") if item.startswith(b"worktree ")) - 1
    if linked > threshold:
        print(
            f"NOTE: {linked} linked worktrees exceed the upkeep threshold of {threshold}; "
            "run scripts/prune-worktrees.py status (ADR 0119)"
        )
    return 0


def main(argv: list[str] | None = None, *, now: float | None = None) -> int:
    parser = argparse.ArgumentParser(description="Keep linked Git worktrees from piling up.")
    parser.add_argument("command", choices=("status", "apply", "warn"), nargs="?", default="status")
    parser.add_argument("--repo", default=".", help="any checkout of the repository")
    parser.add_argument("--base", default=DEFAULT_BASE, help="merged means reachable from this ref")
    parser.add_argument("--stale-days", type=float, default=DEFAULT_STALE_DAYS)
    parser.add_argument("--grace-hours", type=float, default=DEFAULT_GRACE_HOURS)
    parser.add_argument("--threshold", type=int, default=DEFAULT_THRESHOLD)
    parser.add_argument("--max-archive-mb", type=int, default=DEFAULT_MAX_ARCHIVE_MB)
    parser.add_argument("--archive-dir", default=str(default_archive_dir()))
    parser.add_argument(
        "--protect", action="append", default=[], help="keep this worktree and its lanes"
    )
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--check",
        action="store_true",
        help="status: exit 1 when something is due or over threshold",
    )
    args = parser.parse_args(argv)
    repo = Path(args.repo).expanduser().resolve()
    if args.command == "warn":
        return warn(repo, args.threshold)
    opts = Options(
        base=args.base,
        now=time.time() if now is None else now,
        stale_days=args.stale_days,
        grace_hours=args.grace_hours,
        max_archive_bytes=args.max_archive_mb << 20,
        roots=[],
        protected={
            form
            for p in args.protect
            for form in (Path(p).expanduser().absolute(), Path(p).expanduser().resolve())
        },
    )
    try:
        if args.command == "status":
            decisions, results = scan(repo, opts), []
        else:
            archive_root = Path(args.archive_dir).expanduser().absolute()
            decisions, results = apply(repo, opts, archive_root)
    except PruneError as error:
        print(f"prune-worktrees: {error}", file=sys.stderr)
        return 2
    if args.json:
        payload = {"decisions": [d.public() for d in decisions], "results": results}
        print(json.dumps(payload, indent=1))
    else:
        print(render(decisions, results, args.threshold))
    if any(result["action"] == "failed" for result in results):
        return 1
    if args.command == "status" and args.check:
        due = any(d.action != "keep" for d in decisions)
        return 1 if due or len(decisions) > args.threshold else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
