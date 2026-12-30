#!/usr/bin/env python3
"""Gate an external archive consumer around a manual Hub deploy window (ADR 0127).

The consumer is configured privately as fixed argv arrays and is never named
here. The gate is model-free and never starts a deploy; it only asks the
consumer whether a migration is supported, hands it one independently observed
release once, and holds later deploys until the consumer confirms.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import select
import signal
import stat
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:
    from scripts import hub_deploy as deploy
except ImportError:  # run as `python3.12 -I scripts/hub_archive_gate.py`
    import importlib.util

    _spec = importlib.util.spec_from_file_location(
        "hub_deploy", Path(__file__).with_name("hub_deploy.py")
    )
    assert _spec is not None and _spec.loader is not None
    deploy = importlib.util.module_from_spec(_spec)
    sys.modules["hub_deploy"] = deploy
    _spec.loader.exec_module(deploy)

Refused = deploy.Refused
need = deploy.need

TIMEOUTS = {
    "migration_support": 60.0,
    "check": 180.0,
    "adopt": 300.0,
}  # a real check takes ~20 s idle
OUTPUT_LIMIT = 64 * 1024
REASON_LIMIT = 500
CONSUMER_FIELDS = {"schema_version", "migration_support", "adopt", "check"}
EXIT = {"CONFIRMED": 0, "ADMITTED": 0, "NOT_NEEDED": 0, "REFUSED": 1, "UNCONFIRMED": 2}


@dataclass(frozen=True)
class Result:
    status: str  # exited | timeout | overflow | signal
    code: int | None
    stdout: bytes


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        need(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def _no_constant(name: str) -> Any:
    raise Refused("non-JSON number " + name)


def strict_object(data: bytes) -> dict[str, Any]:
    """One JSON object: valid UTF-8, no duplicate keys, no trailing data, no NaN."""
    try:
        value = json.loads(
            data.decode("utf-8"), object_pairs_hook=_no_duplicates, parse_constant=_no_constant
        )
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise Refused("not one strict JSON object") from exc
    need(isinstance(value, dict), "not a JSON object")
    return value


def _is_int(value: object, expected: int) -> bool:
    return type(value) is int and value == expected


def load_consumer(path: Path) -> dict[str, Any]:
    """Read the private consumer description from the opened file, not from its name."""
    path = Path(path)
    need(path.is_absolute() and str(path.resolve()) == str(path), "consumer path must be canonical")
    need(
        not any(
            (parent / ".git").is_file() or (parent / ".git/HEAD").is_file()
            for parent in path.parents
        ),
        "consumer description must be outside Git",
    )
    # The directory must be the owner's own: a link or file swapped in an ancestor by
    # someone else is outside this tool's reach (ADR 0127). Non-blocking, so a FIFO
    # cannot hang the open before the type check.
    parent = path.parent.stat()
    need(
        parent.st_uid == os.geteuid() and not parent.st_mode & 0o022,
        "consumer description directory must be owned and not group or world writable",
    )
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        need(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o600,
            "consumer description must be owned and mode 0600",
        )
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(OUTPUT_LIMIT + 1)
    finally:
        os.close(fd)
    need(len(data) <= OUTPUT_LIMIT, "consumer description too large")
    config = strict_object(data)
    need(set(config) == CONSUMER_FIELDS, "invalid consumer description fields")
    need(_is_int(config["schema_version"], 1), "unsupported consumer description schema")
    for verb in ("migration_support", "adopt", "check"):
        argv = config[verb]
        need(
            isinstance(argv, list)
            and argv
            and all(isinstance(item, str) and item and "\0" not in item for item in argv),
            f"{verb} must be a non-empty argv array",
        )
        executable = Path(argv[0])
        need(
            executable.is_absolute() and executable.is_file() and os.access(executable, os.X_OK),
            f"{verb} executable must be an absolute executable file",
        )
    return config


def _environment() -> dict[str, str]:
    env = {"PATH": "/usr/bin:/bin", "LANG": "C"}
    for key in ("HOME", "XDG_RUNTIME_DIR"):
        if key in os.environ:
            env[key] = os.environ[key]
    return env


def run_consumer(argv: list[str], timeout: float, keep_fds: tuple[int, ...] = ()) -> Result:
    """Run one consumer command: no shell, no stdin, bounded time and output.

    Never raises. ``not_started`` proves the command did not run (exec failed); every
    other non-``exited`` status means it may have acted. ``keep_fds`` are inherited, so a
    gate lock stays held for as long as the command lives, even if the gate dies.
    """
    try:
        proc = subprocess.Popen(  # noqa: S603 - fixed argv array from a private description
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=_environment(),
            start_new_session=True,
            close_fds=True,
            pass_fds=keep_fds,
        )
    except OSError:
        return Result("not_started", None, b"")
    status = "exited"
    code: int | None = None
    buffer = bytearray()
    deadline = time.monotonic() + timeout
    try:
        assert proc.stdout is not None
        fd = proc.stdout.fileno()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                status = "timeout"
                break
            ready, _, _ = select.select([fd], [], [], min(remaining, 0.25))
            if not ready:
                continue
            chunk = os.read(fd, 8192)
            if not chunk:
                break
            buffer += chunk
            if len(buffer) > OUTPUT_LIMIT:
                status = "overflow"
                break
        if status == "exited" and not _finished(proc.pid, deadline):
            status = "timeout"  # the reply is complete but the command did not finish in time
    except OSError:
        status = "error"
    finally:
        # Kill the group BEFORE reaping the leader: while it is an unreaped zombie its PID
        # cannot be reused, so the signal can never reach an unrelated process group.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            proc.stdout.close()  # type: ignore[union-attr]
        except OSError:
            pass
        try:
            code = proc.wait(timeout=5)
        except (subprocess.TimeoutExpired, OSError):
            code = None
    if status == "exited" and (code is None or code < 0):
        status = "signal"
    return Result(status, code if status == "exited" else None, bytes(buffer))


def _finished(pid: int, deadline: float) -> bool:
    """Wait until the direct child has exited, without reaping it."""
    while True:
        if os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)


def _body(result: Result) -> dict[str, Any] | None:
    """The JSON body, only for a process that really exited with a code."""
    if result.status != "exited" or result.code is None:
        return None
    try:
        return strict_object(result.stdout)
    except Refused:
        return None


def _reason(body: dict[str, Any] | None) -> str | None:
    reason = None if body is None else body.get("reason")
    return reason[:REASON_LIMIT] if isinstance(reason, str) else None


def _now() -> str:
    return datetime.now(UTC).isoformat()


# --- state under ops_dir/archive-gate -------------------------------------------------------


def _gate_dir(installation: dict[str, Any]) -> Path:
    path = Path(installation["ops_dir"]) / deploy.ARCHIVE_GATE_DIR
    try:
        path.mkdir(mode=0o700)
    except FileExistsError:
        pass
    # Every call, not only the creating one: a gate that died after mkdir must not leave
    # the name unsynced for the next call to build on.
    deploy._sync_dir(path.parent)
    info = path.lstat()
    need(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o700,
        "archive gate directory must be private",
    )
    return path


@contextmanager
def _gate_lock(installation: dict[str, Any]):
    fd = os.open(
        _gate_dir(installation) / "gate.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
    )
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise Refused("another archive gate call is running") from exc
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _deploy_lock(installation: dict[str, Any]):
    try:
        with deploy._lock(installation):
            yield
    except BlockingIOError as exc:
        raise Refused("deploy lock is busy") from exc


def _hold_path(installation: dict[str, Any]) -> Path:
    return _gate_dir(installation) / "hold.json"


def _read_hold(installation: dict[str, Any]) -> dict[str, Any] | None:
    path = _hold_path(installation)
    if not os.path.lexists(path):  # a dangling link is still a damaged hold
        return None
    try:
        return strict_object(deploy._private_bytes(path))
    except (Refused, OSError):
        return {"state": "unreadable"}


def _write_hold(installation: dict[str, Any], hold: dict[str, Any]) -> None:
    path = _hold_path(installation)
    if not os.path.lexists(path):
        # Only classify the hold. This tag cannot grant admission or release
        # a writer. Publish before hold.json, including before a window exists.
        tag = path.with_name("personal-hold.kind")
        need(not os.path.lexists(tag), "missing personal hold requires inspection")
        if hold.get("state") == "personal":
            deploy._atomic_file(tag, b"personal", 0o600)
    deploy._atomic_file(path, deploy.canonical_document(hold) + b"\n", 0o600)


def _clear_hold(installation: dict[str, Any]) -> None:
    path = _hold_path(installation)
    tag = path.with_name("personal-hold.kind")
    if os.path.lexists(tag):
        # Only the verified personal path reaches this point with a tag.
        # Leave the native hold visible to legacy readers until the last unlink.
        deploy._atomic_file(tag, None, 0o600)
    deploy._atomic_file(path, None, 0o600)


def _require_generic(installation, hold):
    need(
        (hold is None or hold.get("state") != "personal")
        and not os.path.lexists(_hold_path(installation).with_name("personal-hold.kind")),
        "use the personal window supervisor",
    )


def consumer_id(consumer: dict[str, Any]) -> str:
    """Identity of the consumer a hold and a dispatch belong to: its three argv arrays."""
    keys = ("migration_support", "adopt", "check")
    return _sha256(deploy.canonical_document({key: consumer[key] for key in keys}))


def _dispatch_path(
    installation: dict[str, Any], consumer: dict[str, Any], observation: dict[str, str]
) -> Path:
    key = _sha256(
        deploy.canonical_document({"observation": observation, "consumer": consumer_id(consumer)})
    )
    return _gate_dir(installation) / f"dispatch-{key}.json"


def _record_dispatch(
    installation: dict[str, Any], consumer: dict[str, Any], observation: dict[str, str]
) -> Path:
    """Create the replay guard, exclusively and durably, before the consumer can run.

    It outlives the hold: a confirmed adoption must not be repeated by repeating the command.
    """
    path = _dispatch_path(installation, consumer, observation)
    data = deploy.canonical_document(
        {"observation": observation, "consumer": consumer_id(consumer), "at": _now()}
    )
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        raise Refused("this release was already handed over; resolve it with verify") from None
    with os.fdopen(fd, "wb") as stream:
        stream.write(data + b"\n")
        stream.flush()
        os.fsync(stream.fileno())
    deploy._sync_dir(path.parent)
    return path


def _receipt(installation: dict[str, Any], verb: str, document: dict[str, Any]) -> str:
    path = _gate_dir(installation) / f"receipt-{time.time_ns()}-{verb}.json"
    data = deploy.canonical_document({"verb": verb, "recorded_at": _now(), **document}) + b"\n"
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    deploy._sync_dir(path.parent)
    return str(path)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --- Hub-side identity ----------------------------------------------------------------------


def window_identity(installation: dict[str, Any]) -> dict[str, str]:
    """What Hub itself records for the newest accepted window and its effective manifest."""
    status = deploy.window_status(installation)
    need(status is not None and status["state"] == "ACCEPTED", "the newest window is not accepted")
    assert status is not None
    need("config_drift" not in status, "installed config differs from its manifest")
    need("manifest" in status, "no effective manifest for the newest window")
    _, _, plan = deploy._accepted_window(installation)
    manifest = Path(status["manifest"])
    return {
        "window": status["id"],
        "git_sha": plan["new_runtime"]["git_sha"],
        "manifest_path": str(manifest),
        "manifest_sha256": _sha256(deploy._private_bytes(manifest)),
    }


def _observation(git_sha: str, manifest: str, sha256: str) -> dict[str, str]:
    need(deploy._HEX.fullmatch(sha256) is not None, "manifest digest must be 64 hex digits")
    need(len(git_sha) == 40 and set(git_sha) <= set("0123456789abcdef"), "invalid revision")
    return {"git_sha": git_sha, "manifest_path": manifest, "manifest_sha256": sha256}


def _same(identity: dict[str, str], observation: dict[str, str]) -> bool:
    return all(identity[key] == value for key, value in observation.items())


def _check_confirms(result: Result, observation: dict[str, str]) -> bool:
    body = _body(result)
    if body is None or result.code != 0:
        return False
    release = body.get("verified_release")
    if not isinstance(release, dict):
        return False
    manifest = release.get("manifest")
    return (
        _is_int(body.get("format"), 1)
        and body.get("state") == "ready"
        and body.get("inputs") == "match"
        and body.get("nightly_pending") is False
        and isinstance(manifest, dict)
        and release.get("git_sha") == observation["git_sha"]
        and manifest.get("path") == observation["manifest_path"]
        and manifest.get("sha256") == observation["manifest_sha256"]
    )


# --- verbs ----------------------------------------------------------------------------------


def preflight(
    installation: dict[str, Any], consumer: dict[str, Any], plan_dir: Path
) -> dict[str, Any]:
    """Advisory: does the consumer's CURRENT pin support the plan's schema transition?"""
    plan = deploy.verify_saved_plan(plan_dir, check_live=False)
    need(
        deploy.source_installation(plan) == installation, "the plan belongs to another installation"
    )
    target = plan["state_schema"]
    source = plan.get("state_schema_before", target)
    if source == target:
        return {"outcome": "NOT_NEEDED", "reason_code": "same_schema"}
    result = run_consumer(
        [*consumer["migration_support"], str(source), str(target)], TIMEOUTS["migration_support"]
    )
    body = _body(result)
    valid = (
        body is not None
        and _is_int(body.get("format"), 1)
        and _is_int(body.get("source"), source)
        and _is_int(body.get("target"), target)
        and isinstance(body.get("supported"), bool)
    )
    if valid and result.code == 0 and body is not None and body["supported"] is True:
        return {"outcome": "ADMITTED", "reason_code": "supported", "from": source, "to": target}
    if valid and result.code == 1 and body is not None and body["supported"] is False:
        return {"outcome": "REFUSED", "reason_code": "not_supported", "from": source, "to": target}
    return {
        "outcome": "UNCONFIRMED",
        "reason_code": "unusable_answer",
        "from": source,
        "to": target,
    }


def _commit(
    installation: dict[str, Any],
    consumer: dict[str, Any],
    observation: dict[str, str],
    hold: dict[str, Any] | None,
) -> tuple[str, str, dict[str, Any]]:
    """Run the final check, then clear or update the hold for the still-current identity."""
    result = run_consumer(consumer["check"], TIMEOUTS["check"])
    confirmed = _check_confirms(result, observation)
    body = _body(result)
    detail = {
        "check_status": result.status,
        "check_code": result.code,
        "check_state": None if body is None else body.get("state"),
        "check_inputs": None if body is None else body.get("inputs"),
        "check_reason": _reason(body),
    }
    try:
        lock = _deploy_lock(installation)
        lock.__enter__()
    except Refused:
        return "UNCONFIRMED", "deploy_lock_busy", detail  # the hold stays; verify again later
    try:
        try:
            current = _same(window_identity(installation), observation)
        except (Refused, OSError, ValueError):
            current = False
        latest = _read_hold(installation)
        if hold is not None and (latest is None or latest.get("generation") != hold["generation"]):
            return "UNCONFIRMED", "hold_changed", detail
        if not current:
            if hold is not None:
                _write_hold(installation, {**hold, "state": "stale_identity"})
            return "UNCONFIRMED", "identity_changed", detail
        if confirmed:
            if hold is not None:
                _clear_hold(installation)
            return "CONFIRMED", "ready_and_matching", detail
        if hold is not None:
            _write_hold(installation, {**hold, "state": "check_failed"})
        return "UNCONFIRMED", "check_not_confirming", detail
    finally:
        lock.__exit__(None, None, None)


def adopt(
    installation: dict[str, Any], consumer: dict[str, Any], observation: dict[str, str]
) -> dict[str, Any]:
    """Hand one observed release to the consumer at most once; hold deploys until confirmed."""
    with _gate_lock(installation) as lock_fd:
        need(_read_hold(installation) is None, "a hold exists; resolve it with verify, no retry")
        with _deploy_lock(installation):
            deploy._unfinished(installation)
            identity = window_identity(installation)
            need(_same(identity, observation), "observation differs from Hub's window record")
            need(  # before the hold: a refused repeat must leave no hold behind
                not os.path.lexists(_dispatch_path(installation, consumer, observation)),
                "this release was already handed over; resolve it with verify",
            )
            hold = {
                "schema_version": 1,
                "state": "attempted",
                "generation": time.time_ns(),
                "window": identity["window"],
                "observation": observation,
                "consumer": consumer_id(consumer),
            }
            _write_hold(installation, hold)  # durable before the consumer can run
            dispatch = _record_dispatch(installation, consumer, observation)
        started = _now()
        result = run_consumer(
            [
                *consumer["adopt"],
                "--observed-release",
                observation["git_sha"],
                observation["manifest_path"],
                observation["manifest_sha256"],
            ],
            TIMEOUTS["adopt"],
            keep_fds=(lock_fd,),  # the lock outlives a dead gate for as long as the command lives
        )
        if result.status == "not_started":  # exec failed: proven not to have acted
            dispatch.unlink()
            _clear_hold(installation)
            raise Refused("the consumer command could not be started")
        body = _body(result)
        known = body is not None and _is_int(body.get("format"), 1)
        state = body.get("state") if known and body is not None else None
        detail: dict[str, Any] = {
            "started_at": started,
            "adopt_status": result.status,
            "adopt_code": result.code,
            "adopt_state": state,
            "adopt_reason": _reason(body),
        }
        if result.code == 0 and state in ("adopted", "current"):
            outcome, code, extra = _commit(installation, consumer, observation, hold)
            detail.update(extra)
        elif result.code == 1 and state == "refused" and result.status == "exited":
            outcome, code = "REFUSED", "consumer_refused"
            _write_hold(installation, {**hold, "state": "refused"})
        else:
            outcome, code = "UNCONFIRMED", "adopt_outcome_unknown"
            _write_hold(installation, {**hold, "state": "unconfirmed"})
        receipt = _receipt(
            installation,
            "adopt",
            {"outcome": outcome, "reason_code": code, "observation": observation, **detail},
        )
        return {
            "outcome": outcome,
            "reason_code": code,
            "window": identity["window"],
            "receipt": receipt,
        }


def verify(
    installation: dict[str, Any], consumer: dict[str, Any], observation: dict[str, str]
) -> dict[str, Any]:
    """Run the consumer's check only; the sole way to resolve a hold. Never repairs or retries."""
    with _gate_lock(installation):
        hold = _read_hold(installation)
        _require_generic(installation, hold)
        need(
            hold is None or hold.get("observation") == observation,
            "the hold belongs to another observation",
        )
        need(
            hold is None or hold.get("consumer") == consumer_id(consumer),
            "the hold belongs to another consumer",
        )
        if hold is None:
            window_identity(installation)  # must still be accepted and readable
        outcome, code, detail = _commit(installation, consumer, observation, hold)
        receipt = _receipt(
            installation,
            "verify",
            {"outcome": outcome, "reason_code": code, "observation": observation, **detail},
        )
        return {"outcome": outcome, "reason_code": code, "receipt": receipt}


