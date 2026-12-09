"""Pause Hub for a host (WSL) restart and verify it afterwards; model-free.

``check`` only reads whether a drain would start now. ``drain`` takes the
release lock, waits until Hub is quiet, arms an automatic resume bound to a
new pause ID, then stops the monitor timer and every ``restart_order`` unit in
reverse order (controller, that is Telegram intake, first). Before each stop it
waits until work admitted earlier has finished, and after the last stop it
checks that nothing was interrupted. On any failure it starts Hub again and
refuses. ``resume`` starts Hub again and is idempotent. ``verify`` checks the
restarted host against the pause receipt.

Nothing survives the host restart except the receipt: enabled units start at
boot, and the automatic resume (a transient timer) only covers a pause that is
never followed by a restart. The caller must shut the host down before the
receipt's ``shutdown_before``. Exit codes: 0 done, 1 verification failed or
error, 2 refused with Hub running, 3 Hub may be left partly stopped.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from hermes_codex_router.approval_surface_state import pending_approval_waits
from hermes_codex_router.hub_config import load_hub_config
from hermes_codex_router.nightly_maintenance import NightlyMaintenance

GATEWAY = "hermes-gateway.service"
SENDER = "agents-projects-hub-sender.service"
RESUME_UNIT = "agents-projects-hub-wsl-resume-"
# Same work, writers and sends as the pre-window quiescence gate.
BUSY_QUERIES = (
    "SELECT 1 FROM provider_jobs WHERE status NOT IN "
    "('result_ready','completed','failed','cancelled','indeterminate') LIMIT 1",
    "SELECT 1 FROM agent_sessions WHERE status IN ('active','satellite') "
    "AND writer_mode!='telegram' LIMIT 1",
    "SELECT 1 FROM telegram_outbox WHERE status='sending' LIMIT 1",
)
# An answer due soon defers a stop for at most DUE_GRACE seconds: the sender
# may hold it behind an earlier answer of its topic. It stays queued over the
# restart and is sent afterwards. Answers due later cannot be claimed while
# the sender is being stopped.
DUE_QUERY = (
    "SELECT 1 FROM telegram_outbox WHERE status='pending' "
    "AND attempt_count < 20 AND available_at <= ? LIMIT 1"
)
DUE_HORIZON = 120
DUE_GRACE = 120
SETTLE = 10
POLL = 2
UNIT_SETTLE = 60
# The caller needs this much time between a successful drain and the automatic
# resume to shut the host down; shutdown_before keeps SHUTDOWN_MARGIN in hand.
MIN_HANDOFF = 900
SHUTDOWN_MARGIN = 300
COUNTERS = (
    "queued_work",
    "pending_delivery",
    "unknown_delivery",
    "unknown_progress_delivery",
    "unresolved_uncertain_execution",
    "stalled_provider_work",
)
# Gateway records of work in progress, as the release window reads them.
GATEWAY_WORK = (
    ("state.db", "SELECT 1 FROM session_admissions WHERE status!='terminal' LIMIT 1"),
    (
        "cron/executions.db",
        "SELECT 1 FROM executions WHERE status IN ('claimed','running') LIMIT 1",
    ),
)
PAUSED = ("PAUSING", "STOPPED")
EXIT_OK, EXIT_FAILED, EXIT_REFUSED, EXIT_PARTIAL = 0, 1, 2, 3


class Refused(RuntimeError):
    """The pause cannot proceed."""


def need(ok: object, message: str) -> None:
    if not ok:
        raise Refused(message)


class Host:
    """systemd user manager, clock and state reads; replaced in tests."""

    def __init__(self, installation: dict[str, Any]) -> None:
        self.installation = installation
        self.profile = load_hub_config(Path(installation["hub_config"])).codex_permission_profile

    def run(self, *argv: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        return subprocess.run(
            argv, check=check, text=True, capture_output=True, timeout=120, env=env
        )

    def identity(self, unit: str) -> dict[str, str]:
        out = self.run(
            "systemctl", "--user", "show", "-p", "ActiveState", "-p", "MainPID",
            "-p", "Job", "-p", "Environment", "--", unit,
        ).stdout  # fmt: skip
        return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)

    def state(self, unit: str) -> str:
        return self.identity(unit)["ActiveState"]

    def settled_stopped(self, unit: str) -> bool:
        props = self.identity(unit)
        return props["ActiveState"] in ("inactive", "failed") and not props.get("Job")

    def stop(self, unit: str) -> None:
        self.run("systemctl", "--user", "stop", "--", unit)

    def start(self, unit: str) -> None:
        self.run("systemctl", "--user", "start", "--", unit)

    def arm_resume(self, name: str, seconds: int, argv: list[str]) -> None:
        self.run(
            "systemd-run", "--user", "--collect", f"--unit={name}", f"--on-active={seconds}",
            "--timer-property=AccuracySec=1s", "--", *argv,
        )  # fmt: skip

    def disarm_resume(self, name: str) -> None:
        self.run("systemctl", "--user", "stop", "--", name + ".timer", check=False)

    def upgrade_running(self) -> bool:
        out = self.run(
            "systemctl", "--user", "list-units", "--no-legend", "--plain",
            "--state=active,activating", "hub-upgrade-*",
        ).stdout  # fmt: skip
        return bool(out.strip())

    def status(self) -> dict[str, Any]:
        cli = Path(sys.executable).with_name("agents-projects-hub")
        return json.loads(self.run(str(cli), "status", self.installation["hub_config"]).stdout)

    def boot_id(self) -> str:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()

    def now(self) -> float:
        return time.monotonic()

    def wall(self) -> float:
        return time.time()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def approvals(self, db: sqlite3.Connection) -> bool:
        waits, unknown = pending_approval_waits(
            db, now=datetime.now(timezone.utc), selected_profile=lambda: self.profile
        )
        return bool(waits) or bool(unknown)

    def gateway_home(self) -> Path:
        env = dict(
            item.split("=", 1)
            for item in self.identity(GATEWAY).get("Environment", "").split()
            if "=" in item
        )
        home = env.get("HERMES_HOME")
        need(home, "Gateway home unknown")
        return Path(str(home))

    def gateway_idle(self) -> None:
        deploy = type("Deploy", (), {"need": staticmethod(need)})
        NightlyMaintenance(
            deploy, self.run, self.sleep, gateway_home=self.gateway_home(), manager=self
        )._gateway_idle()

    def gateway_pending(self) -> bool:
        """Durable Gateway work left behind, read after the Gateway stopped."""
        home = self.gateway_home()
        for relative, query in GATEWAY_WORK:
            uri = (home / relative).as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=10)) as db:
                if db.execute(query).fetchone() is not None:
                    return True
        return False


@contextmanager
def flock(path: Path, *, wait: float = 0) -> Iterator[None]:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise Refused(f"{path.name} is held by another operation") from None
                time.sleep(1)
        yield
    finally:
        os.close(fd)


def activity(host: Host, state_db: str) -> str | None:
    """'busy' while the gate would refuse, 'due' while only answers are about to be sent."""
    soon = (datetime.now(timezone.utc) + timedelta(seconds=DUE_HORIZON)).isoformat()
    with closing(sqlite3.connect(Path(state_db).as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")  # One snapshot for jobs, writers, sends and approvals.
        if any(db.execute(query).fetchone() is not None for query in BUSY_QUERIES):
            return "busy"
        if host.approvals(db):
            return "busy"
        return "due" if db.execute(DUE_QUERY, (soon,)).fetchone() is not None else None


def wait_quiet(
    host: Host, state_db: str, deadline: float, *, gateway: bool, settle: float = SETTLE,
    due_blocks: bool = True,
) -> bool:  # fmt: skip
    idle_since = due_since = None
    while host.now() < deadline:
        try:
            current = activity(host, state_db)
            if current != "busy" and gateway:
                host.gateway_idle()
        except (Refused, OSError, sqlite3.Error, ValueError, KeyError):
            current = "busy"  # Unknown is busy; the deadline bounds the wait.
        now = host.now()
        if now >= deadline:
            break
        if current == "due" and not due_blocks:
            current = None
        if current != "due":
            due_since = None
        elif due_since is None:
            due_since = now
        elif now - due_since >= DUE_GRACE:
            current = None
        if current:
            idle_since = None
        elif idle_since is None:
            idle_since = now
        if idle_since is not None and now - idle_since >= settle:
            return True
        host.sleep(min(POLL, max(0.0, deadline - now)))
    return False


def hub_units(installation: dict[str, Any]) -> list[str]:
    return [*installation["restart_order"], installation["monitor_timer"]]


def stop_order(installation: dict[str, Any]) -> list[str]:
    return [installation["monitor_timer"], *reversed(installation["restart_order"])]


def pause_dir(installation: dict[str, Any]) -> Path:
    return Path(installation["ops_dir"]) / "wsl-pause"


def read_receipt(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}


def write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    with os.fdopen(fd, "w") as handle:
        json.dump(value, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def counters(status: dict[str, Any]) -> dict[str, Any]:
    reliability = status["reliability"]
    revision = status["runtime_health"]["deployment_revision"]
    result = {"git_sha": revision.get("git_sha"), "revision_status": revision.get("status")}
    for key in COUNTERS:
        result[key] = reliability[key]
        need(type(result[key]) is int, f"counter {key} missing")
    sha = result["git_sha"]
    need(isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha), "revision missing")
    return result


def start_all(host: Host, installation: dict[str, Any]) -> list[str]:
    """Start every Hub unit (idempotent); return those not confirmed active."""
    for unit in hub_units(installation):
        try:
            host.start(unit)  # Replaces a stop job a timed-out stop may have left queued.
        except (OSError, subprocess.SubprocessError):
            pass
    deadline = host.now() + UNIT_SETTLE
    while True:
        failed = []
        for unit in hub_units(installation):
            try:
                if host.state(unit) != "active":
                    failed.append(unit)
            except (OSError, subprocess.SubprocessError, KeyError):
                failed.append(unit)
        if not failed or host.now() >= deadline:
            return failed
        host.sleep(POLL)


def wait_stopped(host: Host, unit: str) -> bool:
    deadline = host.now() + UNIT_SETTLE
    while not host.settled_stopped(unit):
        if host.now() >= deadline:
            return False
        host.sleep(POLL)
    return True


def preflight(host: Host, installation: dict[str, Any]) -> None:
    receipt = read_receipt(pause_dir(installation) / "receipt.json")
    need(receipt.get("outcome") not in PAUSED, "a pause is already in progress")
    need(not host.upgrade_running(), "a Hub upgrade is running")
    need(
        all(host.state(unit) == "active" for unit in hub_units(installation)),
        "a Hub unit is not active",
    )


def drain(
    host: Host, installation: dict[str, Any], *, wait_seconds: int, resume_after: int,
    resume_argv: list[str],
) -> int:  # fmt: skip
    directory = pause_dir(installation)
    state_db = installation["state_db"]
    with flock(directory / "lock"), flock(Path(installation["ops_dir"]) / "deploy.lock"):
        try:
            preflight(host, installation)
            deadline = host.now() + wait_seconds
            need(
                wait_quiet(host, state_db, deadline, gateway=True),
                "Hub did not become quiet in time",
            )
            before = counters(host.status())
        except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
            raise Refused(f"preflight unreadable: {type(exc).__name__}") from exc
        pause_id = uuid.uuid4().hex[:12]
        timer = RESUME_UNIT + pause_id
        armed = host.now()  # The timer counts elapsed time too.
        try:
            host.arm_resume(timer, resume_after, [*resume_argv, "--pause-id", pause_id])
        except (OSError, subprocess.SubprocessError) as exc:
            # Nothing is stopped yet and no receipt exists: refuse as a structured result
            # instead of a traceback, and drop a half-created timer if there is one.
            try:
                host.disarm_resume(timer)
            except (OSError, subprocess.SubprocessError):
                pass
            raise Refused(f"could not arm the resume timer: {type(exc).__name__}") from exc
        stopped: list[str] = []
        pausing = {"outcome": "PAUSING", "pause_id": pause_id, "resume_unit": timer}
        try:
            # From here the timer resumes Hub even if this process dies.
            write_json(directory / "receipt.json", pausing)
            for unit in stop_order(installation):
                if unit != installation["monitor_timer"]:
                    need(
                        wait_stopped(host, installation["monitor_service"]), "monitor still running"
                    )
                    # Intake is closed from the controller on: work admitted earlier
                    # only has to finish; due answers must leave before the sender stops.
                    need(
                        wait_quiet(host, state_db, deadline, gateway=unit == GATEWAY, settle=0,
                                   due_blocks=unit == SENDER),
                        f"work did not finish before stopping {unit}",
                    )  # fmt: skip
                stopped.append(unit)
                host.stop(unit)
                need(wait_stopped(host, unit), f"{unit} did not stop")
            need(activity(host, state_db) != "busy", "work was interrupted by the stop")
            if GATEWAY in installation["restart_order"]:
                need(not host.gateway_pending(), "Gateway work was interrupted by the stop")
            left = resume_after - (host.now() - armed)
            need(left >= MIN_HANDOFF, "too little time left before auto-resume")
            shutdown_within = int(left - SHUTDOWN_MARGIN)
            receipt = {
                **pausing, "outcome": "STOPPED",
                "stopped_at": datetime.now(timezone.utc).isoformat(), "boot_id": host.boot_id(),
                "units": stop_order(installation), "before": before,
                "shutdown_within_seconds": shutdown_within,
                "shutdown_before": datetime.fromtimestamp(host.wall() + shutdown_within, timezone.utc).isoformat(),
            }  # fmt: skip
            write_json(directory / "receipt.json", receipt)
        except BaseException as exc:  # Whatever happened, put Hub back.
            failed = start_all(host, installation)
            if not failed:  # Otherwise the PAUSING receipt keeps the timer's resume armed.
                host.disarm_resume(timer)
                try:
                    write_json(directory / "receipt.json", {**pausing, "outcome": "RESTORED"})
                except OSError:
                    pass  # A later drain refuses until a manual resume clears it.
            result = {
                "outcome": "REFUSED" if not failed else "PARTIAL", "reason": str(exc)[:300],
                "pause_id": pause_id, "stopped_then_restarted": stopped, "not_active": failed,
            }  # fmt: skip
            try:
                write_json(directory / "drain-refused.json", result)
            finally:
                print(json.dumps(result, sort_keys=True))
            return EXIT_REFUSED if not failed else EXIT_PARTIAL
    print(json.dumps(receipt, sort_keys=True))
    return EXIT_OK


def resume(
    host: Host, installation: dict[str, Any], *, pause_id: str | None = None,
    from_timer: bool = False,
) -> int:  # fmt: skip
    directory = pause_dir(installation)
    with flock(directory / "lock", wait=900):  # A running drain finishes or restores first.
        receipt = read_receipt(directory / "receipt.json")
        current = receipt.get("outcome") in PAUSED
        if pause_id is not None and not (current and receipt.get("pause_id") == pause_id):
            print(json.dumps({"outcome": "NOTHING_TO_RESUME", "pause_id": pause_id}))
            return EXIT_OK
        failed = start_all(host, installation)
        if not failed and current:
            if not from_timer:  # The timer's own run must not stop itself.
                host.disarm_resume(receipt["resume_unit"])
            write_json(directory / "receipt.json", {**receipt, "outcome": "RESUMED"})
    print(
        json.dumps({"outcome": "RESUMED" if not failed else "RESUME_FAILED", "not_active": failed})
    )
    return EXIT_OK if not failed else EXIT_PARTIAL


def verify(host: Host, installation: dict[str, Any], wait_seconds: int) -> int:
    directory = pause_dir(installation)
    with flock(directory / "lock", wait=60):
        receipt = read_receipt(directory / "receipt.json")
        if receipt.get("outcome") != "STOPPED":
            print(json.dumps({"outcome": "NO_PAUSE", "receipt": receipt.get("outcome")}))
            return EXIT_FAILED
        deadline = host.now() + wait_seconds
        while True:
            problems = check_restarted(host, installation, receipt)
            if not problems or host.now() >= deadline:
                break
            host.sleep(5)
        result = {"outcome": "VERIFIED" if not problems else "VERIFY_FAILED", "problems": problems,
                  "pause_id": receipt["pause_id"]}  # fmt: skip
        write_json(directory / "verify.json", result)
        if not problems:
            write_json(directory / "receipt.json", {**receipt, "outcome": "VERIFIED"})
    print(json.dumps(result, sort_keys=True))
    return EXIT_OK if not problems else EXIT_FAILED


def check_restarted(host: Host, installation: dict[str, Any], receipt: dict[str, Any]) -> list[str]:
    problems = []
    if host.boot_id() == receipt["boot_id"]:
        problems.append("host was not restarted since the drain")
    if receipt["units"] != stop_order(installation):
        problems.append("Hub unit inventory changed since the drain")
    try:
        problems += [
            f"{u} not active" for u in hub_units(installation) if host.state(u) != "active"
        ]
        if problems:
            return problems
        after, before = counters(host.status()), receipt["before"]
    except (Refused, OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        return [*problems, f"state unreadable: {type(exc).__name__}: {str(exc)[:120]}"]
    if after["revision_status"] != "converged" or after["git_sha"] != before["git_sha"]:
        problems.append("revision not converged on the paused revision")
    for key in ("unresolved_uncertain_execution", "stalled_provider_work"):
        if after[key]:
            problems.append(f"{key}={after[key]}")
    for key in ("unknown_delivery", "unknown_progress_delivery"):
        if after[key] > before[key]:
            problems.append(f"{key} grew {before[key]}->{after[key]}")
    return problems


def check(host: Host, installation: dict[str, Any]) -> int:
    """Read-only: would a drain start now? Stops nothing."""
    result: dict[str, Any] = {}
    try:
        preflight(host, installation)
        with flock(Path(installation["ops_dir"]) / "deploy.lock"):
            pass  # A release holding it would make drain refuse.
        current = activity(host, installation["state_db"])
        if current != "busy" and GATEWAY in installation["restart_order"]:
            host.gateway_idle()
        result["counters"] = counters(host.status())
    except (
        Refused,
        OSError,
        subprocess.SubprocessError,
        sqlite3.Error,
        ValueError,
        KeyError,
    ) as exc:
        current = f"refused: {exc}"
    result["activity"] = current
    print(json.dumps(result, sort_keys=True))
    return EXIT_OK if current is None else EXIT_REFUSED


def main(
    argv: list[str] | None = None, host_factory: Callable[[dict[str, Any]], Host] = Host
) -> int:
    parser = argparse.ArgumentParser(prog="agents-projects-hub-wsl-pause", description=__doc__)
    parser.add_argument("command", choices=("check", "drain", "resume", "verify"))
    parser.add_argument("--installation", type=Path, required=True)
    parser.add_argument("--wait-seconds", type=int, default=1800)
    parser.add_argument("--resume-after-seconds", type=int, default=5400)
    parser.add_argument("--pause-id", help=argparse.SUPPRESS)
    parser.add_argument("--from-timer", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.command == "drain" and not (
        60 <= args.wait_seconds <= 3600
        and args.wait_seconds + MIN_HANDOFF + 600 <= args.resume_after_seconds <= 6 * 3600
    ):
        parser.error("need 60 <= wait <= 3600 and wait + 1500 <= resume-after <= 21600 seconds")
    installation = json.loads(args.installation.read_text())
    host = host_factory(installation)
    try:
        if args.command == "check":
            return check(host, installation)
        if args.command == "resume":
            return resume(host, installation, pause_id=args.pause_id, from_timer=args.from_timer)
        if args.command == "verify":
            return verify(host, installation, min(args.wait_seconds, 900))

        def terminated(_signum: int, _frame: object) -> None:
            raise SystemExit("drain terminated")  # Lets drain put Hub back.

        for number in (signal.SIGTERM, signal.SIGHUP):  # e.g. the caller's session ends
            signal.signal(number, terminated)
        resume_argv = [
            sys.executable, "-I", "-B", str(Path(__file__).resolve()), "resume",
            "--installation", str(args.installation.resolve()), "--from-timer",
        ]  # fmt: skip
        return drain(host, installation, wait_seconds=args.wait_seconds,
                     resume_after=args.resume_after_seconds, resume_argv=resume_argv)  # fmt: skip
    except Refused as exc:  # Raised only before any effect.
        print(json.dumps({"outcome": "REFUSED", "reason": str(exc)}))
        return EXIT_REFUSED


if __name__ == "__main__":
    raise SystemExit(main())
