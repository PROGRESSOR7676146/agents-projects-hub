"""Opt-in interface for a qualified archive runner and its independent recovery service.

The runner supplies the same fixed consumer, exact request and finite budgets in both
processes. Only the forward service calls execute. A restart always calls watch.
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import stat
import subprocess
import time
from contextlib import closing
from pathlib import Path

from hermes_codex_router.nightly_maintenance import NightlyMaintenance
from hermes_codex_router.runtime_health import CONTROLLER_INSTANCE_ID
from hermes_codex_router.unix_listener_custody import process_identity
from scripts import hub_archive_gate as gate
from scripts import hub_deploy_nightly as nightly

deploy = nightly.deploy
ticket = nightly.ticket
need = deploy.need
PENDING = "AWAITING_ARCHIVE"
UNKNOWN = "INSPECTION_REQUIRED"
EXECUTOR_KEYS = (
    "Id",
    "Restart",
    "InvocationID",
    "ControlGroup",
    "MainPID",
    "ActiveState",
    "SubState",
    "Job",
    "ControlPID",
)
POLLERS = "agents-projects-hub@"


def executor_identity(maintenance, unit):
    """The supervised executor is a dedicated non-restarting systemd service."""
    need(re.fullmatch(r"[a-zA-Z0-9_.@-]+\.service", unit), "invalid executor")
    props = maintenance._properties(unit, EXECUTOR_KEYS)
    me = process_identity(os.getpid())
    group = props["ControlGroup"]
    need(
        props["Id"] == unit
        and props["Restart"] == "no"
        and not props["Job"]
        and props["ActiveState"] == "active"
        and props["SubState"] == "running"
        and props["MainPID"] == str(me.pid)
        and props["ControlPID"] == "0"
        and re.fullmatch("[a-f0-9]{32}", props["InvocationID"])
        and group.startswith("/")
        and group != "/"
        and me.cgroup == "0::" + group,
        "independent executor identity unconfirmed",
    )
    return dict(unit=unit, boot=me.boot_id, group=group, invocation=props["InvocationID"])


def executor_settled(maintenance, owner):
    """A dead client alone cannot prove that its children or systemd jobs have ended."""
    unit = owner["unit"]
    props = maintenance._properties(unit, EXECUTOR_KEYS)
    if not (
        process_identity(os.getpid()).boot_id == owner["boot"]
        and props["Id"] == unit
        and props["Restart"] == "no"
        and not props["Job"]
        and props["InvocationID"] in ("", owner["invocation"])
        and props["ControlGroup"] in ("", owner["group"])
        and props["MainPID"] == props["ControlPID"] == "0"
        and (props["ActiveState"], props["SubState"])
        in {("inactive", "dead"), ("failed", "failed")}
    ):
        return False
    group = Path("/sys/fs/cgroup") / owner["group"].lstrip("/")
    try:
        events = (group / "cgroup.events").read_text().splitlines()
    except FileNotFoundError:
        # A collected service may have lost the whole cgroup, never just the evidence.
        Path("/sys/fs/cgroup/cgroup.controllers").stat()
        if os.path.lexists(group):
            return False
    else:
        if "populated 0" not in events:
            return False
    if any(
        maintenance._observe(name) == "unknown"
        for name in (*maintenance.services, maintenance.monitor, maintenance.timer)
    ):
        return False
    return maintenance._properties(unit, EXECUTOR_KEYS) == props


def _save(path, value):
    deploy._atomic_file(path, deploy.canonical_document(value), 0o600)


def _read(path):
    return gate.strict_object(deploy._private_bytes(path))


def _marker(db):
    return Path(str(db) + ".hold-ingress")


def _identity(path):
    info = path.lstat()
    need(
        stat.S_ISREG(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o600
        and info.st_nlink == 1,
        "unsafe ingress hold",
    )
    return [info.st_dev, info.st_ino, info.st_ctime_ns]


def holds_descriptor(pid, pin):
    for entry in (Path("/proc") / str(pid) / "fd").iterdir():
        try:
            info = entry.stat()
        except FileNotFoundError:
            continue
        if [info.st_dev, info.st_ino] == pin[:2]:
            return True
    return False


def fresh_poll(db, pid, sha, since):
    """Only a successful Telegram poll by this Controller, after release, proves admission."""
    with closing(sqlite3.connect(Path(db).as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
        return (
            conn.execute(
                """SELECT 1 FROM runtime_health WHERE component='controller' AND instance_id=?
               AND pid=? AND release_git_sha=? AND release_clean=1
               AND transport_consecutive_failures=0
               AND julianday(transport_success_at) >= julianday(?, 'unixepoch')
               AND julianday(transport_success_at) BETWEEN julianday('now','-60 seconds')
                   AND julianday('now') AND heartbeat_at >= transport_success_at""",
                (CONTROLLER_INSTANCE_ID, pid, sha, since),
            ).fetchone()
            is not None
        )


def _poller_paths(plan, databases):
    """The archive retains old cursors even after serve switches to the shared queue."""
    inst = plan["installation"]
    hub = deploy._hub_entry(plan)
    raw = deploy._file_bytes(Path(inst["hub_config"]))
    need(
        raw is not None
        and hashlib.sha256(raw).hexdigest() == hub["before"]["sha256"] == hub["after"]["sha256"],
        "polling configuration changed",
    )
    config = deploy._config_object(raw)
    chats = config.get("personal_chats", [])
    need(isinstance(chats, list), "invalid personal registrations")
    # The ticket already validated the config. Use those same pinned bytes even
    # during interrupted recovery, when the loaded ExecStart may still be mixed.
    registered = {
        chat["agent_id"]
        for chat in chats
        if isinstance(chat, dict) and isinstance(chat.get("agent_id"), str)
    }
    legacy = {
        agent["agent_id"]
        for agent in config["agents"]
        if agent["runtime"] in {"opencode", "antigravity", "gemini"}
        and not agent.get("managed_externally", False)
    }
    need(len(registered) == len(chats), "duplicate personal registration")
    shared = Path(inst["state_db"])
    expected = {"shared": str(shared)}
    readers = {inst["controller_unit"]: str(shared)}
    direct = set()
    for unit in plan["restart_order"]:
        if not unit.startswith(POLLERS):
            continue
        agent = unit.removeprefix(POLLERS).removesuffix(".service")
        need(agent not in direct and unit.endswith(".service"), "duplicate or invalid poller")
        direct.add(agent)
        path = shared.with_name(f"{shared.stem}-{agent}-dm{shared.suffix}")
        personal = agent in registered
        separate = agent != "codex" and not personal
        need(not separate or agent in legacy, "unsupported direct poller")
        if separate or (personal and agent in legacy and os.path.lexists(path)):
            expected[agent + "-dm"] = str(path)
        readers[unit] = str(path if separate else shared)
    need(
        registered <= direct and {key: db["path"] for key, db in databases.items()} == expected,
        "incomplete polling inventory",
    )
    return readers


def _pollers(plan, runner, databases):
    """Check the effective service commands separately from the pinned database assignments."""
    inst = plan["installation"]
    readers = _poller_paths(plan, databases)
    loaded = set()
    for unit in plan["restart_order"]:
        if plan["unit_runtime_modes"][unit] != "process":
            continue
        argv = ticket.effective_argv(unit, runner)
        if unit == inst["controller_unit"]:
            need(argv[1:] == ["controller", inst["hub_config"]], "unexpected controller")
        elif unit.startswith(POLLERS):
            agent = unit.removeprefix(POLLERS).removesuffix(".service")
            need(argv[1:] == ["serve", inst["hub_config"], "--agent", agent], "unexpected poller")
        else:
            need(argv[1] not in ("controller", "serve"), "unaccounted polling service")
            continue
        loaded.add(unit)
    need(loaded == set(readers), "incomplete polling inventory")
    return readers


class SupervisedMaintenance(NightlyMaintenance):
    """Attach the supervision contract only to a new, explicitly guarded execution."""

    def supervise(self, executor, consumer, *, readers, observer_ready):
        self.readers = readers
        self.observer_ready = observer_ready
        self.executor = executor
        self.consumer = gate.consumer_id(consumer)

    def prepare(self, plan):
        need(
            self.readers == (plan["old_runtime"]["git_sha"], plan["new_runtime"]["git_sha"]),
            "both exact releases must be qualified for the polling barrier",
        )
        baseline = super().prepare(plan)
        owner = executor_identity(self, self.executor)
        baseline["supervision"] = dict(version=1, executor=owner, consumer=self.consumer)
        return baseline

    def bind_pollers(self, plan, binding, baseline):
        body = binding["ticket"]
        need(
            self.observer_ready(
                binding["run_id"], binding["plan_sha256"], binding["ticket_sha256"], self.consumer
            )
            is True,
            "independent observer unavailable",
        )
        pollers = _pollers(plan, self.runner, body["before"]["databases"])
        for db in set(pollers.values()):
            need(
                Path(db).resolve(strict=True) == Path(db) and not os.path.lexists(_marker(db)),
                "unsafe database or existing hold",
            )
        baseline["supervision"]["pollers"] = pollers
        self.pollers = pollers

    def stop(self, window, plan):
        super().stop(window, plan)
        if self.recovering:
            return
        # No file switch or start until every required marker is durable.
        for db in sorted(set(self.pollers.values())):
            path = _marker(db)
            deploy._journal(window, "holding_ingress", database=db)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(window.name.encode())
                stream.flush()
                os.fsync(stream.fileno())
            deploy._sync_dir(path.parent)
            deploy._journal(window, "ingress_held", database=db, pin=_identity(path))

    def _start_unit(self, window, name):
        if name in self.admissions:
            _require_closed(window, deploy._journal_rows(window / "journal.jsonl"), self.pollers)
        super()._start_unit(window, name)


def _pins(rows, pollers):
    pins = {}
    for row in rows:
        if row["phase"] == "ingress_held":
            db = row["database"]
            need(db in pollers.values() and db not in pins, "unexpected hold")
            pins[db] = row["pin"]
    if any(r["phase"] == "nightly_cutover" for r in rows):
        need(set(pins) == set(pollers.values()), "missing cutover hold evidence")
    return pins


def _require_closed(window, rows, pollers):
    pins = _pins(rows, pollers)
    for db in set(pollers.values()):
        path = _marker(db)
        if db in pins:
            need(
                _identity(path) == pins[db] and deploy._private_bytes(path) == window.name.encode(),
                "ingress hold changed before recovery",
            )
        else:
            need(not os.path.lexists(path), "unrecorded ingress hold")


def _check_cohort(window, maintenance, pollers, pins, release, *, services=None):
    units = maintenance.services if services is None else services
    cohort = {unit: maintenance.manager.identity(unit) for unit in units}
    need(
        all(
            p["ActiveState"] == "active" and int(p["MainPID"]) > 0 and p["InvocationID"]
            for p in cohort.values()
        ),
        "missing invocation",
    )
    if release is not None:
        need(release["cohort"] == cohort and release["pins"] == pins, "release identity changed")
    for unit, db in pollers.items():
        path = _marker(db)
        if not os.path.lexists(path):
            need(db not in pins or release is not None, "unexplained ingress release")
            continue
        need(
            db in pins
            and _identity(path) == pins[db]
            and deploy._private_bytes(path) == window.name.encode()
            and holds_descriptor(cohort[unit]["MainPID"], pins[db]),
            "polling barrier changed",
        )
    need(
        all(maintenance.manager.identity(unit) == p for unit, p in cohort.items()),
        "service replaced",
    )
    return cohort


def _confirm_archive(inst, consumer, observation, forward, lock_fd):
    def check():
        return gate.run_consumer(consumer["check"], gate.TIMEOUTS["check"])

    result = check()
    if gate._check_confirms(result, observation):
        return
    body = gate._body(result)
    need(
        forward
        and result.code == 1
        and body
        and gate._is_int(body.get("format"), 1)
        and body.get("state") == "adoptable"
        and body.get("inputs") == "refused"
        and body.get("nightly_pending") is False
        and body["adoptable"]["to"]["release_sha"] == observation["git_sha"],
        "archive baseline cannot be confirmed",
    )
    need(
        not os.path.lexists(gate._dispatch_path(inst, consumer, observation)),
        "archive hand-off already attempted, supervised check only",
    )
    gate._record_dispatch(inst, consumer, observation)
    gate.run_consumer(
        [
            *consumer["adopt"],
            "--observed-release",
            observation["git_sha"],
            observation["manifest_path"],
            observation["manifest_sha256"],
        ],
        gate.TIMEOUTS["adopt"],
        keep_fds=(lock_fd,),
    )
    # Even a lost reply can only lead to a check. The dispatch record never expires.
    need(gate._check_confirms(check(), observation), "archive adoption unconfirmed")


def _bound(inst, request, consumer, maintenance):
    match = nightly._window_for(inst, request)
    need(match is not None, "missing supervised window")
    window, data = match
    last = deploy.last_window(inst)
    need(last and last["id"] == window.name and not deploy._amendments(window), "window superseded")
    binding = data["nightly"]
    profile = binding["maintenance"]["supervision"]
    need(isinstance(maintenance, SupervisedMaintenance), "guarded recovery adapter required")
    body = binding["ticket"]
    need(
        profile["version"] == 1
        and profile["consumer"] == gate.consumer_id(consumer)
        and ticket.digest(body) == request.ticket_sha256
        and data["plan_sha256"] == body["plan_sha256"] == request.plan_sha256
        and data["plan_dir"] == str(request.plan),
        "supervised operation changed",
    )
    need(
        ticket.verify_backup(
            request.runs_dir,
            request.run_id,
            body["before_sha256"],
            run_started_at=request.run_started_at,
        )
        == binding["backup_receipt_sha256"],
        "backup receipt changed",
    )
    plan = deploy.verify_saved_plan(request.plan, check_live=False)
    need(
        ticket.digest(plan) == request.plan_sha256 and plan["installation"] == inst,
        "supervised plan changed",
    )
    nightly._verify_plan_toolchain(plan)
    maintenance._inventory(plan)
    maintenance.pollers = profile["pollers"]
    need(
        maintenance.pollers == _poller_paths(plan, body["before"]["databases"]),
        "poller inventory changed",
    )
    maintenance._require_isolation()
    need(executor_settled(maintenance, profile["executor"]), "executor or service job unsettled")
    return window, data, plan, deploy._journal_rows(window / "journal.jsonl")


def _readback(inst, request, maintenance, window, data, rows):
    phase = rows[-1]["phase"]
    need(phase in (PENDING, "ACCEPTED", "ROLLED_BACK"), "window unfinished")
    old = phase == "ROLLED_BACK"
    terminals = [r["phase"] for r in rows if r["phase"] in (*deploy.WINDOW_DONE, PENDING)]
    need(
        terminals == ([PENDING, "ACCEPTED"] if phase == "ACCEPTED" else [phase]),
        "contradictory supervised terminal history",
    )
    need(
        rows[0].get("supervised") is True
        and (old or any(r["phase"] == "nightly_cutover" for r in rows)),
        "missing supervised cutover evidence",
    )
    record = nightly.readback(
        inst, request, maintenance, window, data, rows, "ROLLED_BACK" if old else "ACCEPTED"
    )
    before = data["nightly"]["ticket"]["before"]
    manifest = before["installation_manifest"] if old else record["manifest"]
    need(ticket.file_ref(Path(manifest["path"])) == manifest, "observed manifest changed")
    if old:
        need(
            ticket.file_ref(Path(before["state_backup"]["path"]))
            == {k: before["state_backup"][k] for k in ("path", "sha256")},
            "rollback snapshot changed",
        )
    observation = gate._observation(record["git_sha"], manifest["path"], manifest["sha256"])
    pollers = data["nightly"]["maintenance"]["supervision"]["pollers"]
    pins = _pins(rows, pollers)
    intent = window / "ingress-release.json"
    release = _read(intent) if os.path.lexists(intent) else None
    if release is not None:
        need(release["observation"] == observation, "release target changed")
    need(phase != "ACCEPTED" or release is not None, "missing release intent")
    need(
        _pollers(maintenance.plan, maintenance.runner, before["databases"]) == pollers,
        "changed polling assignments",
    )
    cohort = _check_cohort(window, maintenance, pollers, pins, release)
    return record, observation, cohort, pins, release


def _release(window, maintenance, pollers, proof):
    record, observation, cohort, pins, release = proof
    if release is None:
        release = dict(observation=observation, cohort=cohort, pins=pins, since=time.time())
        _save(window / "ingress-release.json", release)
    for db, pin in pins.items():
        path = _marker(db)
        if os.path.lexists(path):
            need(_identity(path) == pin, "refuse to remove a different hold")
            path.unlink()
        deploy._sync_dir(path.parent)
    controller = maintenance.plan["installation"]["controller_unit"]
    for attempt in range(31):
        need(
            all(maintenance.manager.identity(unit) == p for unit, p in cohort.items()),
            "service replaced during release",
        )
        need(not any(os.path.lexists(_marker(db)) for db in pollers.values()), "new ingress hold")
        if not any(
            db in pins and holds_descriptor(cohort[unit]["MainPID"], pins[db])
            for unit, db in pollers.items()
        ) and fresh_poll(
            pollers[controller],
            int(cohort[controller]["MainPID"]),
            record["git_sha"],
            release["since"],
        ):
            return
        if attempt < 30:
            maintenance.sleep(1)
    raise deploy.Refused("fresh Telegram polling unconfirmed")


def _reconcile(inst, request, budget, maintenance, consumer, lock_fd, finish_return):
    with deploy._lock(inst):
        window, data, plan, rows = _bound(inst, request, consumer, maintenance)
        need(not gate._read_hold(inst), "another archive hold exists")
        if finish_return is not None:
            if rows[-1]["phase"] != "ROLLED_BACK":
                finish_return(window, data, plan, rows, maintenance, budget)
                rows = deploy._journal_rows(window / "journal.jsonl")
            need(rows[-1]["phase"] == "ROLLED_BACK", "return incomplete")
        elif rows[-1]["phase"] not in (PENDING, "ACCEPTED", "ROLLED_BACK"):
            need(
                not any(
                    row["phase"]
                    in (*deploy.WINDOW_DONE, PENDING, "rollback_started", "supervised_recovery")
                    for row in rows
                ),
                "prior recovery requires inspection",
            )
            _require_closed(window, rows, maintenance.pollers)
            budget.recovering = True
            budget.remaining()
            deploy._journal(window, "supervised_recovery")
            maintenance.resume_recovery(window, plan, data, rows, budget.before_effect)
            rows = deploy._journal_rows(window / "journal.jsonl")
            need(rows[-1]["phase"] == "ROLLED_BACK", "recovery incomplete")
        proof = _readback(inst, request, maintenance, window, data, rows)
    _confirm_archive(inst, consumer, proof[1], proof[0]["outcome"] == "ACCEPTED", lock_fd)
    with deploy._lock(inst):
        window, data, plan, rows = _bound(inst, request, consumer, maintenance)
        current = _readback(inst, request, maintenance, window, data, rows)
        need(
            proof == current and not gate._read_hold(inst),
            "installation changed during archive check",
        )
        _release(
            window, maintenance, data["nightly"]["maintenance"]["supervision"]["pollers"], current
        )
        if rows[-1]["phase"] == PENDING:
            deploy._journal(window, "ACCEPTED")
        record = current[0]
        _save(window / nightly.RECEIPT, record)
        return record


def finalize(inst, request, budget, maintenance, consumer, *, notify):
    """The independent host calls this on executor exit and on its own restart. Never execute."""
    return _finalize(inst, request, budget, maintenance, consumer, notify, None)


def _blocked(directory, status):
    # All callers hold the archive gate. Keep the original file compatible and immutable.
    first = directory / "supervision-blocked.json"
    if not os.path.lexists(first):
        _save(first, status)
    status["first_reason"] = _read(first)["reason"]
    _save(directory / "supervision-latest.json", status)


def _finalize(inst, request, budget, maintenance, consumer, notify, finish_return):
    budget.recovering = True
    with gate._gate_lock(inst) as lock_fd:
        with deploy._lock(inst):
            status = nightly.read_status(inst, request)
            if status["outcome"] == "REFUSED":
                return status
            window = Path(inst["ops_dir"]) / status["id"]
            profile = _read(window / "metadata.json")["nightly"]["maintenance"]["supervision"]
            need(profile["consumer"] == gate.consumer_id(consumer), "archive owner changed")
        if status["outcome"] == UNKNOWN:
            try:
                status = _reconcile(
                    inst, request, budget, maintenance, consumer, lock_fd, finish_return
                )
            except Exception as exc:
                status["reason"] = (
                    str(exc) if isinstance(exc, deploy.Refused) else type(exc).__name__
                )
                _blocked(window, status)
        return _notify_once(_report_dir(inst, request), status, notify)


def _notify_once(window, status, notify):
    outcome = status["outcome"]
    attempt = window / ("notify-" + outcome + ".json")
    if not os.path.lexists(attempt):
        _save(attempt, dict(state="attempted", outcome=outcome))
        try:
            receipt = notify(outcome)
        except Exception:
            receipt = None  # A transport exception may follow delivery. Retain the intent.
        if isinstance(receipt, str) and deploy._HEX.fullmatch(receipt):
            _save(attempt, dict(state="confirmed", outcome=outcome, receipt_sha256=receipt))
    status["notification"] = _read(attempt)["state"]
    return status


def _wait(inst, request, budget, maintenance, executor_finished):
    """Run outside the restart set, including after loss of the original observer.

    The host supplies a bounded read of its one-shot service termination. That signal
    only ends the wait. The independent bound systemd and deployment checks still apply.
    """
    budget.recovering = True
    while True:
        try:
            with deploy._lock(inst):
                found = nightly._window_for(inst, request)
                if found is None:
                    if executor_finished() is True:
                        return nightly.read_status(inst, request)
                else:
                    window, data = found
                    owner = data["nightly"]["maintenance"]["supervision"]["executor"]
                    plan = deploy.verify_saved_plan(request.plan, check_live=False)
                    need(
                        ticket.digest(plan) == request.plan_sha256 and plan["installation"] == inst,
                        "supervised plan changed",
                    )
                    maintenance._inventory(plan)
                    if (window / nightly.RECEIPT).exists() or executor_settled(maintenance, owner):
                        break
        except BlockingIOError:
            pass  # The original service or another finalizer still owns the deployment.
        if budget.remaining() <= 1:
            # A deadline cannot grant recovery, classify an absent window or unlock ingress.
            return {"outcome": UNKNOWN, "reason": "executor settlement unconfirmed"}
        maintenance.sleep(1)
    return None


def watch(inst, request, budget, maintenance, consumer, *, notify, executor_finished):
    """A restart always returns here. No waiting or observation can authorize execute."""
    try:
        result = _wait(inst, request, budget, maintenance, executor_finished)
        if result is None:
            return finalize(inst, request, budget, maintenance, consumer, notify=notify)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RuntimeError,
        subprocess.SubprocessError,
    ) as exc:
        result = {"outcome": UNKNOWN, "reason": type(exc).__name__}
    # An absent window or a busy deployment lock also needs a durable report.
    # A separate gate keeps concurrent hosts from racing the same notification.
    with gate._gate_lock(inst):
        directory = _report_dir(inst, request)
        if result["outcome"] == UNKNOWN:
            _blocked(directory, result)
        _save(directory / "result.json", result)
        return _notify_once(directory, result, notify)


def _report_dir(inst, request):
    directory = gate._gate_dir(inst) / ("watch-" + ticket.digest(request.binding()))
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    need(
        directory.resolve() == directory
        and stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o700,
        "unsafe observation directory",
    )
    deploy._sync_dir(directory.parent)
    return directory
