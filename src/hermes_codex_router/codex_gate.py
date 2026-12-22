"""Release-local, network-isolated Codex transition gate. Never run a candidate on live state."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import sysconfig
import tempfile
import time
from pathlib import Path

from . import cli_store as core
from . import codex_package as npm
from .cli_store import require

STEPS = (
    "version",
    "previous_session",
    "forward_resume",
    "new_session",
    "self_resume",
    "exact_fallback",
    "interrupt",
    "overload",
    "reverse_carried",
    "reverse_new",
    "integrity",
    "passed",
)


def command(candidate: Path, previous: Path, version: str, home: Path) -> list[str]:
    core.stable(version)
    bwrap = Path("/usr/bin/bwrap")
    info = bwrap.lstat()
    require(
        stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
        "namespace_unavailable",
    )
    args = [
        str(bwrap),
        "--unshare-all",
        "--new-session",
        "--die-with-parent",
        "--cap-drop",
        "ALL",
        "--clearenv",
        "--ro-bind",
        "/usr",
        "/usr",
        "--symlink",
        "usr/bin",
        "/bin",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/lib64",
        "/lib64",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--tmpfs",
        "/run",
    ]
    for path in ("/etc/passwd", "/etc/group", "/etc/hosts"):
        args += ["--ro-bind", path, path]
    for path, target in (
        (Path(__file__).resolve().parent, "/hub/hermes_codex_router"),
        (candidate.parent.parent, "/candidate"),
        (previous.parent.parent, "/previous"),
    ):
        args += ["--ro-bind", str(path), target]
    python = Path(sys.executable).resolve()
    prefix = Path(sys.base_prefix).resolve()
    require(python.is_relative_to(prefix) and prefix != Path("/"), "invalid_interpreter")
    if not prefix.is_relative_to("/usr"):
        args += ["--ro-bind", str(prefix), str(prefix)]
    args += ["--ro-bind", sysconfig.get_path("purelib"), "/dependencies"]
    args += [
        "--bind",
        str(home),
        "/private",
        "--dir",
        "/home/example/work",
        "--chdir",
        "/home/example/work",
    ]
    for key, value in dict(
        PATH="/usr/bin:/bin",
        HOME="/private",
        CODEX_HOME="/private/.codex",
        PYTHONPATH="/hub:/dependencies",
        LANG="C.UTF-8",
        RUST_LOG="error",
        XDG_RUNTIME_DIR="/run",
        NO_PROXY="*",
        TERM="dumb",
    ).items():
        args += ["--setenv", key, value]
    return [*args, str(python), "-B", "-S", "-m", "hermes_codex_router.codex_gate_actor", version]


def run(candidate: Path, previous: Path, version: str) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        try:
            args = command(candidate, previous, version, Path(tmp))
            result = subprocess.run(
                args,
                timeout=180,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env={},
            )
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return "inconclusive"
        names = tuple(result.stdout.decode("ascii", errors="replace").splitlines())
        if not names or names != STEPS[: len(names)]:
            return "inconclusive"
        if result.returncode == 0 and names == STEPS:
            # The state here was produced solely by this namespace. Repeat the real
            # backup and resume recipe against it. Never open an installation home.
            from .codex_snapshot import rollback_check

            try:
                ok = rollback_check(
                    Path(tmp) / ".codex", candidate, previous, version, fixture=True
                )
            except (OSError, ValueError, subprocess.TimeoutExpired):
                return "inconclusive"
            return "passed" if ok else "inconclusive"
        if result.returncode != 1 or names[-1] in ("passed", "previous_session"):
            return "inconclusive"
        return names[-1]


def evidence(store: Path, release: str, obj: dict, old: dict, *, gate=run) -> dict:
    """Evidence and refusals are keyed by release, exact predecessor and exact tree."""
    require(
        len(release) == 40 and all(c in "0123456789abcdef" for c in release), "release_identity"
    )
    candidate = npm.verify(store, obj)
    previous = npm.verify(store, old) if old != obj else candidate
    name = f"{release}-{old['sha256']}-{obj['sha256']}.json"
    refusal = store / "quarantine" / name
    path = store / "pairs" / name
    identity = dict(schema=1, release=release, previous=old["sha256"], candidate=obj["sha256"])
    if os.path.lexists(refusal):
        saved = core.read(refusal)
        require(
            all(saved.get(key) == value for key, value in identity.items())
            and saved.get("outcome") == "quarantined"
            and saved.get("reason") in (*STEPS[:-1], "post_check"),
            "invalid_quarantine",
        )
        return saved
    if os.path.lexists(path):
        saved = core.read(path)
        require(
            saved == dict(identity, outcome="passed", checks=[*STEPS[:-1], "snapshot_rehearsal"]),
            "invalid_evidence",
        )
        return saved
    if gate is None:
        raise ValueError("missing_release_evidence")
    failure = gate(candidate, previous, obj["version"])
    if failure == "passed":
        saved = dict(identity, outcome="passed", checks=[*STEPS[:-1], "snapshot_rehearsal"])
        core.write(path, saved)
        return saved
    result = dict(identity, outcome="inconclusive", reason=failure, at=int(time.time()))
    if old != obj and failure in STEPS[:-1] and failure != "previous_session":
        if (
            gate(previous, previous, old["version"]) == "passed"
            and gate(candidate, previous, obj["version"]) == failure
        ):
            result.update(outcome="quarantined")
            core.write(refusal, result)
            return result
    core.write(store / "runs" / ("gate-" + name), result)
    return result
