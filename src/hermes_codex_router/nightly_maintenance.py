"""Service lifecycle for a backup-bound nightly deployment.

The caller owns the deploy lock, authenticated inputs, filesystem switch and
journal. Service and SQLite checks here do not contact providers or Telegram.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import sqlite3
import struct
import subprocess
import time
from collections import Counter
from collections.abc import Callable
from contextlib import closing
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .approval_surface_state import pending_approval_waits
from .hub_config import load_hub_config
from .maintenance_window import MaintenanceWindow, Observation, Unit
from .unix_listener_custody import process_identity, verify_listener

_MONITOR_DRAIN_SECONDS = 60
_GATEWAY = "hermes-gateway.service"
_PROVISIONER = "agents-projects-hub-project-provisioner.service"
_POLLER_PREFIX = "agents-projects-hub@"
_SERVICE_PROPERTIES = ("ActiveState", "SubState", "Job", "MainPID", "ControlGroup", "InvocationID")
_MONITOR_PROPERTIES = (
    "Type",
    "Result",
    "ExecMainStatus",
    "ExecMainStartTimestampMonotonic",
    *_SERVICE_PROPERTIES,
)


class EffectNotSent(RuntimeError):
    """A local deadline or stop request prevented command dispatch."""


class NightlyMaintenance:
    def __init__(
        self,
        deploy: Any,
        runner: Callable[..., Any],
        sleep: Callable[[float], None],
        *,
        gateway_home: Path | None = None,
        manager: Any = None,
        check_budget: Callable[[str], None] = lambda _: None,
    ) -> None:
        self.deploy = deploy
        self.runner = runner
        self.sleep = sleep
        self.manager = manager if manager is not None else deploy.ServiceManager(runner)
        self.gateway_home = gateway_home
        self.check_budget = check_budget
        self.files_installing = False
        self.role = "old_runtime"
        self.cycle: MaintenanceWindow | None = None
        self.timer_cycle: MaintenanceWindow | None = None
        self.started: set[tuple[str, str]] = set()
        self.recovering = False

    def _properties(self, name: str, keys: tuple[str, ...]) -> dict[str, str]:
        output = self.runner(
            ["systemctl", "--user", "show", "--all", "--property=" + ",".join(keys), "--", name]
        ).stdout
        rows = output.splitlines()
        data = dict(row.split("=", 1) for row in rows)
        self.deploy.need(len(rows) == len(keys) and data.keys() == set(keys), "unknown unit state")
        return data

    def _observe(self, name: str) -> Observation:
        timer = name == self.timer
        keys = ("ActiveState", "SubState", "Job") if timer else _SERVICE_PROPERTIES
        info = self._properties(name, keys)
        if info["Job"]:
            return "unknown"
        if info["ActiveState"] == "active":
            if timer or (info["MainPID"].isdecimal() and int(info["MainPID"]) > 0):
                return "active"
        stopped = (info["ActiveState"], info["SubState"]) in {
            ("inactive", "dead"),
            ("failed", "failed"),
        }
        if stopped and not (timer and info["ActiveState"] == "failed"):
            if timer:
                return "inactive"
            group = info["ControlGroup"]
            if info["MainPID"] == "0" and (
                not group
                or (
                    group.startswith("/")
                    and (Path("/sys/fs/cgroup") / group[1:] / "cgroup.events").is_file()
                    and "populated 0"
                    in (Path("/sys/fs/cgroup") / group[1:] / "cgroup.events")
                    .read_text()
                    .splitlines()
                )
            ):
                return "inactive"
        return "unknown"

    def _native(self, *, check_binary: bool = False) -> dict[str, Any]:
        install = self.plan["installation"]
        unit = install["untouched_units"][0]
        manifest = json.loads(self.deploy._private_bytes(Path(install["codex_manifest"])))
        props = self.manager.identity(unit)
        self.deploy.need(props["ActiveState"] == "active", "native app-server unavailable")
        identity = process_identity(int(props["MainPID"]))
        binary = manifest["codex_binary"]
        self.deploy.need(
            identity.executable == binary["path"] and identity.uid == os.geteuid(),
            "native binary identity changed",
        )
        executable = Path("/proc") / str(identity.pid) / "exe"
        inode = executable.stat()
        if check_binary:
            with executable.open("rb") as stream:
                self.deploy.need(
                    hashlib.file_digest(stream, "sha256").hexdigest() == binary["sha256"],
                    "native binary digest changed",
                )
        path = Path(manifest["socket_path"]).resolve(strict=True)
        listener = verify_listener(path, identity)
        self.deploy.need(self.manager.identity(unit) == props, "native server changed during read")
        return {
            "identity": asdict(identity),
            "binary": [inode.st_dev, inode.st_ino, inode.st_size, inode.st_mtime_ns],
            "path": str(path),
            "listener": listener,
        }

    def _quiescent(self) -> None:
        install = self.plan["installation"]
        with closing(
            sqlite3.connect(Path(install["state_db"]).as_uri() + "?mode=ro", uri=True, timeout=5)
        ) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            self.deploy.need(
                db.execute("PRAGMA user_version").fetchone()[0] == self.plan["state_schema"],
                "state schema changed",
            )
            queries = (
                "SELECT 1 FROM provider_jobs WHERE status NOT IN "
                "('result_ready','completed','failed','cancelled','indeterminate') LIMIT 1",
                "SELECT 1 FROM agent_sessions WHERE status IN ('active','satellite') "
                "AND writer_mode!='telegram' LIMIT 1",
                "SELECT 1 FROM telegram_outbox WHERE status='sending' LIMIT 1",
            )
            busy = any(db.execute(query).fetchone() is not None for query in queries)
            approvals, unknown = pending_approval_waits(
                db, now=datetime.now(timezone.utc), selected_profile=lambda: self.profile
            )
            self.deploy.need(not (busy or approvals or unknown), "Hub work or delivery is busy")

    def _gateway_idle(self) -> None:
        home = self.gateway_home
        self.deploy.need(
            home is not None and home == home.resolve(strict=True), "Gateway home required"
        )
        assert home is not None
        props = self.manager.identity(_GATEWAY)
        pid = int(props["MainPID"])
        self.deploy.need(props["ActiveState"] == "active" and pid > 0, "Gateway identity unknown")
        deadline = time.monotonic() + 8
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(8)
            client.connect(str(home / "gateway.sock"))
            peer = client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            self.deploy.need(
                struct.unpack("3i", peer)[:2] == (pid, os.geteuid()), "Gateway peer changed"
            )
            client.sendall(b'{"verb":"active-work","id":1,"protocol":1}\n')
            response = bytearray()
            while b"\n" not in response and len(response) < 512 * 1024:
                left = deadline - time.monotonic()
                self.deploy.need(left > 0, "Gateway observation timed out")
                client.settimeout(left)
                chunk = client.recv(min(65536, 512 * 1024 - len(response)))
                if not chunk:
                    break
                response.extend(chunk)
        self.deploy.need(b"\n" in response, "incomplete Gateway observation")
        message = json.loads(response.partition(b"\n")[0])
        info = message["result"]
        self.deploy.need(
            message["ok"] is True
            and info["pid"] == pid
            and info["active_agents"] == 0
            and info["active_work"] == []
            and self.manager.identity(_GATEWAY) == props,
            "Gateway work is active or unknown",
        )
        for relative, query in (
            ("state.db", "SELECT 1 FROM session_admissions WHERE status!='terminal' LIMIT 1"),
            (
                "cron/executions.db",
                "SELECT 1 FROM executions WHERE status IN ('claimed','running') LIMIT 1",
            ),
        ):
            with closing(
                sqlite3.connect((home / relative).as_uri() + "?mode=ro", uri=True, timeout=5)
            ) as db:
                self.deploy.need(db.execute(query).fetchone() is None, "Gateway has pending work")

    def _inventory(self, plan: dict[str, Any]) -> None:
        self.plan = plan
        install = plan["installation"]
        self.timer = install["monitor_timer"]
        self.monitor = install["monitor_service"]
        self.services = tuple(plan["restart_order"])
        self.admissions = tuple(
            name
            for name in self.services
            if name in {install["controller_unit"], _PROVISIONER, _GATEWAY}
            or name.startswith(_POLLER_PREFIX)
        )
        self.consumers = tuple(name for name in self.services if name not in self.admissions)

    def _load_profile(self) -> None:
        self.profile = load_hub_config(
            Path(self.plan["installation"]["hub_config"])
        ).codex_permission_profile

    def prepare(self, plan: dict[str, Any]) -> dict[str, Any]:
        self._inventory(plan)
        self._load_profile()
        self._quiescent()
        self.native = self._native(check_binary=True)
        self.deploy.need(self._native() == self.native, "native custody changed")
        if _GATEWAY in self.admissions:
            self._gateway_idle()
        self.initial = {unit: self._observe(unit) for unit in (*self.services, self.timer)}
        self.deploy.need(
            all(self.initial[name] == "active" for name in self.services)
            and self.initial[self.timer] in {"active", "inactive"},
            "original service inventory unknown",
        )
        self._require_isolation()
        return {
            "native": self.native,
            "initial": self.initial,
            "gateway_home": str(self.gateway_home) if _GATEWAY in self.admissions else None,
        }

    def _require_isolation(self) -> None:
        current = process_identity(os.getpid()).cgroup.splitlines()
        for unit in (*self.services, self.monitor):
            group = self.manager.property(unit, "ControlGroup")
            if not group:
                self.deploy.need(self._observe(unit) == "inactive", "service cgroup unknown")
                continue
            self.deploy.need(
                group.startswith("/")
                and group != "/"
                and not any(
                    line.split(":", 2)[-1] == group
                    or line.split(":", 2)[-1].startswith(group + "/")
                    for line in current
                ),
                "executor belongs to the restart set",
            )

    def _effect(self, window: Path, effect: str, call: Callable[[], Any]) -> Any:
        self.check_budget("before:" + effect)
        try:
            return self.deploy._effect(window, effect, call, None)
        except EffectNotSent:
            self.deploy._journal(window, "nightly_effect_not_sent", effect=effect)
            raise

    def _ready(self, name: str) -> None:
        self.deploy.need(self._observe(name) == "active", "service start unconfirmed")
        if name == self.timer:
            self.deploy.need(
                self.manager.property(name, "SubState") == "waiting",
                "active timer has no scheduled trigger",
            )
            return
        runtime = self.plan[self.role]
        identity = self.deploy._verify_unit(
            name, runtime["root"], self.plan["unit_runtime_modes"][name], self.manager, self.sleep
        )
        if name == _GATEWAY:
            envi = (Path("/proc") / identity["MainPID"] / "environ").read_bytes().split(b"\0")
            root = os.fsencode(runtime["root"])
            prefix = b"HERMES_PROJECT_HUB_SOURCE="
            self.deploy.need(
                any(item == prefix + root or item.startswith(prefix + root + b"/") for item in envi)
                and self.manager.identity(name) == identity,
                "Gateway process references a different release",
            )
            return
        if name.startswith(_POLLER_PREFIX):
            return
        dbpath = Path(self.plan["installation"]["state_db"])
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            with closing(sqlite3.connect(dbpath.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
                fresh = db.execute(
                    "SELECT 1 FROM runtime_health WHERE pid=? AND release_git_sha=? "
                    "AND release_clean=1 AND julianday(heartbeat_at) >= julianday('now','-120 seconds')",
                    (int(identity["MainPID"]), runtime["git_sha"]),
                ).fetchone()
            if fresh is not None and self.manager.identity(name) == identity:
                return
            self.sleep(1)
        self.deploy.need(False, "fresh service heartbeat missing")

    def _prerequisite(self, name: str) -> None:
        self.deploy.need(self._native() == self.native, "native custody changed")
        if name in self.admissions:
            for unit in self.consumers:
                self._ready(unit)

    def _start_unit(self, window: Path, name: str) -> None:
        if self._observe(name) == "active":
            self._ready(name)
            return
        key = (name, self.role)
        self.deploy.need(
            key not in self.started and self._observe(name) == "inactive",
            "service start already attempted or state unknown",
        )
        self._prerequisite(name)

        def start_once():
            self.started.add(key)
            try:
                self.manager.start(name)
            except EffectNotSent:
                self.started.remove(key)
                raise

        self._effect(window, "start:" + self.role + ":" + name, start_once)
        self._ready(name)

    def _unit(self, window: Path, name: str) -> Unit:
        return Unit(
            name,
            name in (*self.admissions, self.timer),
            lambda: self._observe(name),
            lambda: self._effect(window, "stop:" + name, lambda: self.manager.stop(name)),
            lambda: self._start_unit(window, name),
            lambda: self._prerequisite(name),
            lambda: self._ready(name),
        )

    def _wait_for_scheduled_monitor(self) -> None:
        deadline = time.monotonic() + _MONITOR_DRAIN_SECONDS
        while True:
            self.deploy.need(
                self._observe(self.timer) == "inactive", "monitor timer is not stopped"
            )
            if self._observe(self.monitor) == "inactive":
                return
            left = deadline - time.monotonic()
            self.deploy.need(left > 0, "monitor did not become idle before timeout")
            # The executor's sleep also enforces the forward cutoff and termination request.
            self.sleep(min(1.0, left))

    def stop(self, window: Path, plan: dict[str, Any]) -> None:
        self._quiescent()
        self.deploy.need(self._native() == self.native, "native custody changed")
        if not self.recovering:
            self._verify_loaded(window, plan, "old_runtime")
        order = (*self.consumers, *self.admissions)
        self.cycle = MaintenanceWindow([self._unit(window, unit) for unit in order])
        self.timer_cycle = MaintenanceWindow([self._unit(window, self.timer)])
        self.cycle.__enter__()
        self.timer_cycle.__enter__()
        if not self.recovering:
            current = {**self.cycle.initial, **self.timer_cycle.initial}
            self.deploy.need(current == self.initial, "service inventory changed")
        self.timer_cycle.stop(self.timer)
        if not self.recovering:
            self._wait_for_scheduled_monitor()
        for name in (*reversed(self.admissions), *reversed(self.consumers)):
            self.deploy.need(
                self._observe(self.timer) == self._observe(self.monitor) == "inactive",
                "monitor or timer still active",
            )
            self._quiescent()
            if name == _GATEWAY and self.cycle.initial[name] == "active":
                self._gateway_idle()
            self.cycle.stop(name)
            self.deploy.need(self._observe(name) == "inactive", "service stop unconfirmed")
        self._quiescent()

    def _monitor(self, window: Path) -> bool:
        try:
            before = self._properties(self.monitor, _MONITOR_PROPERTIES)
            if self._observe(self.monitor) != "inactive":
                self.deploy._journal(
                    window, "nightly_monitor_incomplete", role=self.role, reason="monitor not idle"
                )
                return False
            not_before = time.monotonic_ns() // 1000
            self._effect(window, "monitor:" + self.role, lambda: self.manager.start(self.monitor))
            after = self._properties(self.monitor, _MONITOR_PROPERTIES)
            self.deploy.need(
                after["Type"] == "oneshot"
                and after["ActiveState"] == "inactive"
                and not after["Job"]
                and after["Result"] == "success"
                and after["ExecMainStatus"] == "0"
                and bool(after["InvocationID"])
                and after["InvocationID"] != before["InvocationID"]
                and int(after["ExecMainStartTimestampMonotonic"]) >= not_before,
                "fresh monitor completion unconfirmed",
            )
            self.deploy._journal(
                window,
                "nightly_monitor",
                role=self.role,
                invocation=after["InvocationID"],
                started_us=int(after["ExecMainStartTimestampMonotonic"]),
            )
            return True
        except (OSError, ValueError, subprocess.SubprocessError):
            return False

    def start(self, window: Path, plan: dict[str, Any], role: str) -> bool:
        self.role = role
        self._verify_loaded(window, plan, role)
        for name in (*self.consumers, *self.admissions):
            self._start_unit(window, name)
        ok = self._monitor(window)
        if self.initial[self.timer] == "active":
            self._start_unit(window, self.timer)
        return ok

    def recover(
        self, window: Path, metadata: dict[str, Any], fault: Callable[[str], None]
    ) -> dict[str, Any]:
        self.recovering = True
        if self.files_installing:
            return self.deploy._recover(
                window,
                metadata,
                self.manager,
                self.runner,
                self.sleep,
                fault=fault,
                maintenance=self,
            )
        try:
            self.deploy.verify_saved_plan(Path(metadata["plan_dir"]))
            self._verify_loaded(window, self.plan, "old_runtime")
            self.role = "old_runtime"
            self.deploy._guard_rollback(self.plan, self.runner)
            self._restore_cycle(window, self.cycle)
            try:
                monitor_ok = self._monitor(window)
            finally:
                self._restore_cycle(window, self.timer_cycle)
            self.deploy.need(monitor_ok, "restoration monitor incomplete")
            self.verify(window, self.plan, metadata, self.role)
            outcome = "ROLLED_BACK"
        except Exception as exc:
            self.deploy._journal(window, "nightly_recovery_error", error=type(exc).__name__)
            outcome = "RECOVERY_REQUIRED"
        self.deploy._journal(window, outcome)
        return {"id": window.name, "outcome": outcome}

    def _restore_cycle(self, window: Path, cycle: MaintenanceWindow | None) -> None:
        if cycle is not None:
            report = cycle.restore()
            self.deploy._journal(window, "nightly_restoration", restoration=asdict(report))
            self.deploy.need(report.complete, "service restoration incomplete")

    def resume_recovery(
        self,
        window: Path,
        plan: dict[str, Any],
        metadata: dict[str, Any],
        rows: list[dict[str, Any]],
        fault: Callable[[str], None],
    ) -> dict[str, Any]:
        self._inventory(plan)
        self._load_profile()
        self._require_isolation()
        baseline = metadata["nightly"]["maintenance"]
        if _GATEWAY in self.admissions:
            self.deploy.need(
                baseline["gateway_home"] == str(self.gateway_home),
                "Gateway home differs from the window",
            )
        self.initial = baseline["initial"]
        self.native = baseline["native"]
        self.deploy.need(self._native(check_binary=True) == self.native, "native custody changed")
        # Only a durable non-dispatch cancels an intent. An error, a missing
        # reply or even a successful start cannot authorize a second attempt.
        counts: Counter[str] = Counter()
        for row in rows:
            if row["phase"] == "before":
                counts[row["effect"]] += 1
            elif row["phase"] == "nightly_effect_not_sent":
                effect = row["effect"]
                self.deploy.need(counts[effect] > 0, "missing effect intent")
                counts[effect] -= 1
        attempts = {effect for effect, count in counts.items() if count}
        self.started = {
            (name, role)
            for role in ("old_runtime", "new_runtime")
            for name in (*self.services, self.timer)
            if "start:" + role + ":" + name in attempts
        }
        self.files_installing = any(row["phase"] == "nightly_cutover" for row in rows)
        # After cutover _recover starts by stopping the whole restart set.
        # Never tear down a restoration we cannot start again. Legacy unscoped
        # monitor intents cannot prove which runtime was checked.
        if attempts & {"monitor", "monitor:old_runtime"} or (
            self.files_installing and any(role == "old_runtime" for _, role in self.started)
        ):
            return {
                "id": window.name,
                "outcome": "RECOVERY_REQUIRED",
                "reason": "prior restoration attempt requires inspection; no effects repeated",
            }
        if self.files_installing:
            return self.recover(window, metadata, fault)
        self.deploy.verify_saved_plan(Path(metadata["plan_dir"]))
        self._verify_loaded(window, plan, "old_runtime")
        self.deploy.need(
            all(
                self._observe(name) == state or "stop:" + name in attempts
                for name, state in self.initial.items()
            ),
            "service inventory changed outside the interrupted window",
        )
        try:
            self.deploy._guard_rollback(plan, self.runner)
            self.deploy.need(
                self.start(window, plan, "old_runtime"), "restoration monitor incomplete"
            )
            self.verify(window, plan, metadata, "old_runtime")
            outcome = "ROLLED_BACK"
        except Exception as exc:
            self.deploy._journal(window, "nightly_recovery_error", error=type(exc).__name__)
            outcome = "RECOVERY_REQUIRED"
        self.deploy._journal(window, outcome)
        return {"id": window.name, "outcome": outcome}

    def _verify_loaded(self, window: Path, plan: dict[str, Any], role: str) -> None:
        data = json.loads(self.deploy._private_bytes(window / "metadata.json"))
        admitted = data["nightly"]["ticket"]["service_inputs"]
        label = "after" if role == "new_runtime" else "before"
        changed = {
            entry["path"]: entry[label]["sha256"]
            for entry in plan["files"]
            if entry["kind"] == "dropin" and entry[label] is not None
        }
        expected = {
            unit: {
                slot: [{**pin, "sha256": changed.get(pin["path"], pin["sha256"])} for pin in pins]
                for slot, pins in definition.items()
            }
            for unit, definition in admitted.items()
        }
        self.deploy.need(
            self.deploy._nightly_service_inputs(plan["installation"], self.runner) == expected,
            "loaded service inputs changed",
        )

    def verify(
        self, window: Path, plan: dict[str, Any], metadata: dict[str, Any], role: str
    ) -> None:
        self._inventory(plan)
        self._verify_loaded(window, plan, role)
        baseline = metadata["nightly"]["maintenance"]
        self.deploy.need(
            self._native(check_binary=True) == baseline["native"]
            and self._observe(self.timer) == baseline["initial"][self.timer],
            "native custody or timer policy changed",
        )
        monitor = self._properties(self.monitor, _MONITOR_PROPERTIES)
        rows = self.deploy._journal_rows(window / "journal.jsonl")
        fresh = [
            item for item in rows if item["phase"] == "nightly_monitor" and item["role"] == role
        ]
        self.deploy.need(
            bool(fresh)
            and monitor["Result"] == "success"
            and monitor["ExecMainStatus"] == "0"
            and monitor["Type"] == "oneshot"
            and monitor["ActiveState"] == "inactive"
            and not monitor["Job"]
            and int(monitor["ExecMainStartTimestampMonotonic"]) >= fresh[-1]["started_us"],
            "monitor result unconfirmed",
        )
        self.deploy._check_window_dependencies(plan, self.manager)
        self.role = role
        for name in self.services:
            self._ready(name)
        if baseline["initial"][self.timer] == "active":
            self._ready(self.timer)
        self.deploy._verify(
            plan[role],
            plan,
            self.manager,
            self.runner,
            metadata["untouched"],
            self.sleep,
            attempts=1,
            role=role,
            schema=plan["state_schema"],
        )