def supersede(installation: dict[str, Any], note: str) -> dict[str, Any]:
    """Owner-authorized, audited removal of an obsolete hold. Never silent, never aged out."""
    need(0 < len(note) <= REASON_LIMIT, "a short note is required")
    with _gate_lock(installation):
        hold = _read_hold(installation)
        need(hold is not None, "there is no hold")
        _require_generic(installation, hold)
        receipt = _receipt(installation, "supersede", {"note": note, "superseded_hold": hold})
        _clear_hold(installation)
    return {"outcome": "SUPERSEDED", "receipt": receipt}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("verb", choices=("preflight", "adopt", "verify", "supersede"))
    parser.add_argument("--installation", required=True)
    parser.add_argument("--consumer")
    parser.add_argument("--plan")
    parser.add_argument("--observed-release")
    parser.add_argument("--manifest")
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--note")
    parser.add_argument("--owner-authorized", action="store_true")
    args = parser.parse_args(argv)
    try:
        installation = deploy.load_installation(Path(args.installation))
        if args.verb == "supersede":
            need(args.owner_authorized and args.note, "supersede needs --owner-authorized --note")
            result = supersede(installation, args.note)
        else:
            need(args.consumer, "--consumer is required")
            consumer = load_consumer(Path(args.consumer))
            if args.verb == "preflight":
                need(args.plan, "preflight requires --plan")
                result = preflight(installation, consumer, Path(args.plan))
            else:
                need(
                    args.observed_release and args.manifest and args.manifest_sha256,
                    f"{args.verb} requires --observed-release, --manifest and --manifest-sha256",
                )
                observation = _observation(
                    args.observed_release, args.manifest, args.manifest_sha256
                )
                run = adopt if args.verb == "adopt" else verify
                result = run(installation, consumer, observation)
        print(json.dumps(result))
        return EXIT.get(result["outcome"], 0)
    except (Refused, OSError, ValueError) as exc:
        print("Refused: " + str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
