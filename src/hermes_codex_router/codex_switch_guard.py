"""Opt-in service fences for the independent Codex switch owner (ADR 0129)."""

from __future__ import annotations

import os
import time
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path

from . import cli_store as core
from . import codex_package as npm
from .cli_store import require
from .codex_launcher import selected
from .hub_config import load_codex_worker_config
from .unix_socket_diag import query_listener, require_vfs
from .worker_drain_protocol import boot_identity, process_start_ticks
from .worker_identity import worker_instance_id

BINDING = "HUB_CODEX_LAUNCH_CONFIG"
SERVER = "agents-projects-hub-codex-app-server.service"


def binding() -> tuple[Path, Path] | None:
    if BINDING not in os.environ:
        return None
    data = core.read(Path(os.environ[BINDING]))
    store = Path(data["store"])
    core.check(store, "codex")
    return store, Path(data["manifest"])


def units(count):
    require(type(count) is int and 1 <= count <= 16, "invalid_worker_count")
    return {
        (
            "agents-projects-hub-worker@codex.service"
            if slot == 1
            else f"agents-projects-hub-codex-worker@{slot}.service"
        ): worker_instance_id("codex", slot)
        for slot in range(1, count + 1)
    }


def scope(manifest, config=None):
    if config is None:
        config = load_codex_worker_config(Path(manifest["hub_config"]))
    require(
        config.codex_permission_profile == "full"
        and config.tlive_enabled is False
        and config.manage_codex_server is False
        and config.queue_runtime == "external"
        and config.dispatch_mode == "queue"
        and "codex" in config.external_worker_agent_ids
        and str(config.state_path) == manifest["state_path"]
        and str(config.codex_socket_path) == manifest["socket_path"],
        "unsupported_scope",
    )
    return units(config.codex_worker_count)


def independent():
    require("CODEX_THREAD_ID" not in os.environ, "not_independent")
    cgroups = Path("/proc/self/cgroup").read_text()
    require(
        SERVER not in cgroups and not any(unit in cgroups for unit in units(16)), "serving_process"
    )


def idle(manifest, *, queued):
    from .codex_server_service import require_idle_state

    require_idle_state(Path(manifest["state_path"]), allow_queued_tail=queued)


def _consumer(args, manifest):
    from .codex_boot_consumers import HUB_SCRIPTS, _entry, may_consume_codex_jobs

    if not may_consume_codex_jobs(args):
        return False
    # Only the external queue form with this exact config cannot lease work.
    entry = _entry(args)
    if entry is None or entry[0] != b"program" or entry[1] not in HUB_SCRIPTS:
        return True
    words = entry[2]
    if words and words[-1] == b"":
        words = words[:-1]
    if words[:2] in (
        [b"controller", os.fsencode(manifest["hub_config"])],
        [b"serve", os.fsencode(manifest["hub_config"])],
    ):
        return not (
            len(words) == 2
            or (len(words) == 4 and words[0] == b"serve" and words[2] == b"--agent" and words[3])
        )
    return True


def inventory(store, manifest, *, server=None, stopped=False, owner=None, workers=()):
    """Do not exempt clients by name. Match the native inode even through aliases."""
    from .codex_server_service import _same_uid_processes

    paths = [Path(manifest[key]["path"]) for key in ("codex_binary", "tlive_daemon")]
    pins = set(map(os.fsencode, paths))
    paths.extend(
        tree / npm.ENTRY
        for tree in (store / "objects").iterdir()
        if core.DIGEST.fullmatch(tree.name)
    )
    artifacts = {(s.st_dev, s.st_ino) for s in map(Path.stat, paths)}
    for pid, variants, executable in _same_uid_processes(Path("/proc")):
        if int(pid) == server:
            continue
        names = [executable, *(item for args in variants for item in args[:2])]
        require(
            not any(
                os.path.basename(item).lower().startswith(b"codex")
                or b"tlive" in os.path.basename(item).lower()
                for item in names
            )
            and not any(pins.intersection(args) or b"app-server" in args for args in variants),
            "native_client",
        )
        if executable:
            try:
                st = (Path("/proc") / pid / "exe").stat()
            except (FileNotFoundError, ProcessLookupError):
                continue
            require((st.st_dev, st.st_ino) not in artifacts, "native_client")
        if stopped and int(pid) != owner and int(pid) not in workers:
            require(not any(_consumer(args, manifest) for args in variants), "worker_present")


def listener(manifest):
    path = Path(manifest["socket_path"]).resolve(strict=True)
    info = query_listener(path)
    require_vfs(info, path.stat())
    return info.kernel_inode


