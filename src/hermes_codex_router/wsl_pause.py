"""Pause Hub for a host (WSL) restart and verify it afterwards; model-free.

``drain`` waits until Hub is quiet, arms an automatic resume, then stops the
monitor timer and every ``restart_order`` unit in reverse order (controller,
that is Telegram intake, first). Before each stop it waits again until work
admitted earlier has finished. If Hub does not become quiet in time it starts
everything it stopped and refuses. ``resume`` starts the units again and is
idempotent. ``check`` only reads whether a drain would start now. ``verify`` checks the restarted host against the drain receipt.

Nothing survives the host restart except the receipt: enabled units start at
boot, and the automatic resume (a transient timer) only covers a pause that is
never followed by a restart. Exit codes: 0 done, 1 verification failed or
error, 2 refused with Hub running as before, 3 Hub left partly stopped.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from hermes_codex_router.approval_surface_state import pending_approval_waits
from hermes_codex_router.hub_config import load_hub_config
from hermes_codex_router.nightly_maintenance import NightlyMaintenance

GATEWAY = "hermes-gateway.service"
SENDER = "agents-projects-hub-sender.service"
RESUME_UNIT = "agents-projects-hub-wsl-resume"
# Same work, writers and sends as the pre-window quiescence gate.
BUSY_QUERIES = (
    "SELECT 1 FROM provider_jobs WHERE status NOT IN "
    "('result_ready','completed','failed','cancelled','indeterminate') LIMIT 1",
    "SELECT 1 FROM agent_sessions WHERE status IN ('active','satellite') "
    "AND writer_mode!='telegram' LIMIT 1",
    "SELECT 1 FROM telegram_outbox WHERE status='sending' LIMIT 1",
)
# An answer due soon defers the pause for at most DUE_GRACE seconds: the sender
# may hold it behind an earlier answer of its topic. It stays queued over the
# restart and is sent afterwards.
DUE_QUERY = (
    "SELECT 1 FROM telegram_outbox WHERE status='pending' "
    "AND attempt_count < 20 AND available_at <= ? LIMIT 1"
)
DUE_HORIZON = 120
DUE_GRACE = 120
SETTLE = 10
POLL = 2
EXIT_OK, EXIT_FAILED, EXIT_REFUSED, EXIT_PARTIAL = 0, 1, 2, 3


class Refused(RuntimeError):
    """Hub did not become quiet; nothing is left stopped."""


def need(ok: object, message: str) -> None:
    if not ok:
        raise Refused(message)


class Host:
    """systemd user manager, clock and state reads; replaced in tests."""

    def __init__(self, installation: dict[str, Any]) -> None:
        self.installation = installation
        self.profile = load_hub_config(Path(installation["hub_config"])).codex_permission_profile

    def run(self, *argv: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        return subprocess.run(argv, check=check, text=True, capture_output=True, timeout=120)

    def identity(self, unit: str) -> dict[str, str]:
        out = self.run(
            "systemctl",
            "--user",
            "show",
            "-p",
            "ActiveState",
            "-p",
            "MainPID",
            "-p",
            "Environment",
            "--",
            unit,
        ).stdout
        return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)

    def state(self, unit: str) -> str:
        return self.identity(unit)["ActiveState"]

    def stop(self, unit: str) -> None:
        self.run("systemctl", "--user", "stop", "--", unit)

    def start(self, unit: str) -> None:
        self.run("systemctl", "--user", "start", "--", unit)

    def arm_resume(self, seconds: int, argv: list[str]) -> None:
        self.disarm_resume()
        self.run(
            "systemd-run",
            "--user",
            "--collect",
            f"--unit={RESUME_UNIT}",
            f"--on-active={seconds}",
            "--timer-property=AccuracySec=1s",
            "--",
            *argv,
        )

    def disarm_resume(self) -> None:
        for suffix in (".timer", ".service"):
            self.run("systemctl", "--user", "stop", "--", RESUME_UNIT + suffix, check=False)
            self.run("systemctl", "--user", "reset-failed", "--", RESUME_UNIT + suffix, check=False)

    def resume_armed(self) -> bool:
        return self.state(RESUME_UNIT + ".timer") in ("active", "activating")

    def upgrade_running(self) -> bool:
        out = self.run(
            "systemctl",
            "--user",
            "list-units",
            "--no-legend",
            "--plain",
            "--state=active,activating",
            "hub-upgrade-*",
        ).stdout
        return bool(out.strip())

    def status(self) -> dict[str, Any]:
        cli = Path(sys.executable).with_name("agents-projects-hub")
        return json.loads(self.run(str(cli), "status", self.installation["hub_config"]).stdout)

    def boot_id(self) -> str:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()

    def now(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def approvals(self, db: sqlite3.Connection) -> bool:
        waits, unknown = pending_approval_waits(
            db, now=datetime.now(timezone.utc), selected_profile=lambda: self.profile
        )
        return bool(waits) or bool(unknown)

    def gateway_idle(self) -> None:
        env = dict(
            item.split("=", 1)
            for item in self.identity(GATEWAY).get("Environment", "").split()
            if "=" in item
        )
        home = env.get("HERMES_HOME")
        need(home, "Gateway home unknown")
        deploy = type("Deploy", (), {"need": staticmethod(need)})
        NightlyMaintenance(
            deploy, self.run, self.sleep, gateway_home=Path(home), manager=self
        )._gateway_idle()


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
    host: Host,
    state_db: str,
    deadline: float,
    *,
    gateway: bool,
    settle: float = SETTLE,
    due_blocks: bool = True,
) -> bool:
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
        if not current and now - idle_since >= settle:
            return True
        host.sleep(min(POLL, max(0.0, deadline - now)))
    return False


def stop_order(installation: dict[str, Any]) -> list[str]:
    return [installation["monitor_timer"], *reversed(installation["restart_order"])]


def write_receipt(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".receipt-")
    with os.fdopen(fd, "w") as handle:
        json.dump(value, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def counters(status: dict[str, Any]) -> dict[str, Any]:
    reliability = status["reliability"]
    revision = status["runtime_health"]["deployment_revision"]
    return {
        "git_sha": revision.get("git_sha"),
        "revision_status": revision.get("status"),
        **{
            key: reliability.get(key)
            for key in (
                "queued_work",
                "pending_delivery",
                "unknown_delivery",
                "unknown_progress_delivery",
                "unresolved_uncertain_execution",
                "stalled_provider_work",
            )
        },
    }


def resume(host: Host, installation: dict[str, Any], *, from_timer: bool = False) -> int:
    failed = []
    for unit in [*installation["restart_order"], installation["monitor_timer"]]:
        try:
            if host.state(unit) != "active":
                host.start(unit)
            if host.state(unit) != "active":
                failed.append(unit)
        except (OSError, subprocess.SubprocessError, KeyError):
            failed.append(unit)
    if not failed and not from_timer:  # The timer's own run must not stop itself.
        host.disarm_resume()
    print(json.dumps({"outcome": "RESUMED" if not failed else "RESUME_FAILED", "failed": failed}))
    return EXIT_OK if not failed else EXIT_PARTIAL


def drain(
    host: Host,
    installation: dict[str, Any],
    receipt: Path,
    *,
    wait_seconds: int,
    resume_after: int,
    resume_argv: list[str],
) -> int:
    order = stop_order(installation)
    state_db = installation["state_db"]
    started = datetime.now(timezone.utc).isoformat()
    try:
        need(not host.resume_armed(), "a pause is already in progress")
        need(not host.upgrade_running(), "a Hub upgrade is running")
        need(all(host.state(unit) == "active" for unit in order), "a Hub unit is not active")
    except (OSError, subprocess.SubprocessError, KeyError) as exc:
        raise Refused(f"preflight unreadable: {type(exc).__name__}") from exc
    deadline = host.now() + wait_seconds
    if not wait_quiet(host, state_db, deadline, gateway=True):
        raise Refused("Hub did not become quiet before the deadline")
    try:
        before = counters(host.status())
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        raise Refused(f"status unreadable: {type(exc).__name__}") from exc
    host.arm_resume(resume_after, resume_argv)
    stopped: list[str] = []
    try:
        for unit in order:
            gateway = unit == GATEWAY
            if unit != installation["monitor_timer"]:
                need(
                    host.state(installation["monitor_service"]) != "active"
                    or wait_monitor(host, installation, deadline),
                    "monitor still running",
                )
                # Intake is closed from the controller on: work admitted earlier
                # only has to finish; answers due soon must leave before the sender stops.
                need(
                    wait_quiet(
                        host,
                        state_db,
                        deadline,
                        gateway=gateway,
                        settle=0,
                        due_blocks=unit == SENDER,
                    ),
                    f"work did not finish before stopping {unit}",
                )
            host.stop(unit)
            stopped.append(unit)
            need(host.state(unit) in ("inactive", "failed"), f"{unit} did not stop")
    except Exception as exc:  # Whatever happened, put back what was stopped.
        restored = resume(host, installation) == EXIT_OK
        write_receipt(
            receipt,
            {
                "outcome": "REFUSED" if restored else "PARTIAL",
                "reason": str(exc),
                "started_at": started,
                "stopped_then_restarted": stopped,
            },
        )
        return EXIT_REFUSED if restored else EXIT_PARTIAL
    write_receipt(
        receipt,
        {
            "outcome": "STOPPED",
            "started_at": started,
            "stopped_at": datetime.now(timezone.utc).isoformat(),
            "boot_id": host.boot_id(),
            "units": order,
            "before": before,
            "resume_after_seconds": resume_after,
        },
    )
    return EXIT_OK


def wait_monitor(host: Host, installation: dict[str, Any], deadline: float) -> bool:
    while host.now() < deadline:
        if host.state(installation["monitor_service"]) != "active":
            return True
        host.sleep(POLL)
    return False


def verify(host: Host, installation: dict[str, Any], receipt: Path, wait_seconds: int) -> int:
    data = json.loads(receipt.read_text())
    if data.get("outcome") != "STOPPED":
        print(json.dumps({"outcome": "NO_PAUSE", "receipt": data.get("outcome")}))
        return EXIT_FAILED
    deadline = host.now() + wait_seconds
    problems: list[str] = ["not checked"]
    while True:
        units = [*installation["restart_order"], installation["monitor_timer"]]
        try:
            problems = [f"{unit} not active" for unit in units if host.state(unit) != "active"]
            after = None if problems else counters(host.status())
        except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
            problems, after = [f"state unreadable: {type(exc).__name__}"], None
        if after is not None:
            before = data["before"]
            if after["revision_status"] != "converged" or after["git_sha"] != before["git_sha"]:
                problems.append("revision not converged on the paused revision")
            for key in ("unresolved_uncertain_execution", "stalled_provider_work"):
                if after[key]:
                    problems.append(f"{key}={after[key]}")
            for key in ("unknown_delivery", "unknown_progress_delivery"):
                if (after[key] or 0) > (before[key] or 0):
                    problems.append(f"{key} grew {before[key]}->{after[key]}")
        if not problems or host.now() >= deadline:
            break
        host.sleep(5)
    result = {
        "outcome": "VERIFIED" if not problems else "VERIFY_FAILED",
        "problems": problems,
        "host_restarted": host.boot_id() != data["boot_id"],
    }
    write_receipt(receipt.with_name("verify.json"), result)
    print(json.dumps(result))
    return EXIT_OK if not problems else EXIT_FAILED


def check(host: Host, installation: dict[str, Any]) -> int:
    """Read-only: would a drain start now? Stops nothing."""
    units = [*installation["restart_order"], installation["monitor_timer"]]
    inactive = [unit for unit in units if host.state(unit) != "active"]
    try:
        current = activity(host, installation["state_db"])
        if current != "busy" and GATEWAY in installation["restart_order"]:
            host.gateway_idle()
    except (Refused, OSError, sqlite3.Error, ValueError, KeyError) as exc:
        current = f"busy ({exc})"
    result = {
        "activity": current,
        "inactive_units": inactive,
        "pause_armed": host.resume_armed(),
        "counters": counters(host.status()),
    }
    print(json.dumps(result, sort_keys=True))
    return (
        EXIT_OK if current is None and not inactive and not result["pause_armed"] else EXIT_REFUSED
    )


def main(
    argv: list[str] | None = None, host_factory: Callable[[dict[str, Any]], Host] = Host
) -> int:
    parser = argparse.ArgumentParser(prog="agents-projects-hub-wsl-pause", description=__doc__)
    parser.add_argument("command", choices=("check", "drain", "resume", "verify"))
    parser.add_argument("--installation", type=Path, required=True)
    parser.add_argument("--wait-seconds", type=int, default=1800)
    parser.add_argument("--resume-after-seconds", type=int, default=5400)
    parser.add_argument("--from-timer", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    installation = json.loads(args.installation.read_text())
    receipt = Path(installation["ops_dir"]) / "wsl-pause" / "receipt.json"
    host = host_factory(installation)
    if args.command == "check":
        return check(host, installation)
    if args.command == "resume":
        return resume(host, installation, from_timer=args.from_timer)
    if args.command == "verify":
        return verify(host, installation, receipt, min(args.wait_seconds, 900))
    if (
        not 60 <= args.wait_seconds <= 3600
        or not args.wait_seconds < args.resume_after_seconds <= 6 * 3600
    ):
        parser.error("need 60 <= wait < resume-after <= 21600 seconds")
    resume_argv = [
        sys.executable,
        "-I",
        "-B",
        str(Path(__file__).resolve()),
        "resume",
        "--installation",
        str(args.installation.resolve()),
        "--from-timer",
    ]
    try:
        code = drain(
            host,
            installation,
            receipt,
            wait_seconds=args.wait_seconds,
            resume_after=args.resume_after_seconds,
            resume_argv=resume_argv,
        )
    except Refused as exc:
        write_receipt(
            receipt, {"outcome": "REFUSED", "reason": str(exc), "stopped_then_restarted": []}
        )
        code = EXIT_REFUSED
    print(receipt.read_text().strip())
    return code


if __name__ == "__main__":
    raise SystemExit(main())
