"""Private SQLite backup for the stopped Codex home. Unknown state is not rollback evidence."""

import os
import sqlite3
import stat
import time
from contextlib import closing
from pathlib import Path

from . import cli_store as core
from .cli_store import require

HISTORY = "thread_history_1.sqlite"
DATABASES = {
    "state_5.sqlite",
    "logs_2.sqlite",
    "goals_1.sqlite",
    "queue_1.sqlite",
    "memories_1.sqlite",
    HISTORY,
    "turn_metadata_1.sqlite",
}


def databases(home: Path, target: Path, *, seconds=45):
    core.private_dir(home)
    target.mkdir(mode=0o700)
    names = {path.name for path in home.iterdir() if path.suffix in (".sqlite", ".db", ".sqlite3")}
    require({"state_5.sqlite", HISTORY} <= names <= DATABASES, "unsupported_database")
    deadline = time.monotonic() + seconds

    def bounded(*_):
        require(time.monotonic() < deadline, "snapshot_timeout")

    for name in sorted(names):
        source = home / name
        for path in (
            source,
            home / (name + "-shm"),
            home / (name + "-wal"),
            home / (name + "-journal"),
        ):
            if os.path.lexists(path):
                info = path.lstat()
                require(
                    stat.S_ISREG(info.st_mode)
                    and info.st_nlink == 1
                    and info.st_uid == os.getuid(),
                    "unsafe_database",
                )
        destination = target / name
        destination.touch(mode=0o600, exist_ok=False)
        with (
            closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=1)) as src,
            closing(sqlite3.connect(destination)) as dst,
        ):
            src.backup(dst, pages=256, progress=bounded, sleep=0.05)
            bounded()


def sample(home: Path, target: Path, *, fixture: bool = False) -> tuple[str, Path]:
    """Copy one complete earlier conversation. No configuration, login files or live mounts."""
    import re
    import shutil

    from .codex_rollout_completion import completed_rollout_turns

    with closing(sqlite3.connect(target / "state_5.sqlite")) as db:
        rows = db.execute(
            "SELECT id,cwd,rollout_path FROM threads WHERE archived=0 ORDER BY updated_at DESC LIMIT 32"
        ).fetchall()
        for thread, cwd, source in rows:
            if not re.fullmatch(r"[a-f0-9-]{36}", thread):
                continue
            root = Path(cwd)
            rollout = Path(source)
            if fixture:
                rollout = home / rollout.relative_to("/private/.codex")
            if (
                not root.is_absolute()
                or ".." in root.parts
                or len(root.parts) < 4
                or root.parts[1] != "home"
                or root.is_relative_to(home)
                or home.is_relative_to(root)
                or not rollout.is_relative_to(home / "sessions")
                or rollout.resolve() != rollout
                or not rollout.name.endswith("-" + thread + ".jsonl")
                or not rollout.is_file()
                or rollout.stat().st_size > 16 << 20
                or not completed_rollout_turns(home, thread, cwd, require_answer=True)
            ):
                continue
            relative = rollout.relative_to(home)
            dest = target / relative
            dest.parent.mkdir(parents=True, mode=0o700)
            shutil.copyfile(rollout, dest)
            dest.chmod(0o600)
            require(
                bool(completed_rollout_turns(target, thread, cwd, require_answer=True)),
                "snapshot_rollout",
            )
            # Only this disposable copy is relocated into the namespace.
            db.execute(
                "UPDATE threads SET rollout_path=? WHERE id=?",
                (str(Path("/private/.codex") / relative), thread),
            )
            db.commit()
            return thread, root
    raise ValueError("no_compatible_sample")


def rollback_check(
    home: Path, candidate: Path, previous: Path, version: str, *, fixture: bool = False
) -> bool:
    """A new private copy on every call. Only the isolated actor ever sees its content."""
    import subprocess
    import tempfile

    from .codex_gate import command

    if not (home / HISTORY).is_file():
        return False
    with tempfile.TemporaryDirectory() as tmp:
        scratch = Path(tmp)
        target = scratch / ".codex"
        databases(home, target)
        thread, root = sample(home, target, fixture=fixture)
        args = command(candidate, previous, version, scratch)
        # Recreate an empty directory, never bind the actual project.
        index = args.index("--chdir")
        args[index:index] = ["--dir", str(root)]
        result = subprocess.run(
            [*args, thread, str(root)],
            env={},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=180,
        )
        return result.returncode == 0 and result.stdout.splitlines() == [
            b"version",
            b"fresh_history",
            b"fresh_candidate",
            b"reverse_history",
            b"fresh_reverse",
            b"fresh_previous",
            b"retained_history",
            b"passed",
        ]
