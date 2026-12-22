"""Independent systemd user operations for an inactive Codex store. No host command."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from . import cli_store as core
from . import codex_package as npm
from . import codex_snapshot
from . import codex_switch_guard as guard
from .cli_store import require
from .codex_rpc import RpcError
from .codex_server_service import verify_manifest
from .codex_switch_guard import SERVER
from .state_connection import connect_existing
from .state_errors import StateError
from .supervisor import AppServerError, CodexAppServerSupervisor


def control(action, unit):
    require(
        unit in (SERVER, *guard.units(16)) and action in ("show", "start", "stop"), "foreign_unit"
    )
    options = (
        ["--property=ActiveState,MainPID,SubState,Result,LoadState,ControlGroup"]
        if action == "show"
        else []
    )
    return subprocess.run(
        ["/usr/bin/systemctl", "--user", action, unit, *options],
        check=True,
        timeout={"show": 5, "start": 315, "stop": 45}[action],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    ).stdout


def _empty_group(group):
    # A released group has no path. Otherwise the v2 recursive populated
    # bit also covers descendants which remain after the main PID died.
    if not group:
        return
    require(group.startswith("/") and ".." not in Path(group).parts, "invalid_cgroup")
    root = Path("/sys/fs/cgroup")
    require((root / "cgroup.controllers").is_file(), "missing_cgroup_v2")
    path = root / group.lstrip("/")
    try:
        events = (path / "cgroup.events").read_text()
    except FileNotFoundError:
        require(not path.exists(), "unknown_cgroup")
        return
    require(
        dict(row.split() for row in events.splitlines()).get("populated") == "0", "populated_unit"
    )


def unit_state(unit):
    props = dict(row.split("=", 1) for row in control("show", unit).splitlines())
    pid = int(props["MainPID"])
    state = props["ActiveState"]
    if pid == 0:
        _empty_group(props["ControlGroup"])
    if (
        props["LoadState"] == "loaded"
        and state == props["SubState"] == "failed"
        and pid == 0
        and props["Result"] in ("exit-code", "signal", "core-dump")
    ):
        # A failed candidate exited. A timeout or a remaining main PID proves no such thing.
        return "inactive", 0
    require(
        props["LoadState"] == "loaded"
        and props["Result"] == "success"
        and (
            (state == "active" and pid > 1 and props["SubState"] == "running")
            or (state == "inactive" and pid == 0 and props["SubState"] == "dead")
        ),
        "uncertain_unit",
    )
    return state, pid


def stop(unit):
    state, pid = unit_state(unit)
    if state == "inactive":
        return
    control("stop", unit)
    require(
        unit_state(unit) == ("inactive", 0) and not Path(f"/proc/{pid}").exists(),
        "stop_unconfirmed",
    )


def _server(manifest):
    state, pid = unit_state(SERVER)
    require(state == "active", "server_down")
    proc = Path("/proc") / str(pid)
    require(
        proc.stat().st_uid == os.getuid()
        and (proc / "exe").samefile(manifest["codex_binary"]["path"])
        and (proc / "cmdline").read_bytes().split(b"\0")[1:]
        == [b"app-server", b"--listen", b"unix://", b""],
        "wrong_server",
    )
    sock = f"socket:[{guard.listener(manifest)}]"
    require(any(os.readlink(path) == sock for path in (proc / "fd").iterdir()), "wrong_listener")
    return pid


class Services:
    """Only configured worker slots and the exact independent server may change state."""

    def __init__(self, store: Path, path: Path, release: str, *, deploy_fd: int):
        self.deploy_fd = deploy_fd
        self.stop_requested = False
        self.store, self.path, self.release = store, path, release
        self.workers = guard.scope(self._manifest())

    def transaction(self, window):
        """For an independent, deploy-locked release driver. No automatic activation."""
        from .codex_switch import Transaction
        from .release_identity import CURRENT_RELEASE

        require(
            CURRENT_RELEASE.verified and CURRENT_RELEASE.git_sha == self.release, "wrong_release"
        )
        require(
            window.parent == self.store.parent
            and window.name.startswith("window-")
            and self.store.name == "codex-cli-store",
            "foreign_window",
        )
        return Transaction(self.store, self.path, window, self.release, self)

    def _manifest(self):
        guard.independent()
        guard.require_holder(self.store.parent / "deploy.lock", os.getpid(), self.deploy_fd)
        require(guard.binding() == (self.store, self.path), "wrong_binding")
        manifest = core.read(self.path)
        require(manifest["hub_git_sha"] == self.release, "wrong_release")
        return manifest

    def _current(self):
        manifest = self._manifest()
        require(guard.scope(manifest) == self.workers, "scope_changed")
        return manifest

    def _pending(self):
        manifest = self._current()
        record = core.read(self.store / "pending.json")
        change = record["amendment"]
        require(
            record["workers"] == list(self.workers)
            and change["release"] == self.release
            and core.sha(self.path) in (change["old"], change["new"]),
            "changed_binding",
        )
        return manifest

    def worker_ready(self, unit, *, idle):
        manifest = self._current()
        state, pid = unit_state(unit)
        if state != "active":
            return False
        db, _ = connect_existing(
            Path(manifest["state_path"]), writable=False, state_error=StateError
        )
        with closing(db):
            db.row_factory = sqlite3.Row
            row = db.execute(
                """SELECT * FROM runtime_health WHERE component='provider_worker'
                AND runtime='codex' AND agent_id='codex' AND instance_id=? AND pid=?
                AND release_git_sha=? AND release_clean=1 AND error_code IS NULL""",
                (self.workers[unit], pid, self.release),
            ).fetchone()
        return (
            row is not None
            and (not idle or row["activity_state"] == "idle")
            and 0
            <= (
                datetime.now(timezone.utc) - datetime.fromisoformat(row["heartbeat_at"])
            ).total_seconds()
            <= 30
            and guard.proven(
                self.store, manifest, self.workers[unit], pid, row["process_start_marker"]
            )
            and unit_state(unit) == ("active", pid)
        )

    def preflight(self, old):
        try:
            manifest = self._current()
            require(manifest["codex_binary"]["sha256"] == old["entry_sha256"], "wrong_seed")
            guard.idle(manifest, queued=False)
            self.verify_server(manifest)
            workers = set()
            for unit in self.workers:
                state, pid = unit_state(unit)
                if (
                    state != "active"
                    or pid in workers
                    or not self.worker_ready(unit, idle=True)
                    or unit_state(unit) != (state, pid)
                ):
                    return []
                workers.add(pid)
            guard.inventory(
                self.store, manifest, server=_server(manifest), workers=workers, stopped=True
            )
            guard.idle(manifest, queued=False)
            return list(self.workers)
        except (
            OSError,
            ValueError,
            TypeError,
            AppServerError,
            RpcError,
            subprocess.SubprocessError,
        ):
            return []

    def stop_workers(self, workers):
        manifest = self._pending()
        require(list(self.workers) == workers, "changed_workers")
        guard.idle(manifest, queued=True)
        for unit in workers:
            stop(unit)
        guard.idle(manifest, queued=True)

    def retained_server(self):
        # Never reinterpret an uncertain stop as a successful return to service.
        return not self.stop_requested and unit_state(SERVER)[0] == "active"

    def stop_server(self):
        manifest = self._pending()
        guard.idle(manifest, queued=True)
        require(all(unit_state(unit) == ("inactive", 0) for unit in self.workers), "worker_present")
        if unit_state(SERVER)[0] == "active":
            verify_manifest(manifest)
            guard.inventory(self.store, manifest, server=_server(manifest), stopped=True)
            self.stop_requested = True
            stop(SERVER)
        guard.inventory(self.store, manifest, stopped=True)

    def check_state(self, old, new):
        manifest = self._pending()
        require(unit_state(SERVER) == ("inactive", 0), "server_present")
        require(not os.path.lexists(manifest["socket_path"]), "socket_remains")
        guard.inventory(self.store, manifest, stopped=True)
        return codex_snapshot.rollback_check(
            Path(manifest["codex_home"]),
            npm.verify(self.store, new),
            npm.verify(self.store, old),
            new["version"],
        )

    def ensure_server(self, manifest, *, lock_fd):
        require(
            manifest == self._pending() and unit_state(SERVER) == ("inactive", 0), "unsafe_start"
        )
        guard.idle(manifest, queued=True)
        guard.inventory(self.store, manifest, stopped=True)
        with guard.start_permit(self.store, self.path, lock_fd):
            control("start", SERVER)
            require(not os.path.lexists(self.store / "start.json"), "unused_permit")

    def verify_server(self, manifest):
        require(manifest == self._current(), "changed_manifest")
        verify_manifest(manifest)
        pid = _server(manifest)
        expected = manifest["codex_binary"]
        objects = [
            npm.record(self.store, p.stem) for p in (self.store / "candidates").glob("*.json")
        ]
        versions = [obj["version"] for obj in objects if obj["entry_sha256"] == expected["sha256"]]
        require(len(versions) == 1, "unknown_version")
        supervisor = CodexAppServerSupervisor(
            Path(manifest["socket_path"]), manage_process=False, permission_profile="full"
        )
        deadline = time.monotonic() + 15
        try:
            with closing(supervisor.client(allow_fallback=False, deadline=deadline)) as peer:
                require(
                    peer.transport_mode == "socket" and peer.server_version == versions[0],
                    "unexpected_handshake",
                )
                peer.list_models(deadline=deadline)
                require(_server(manifest) == pid, "changed_server")
        finally:
            supervisor.stop()

    def ensure_worker(self, unit, revision):
        self._current()
        receipt = core.read(self.store / "service.json")
        require(
            receipt["workers"] == list(self.workers)
            and receipt["release"] == self.release
            and receipt["manifest"] == core.sha(self.path),
            "changed_service_receipt",
        )
        require(
            revision == self.release
            and unit in self.workers
            and not os.path.lexists(self.store / "pending.json"),
            "worker_fenced",
        )
        if unit_state(unit)[0] == "inactive":
            control("start", unit)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if self.worker_ready(unit, idle=False):
                return
            time.sleep(0.25)
        raise ValueError("worker_unconfirmed")