def _committed(store, manifest):
    if os.path.lexists(store / "active.json"):
        obj, path = selected(store, manifest)
        require(
            core.read(store / "active.json")["active"] == obj and npm.verify(store, obj) == path,
            "uncommitted_pin",
        )
    else:
        require(not Path(manifest["codex_binary"]["path"]).is_relative_to(store), "uncommitted_pin")


def _identity(pid):
    return {"pid": pid, "boot": boot_identity(), "ticks": process_start_ticks(pid)}


def require_holder(lock, pid, fd):
    require(type(pid) is int and pid > 0 and type(fd) is int and fd >= 0, "bad_holder")
    proc = Path("/proc") / str(pid)
    require((proc / "fd" / str(fd)).samefile(lock), "wrong_lock")
    rows = (proc / "fdinfo" / str(fd)).read_text().splitlines()
    require(
        any(
            row.startswith("lock:") and row.split()[2:6] == ["FLOCK", "ADVISORY", "WRITE", str(pid)]
            for row in rows
        ),
        "missing_exclusive_lock",
    )


@contextmanager
def start_permit(store, path, fd):
    """One start for the live exclusive holder. A crash leaves no reusable permission."""
    require_holder(store / "launch.lock", os.getpid(), fd)
    file = store / "start.json"
    core.write(
        file,
        dict(
            **_identity(os.getpid()),
            fd=fd,
            manifest=core.sha(path),
            pending=core.sha(store / "pending.json"),
            expires=time.monotonic() + 30,
        ),
    )
    try:
        yield
    finally:
        file.unlink(missing_ok=True)
        core.sync(store)


@contextmanager
def server_start(path, manifest):
    """Hold the ordinary lock to exec. The fenced switch never reacquires its own lock."""
    inputs = binding()
    if inputs is None:
        yield False
        return
    store, expected = inputs
    require(expected == path, "wrong_manifest")
    scope(manifest)
    pending = store / "pending.json"
    if not os.path.lexists(pending):
        with core.lock(store, exclusive=True):
            require(not os.path.lexists(pending) and core.read(path) == manifest, "changed_start")
            _committed(store, manifest)
            yield False
        return
    permit = store / "start.json"
    ticket = core.read(permit)
    require_holder(store / "launch.lock", ticket["pid"], ticket["fd"])
    require(_identity(ticket["pid"]).items() <= ticket.items(), "changed_holder")
    change = core.read(pending)["amendment"]
    require(
        ticket["pending"] == core.sha(pending)
        and ticket["manifest"] == core.sha(path)
        and ticket["manifest"] in (change["old"], change["new"])
        and change["release"] == manifest["hub_git_sha"]
        and core.read(path) == manifest
        and time.monotonic() < ticket["expires"],
        "unbound_start",
    )
    from .codex_server_service import verify_pins

    verify_pins(manifest)
    idle(manifest, queued=True)
    inventory(store, manifest, stopped=True, owner=ticket["pid"])
    require_holder(store / "launch.lock", ticket["pid"], ticket["fd"])
    permit.unlink()
    core.sync(store)
    yield True


def _proof(manifest, pid, marker):
    return dict(
        **_identity(pid),
        marker=marker,
        release=manifest["hub_git_sha"],
        listener=listener(manifest),
        binary=manifest["codex_binary"]["sha256"],
    )


@contextmanager
def worker_cycle(runtime):
    """Close the check-to-lease race. An idle poll never waits for the switch."""
    if runtime != "codex" or BINDING not in os.environ:
        yield True
        return
    inputs = binding()
    require(inputs is not None, "unbound_worker")
    assert inputs is not None
    store, _ = inputs
    with ExitStack() as held:
        try:
            held.enter_context(core.lock(store, wait=0))
        except BlockingIOError:
            yield False
            return
        yield not os.path.lexists(store / "pending.json")


def worker_start(config, supervisor, instance, marker):
    inputs = binding()
    if inputs is None:
        return
    store, path = inputs
    with core.lock(store):
        require(not os.path.lexists(store / "pending.json"), "unfinished_switch")
        manifest = core.read(path)
        require(instance in scope(manifest, config).values(), "foreign_worker")
        _committed(store, manifest)
        proof = _proof(manifest, os.getpid(), marker)
        with closing(
            supervisor.client(allow_fallback=False, deadline=time.monotonic() + 10)
        ) as client:
            require(
                client.transport_mode == "socket" and listener(manifest) == proof["listener"],
                "wrong_transport",
            )
        core.write(store / (instance + ".json"), proof)


def proven(store, manifest, instance, pid, marker):
    return core.read(store / (instance + ".json")) == _proof(manifest, pid, marker)
