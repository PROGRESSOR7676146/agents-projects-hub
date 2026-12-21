"""Attended, same-release worker changes. Only a sealed supervisor supplies the host.

No CLI, model, listener, direct service operation or consumer dispatch. The host
owns independent observation, admission, MaintenanceWindow and the archive
owner's exclusion from before change() through confirm() and reopening ingress.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scripts import hub_archive_gate as gate
from scripts import hub_deploy as d
from scripts.hub_deploy import need

COUNTS = ("max_parallel_roots", "codex_worker_count", "claude_worker_count")
CONFIGS = ("hub_config", "claude_config")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def instance(agent, slot):
    return f"agents-projects-hub-{agent}-worker@{slot}.service"


def encode(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode()


@dataclass(frozen=True)
class Side:
    size: int
    directory: Path
    sha256: str
    descriptor: bytes

    def read(self):
        plan = d.verify_saved_plan(self.directory, check_live=False)
        need(d.bind_plan(plan)["sha256"] == self.sha256, "worker plan changed")
        need(gate.strict_object(self.descriptor) == plan["installation"], "descriptor changed")
        return plan

    def files(self, path):
        plan = self.read()
        files = {path: self.descriptor}
        for kind in CONFIGS:
            (row,) = [r for r in plan["files"] if r["kind"] == kind]
            need(row["after_mode"] == 0o600, "worker config must be private")
            file = Path(row["path"])
            need(file not in files, "overlapping worker paths")
            raw = d._private_bytes(self.directory / row["after"]["copy"])
            need(digest(raw) == row["after"]["sha256"], "config snapshot changed")
            files[file] = raw
        return files

    def check(self, path):
        plan = self.read()
        need(d.load_installation(path) == plan["installation"], "wrong inventory")
        for file, raw in self.files(path).items():
            need(d._private_bytes(file) == raw, "worker input changed")
        d._check_accepted_inventory(plan)
        return plan


def _expand(plan, small, large):
    order = plan["restart_order"]
    modes = plan["unit_runtime_modes"]
    need(order == plan["installation"]["restart_order"], "inconsistent worker order")
    for agent in ("codex", "claude"):
        anchor = instance(agent, small)
        expected = [instance(agent, i) for i in range(2, small + 1)]
        present = [u for u in order if u.startswith(instance(agent, "").split("@")[0] + "@")]
        need(present == expected and modes[anchor] == "process", "unexpected template instances")
        extra = [instance(agent, i) for i in range(small + 1, large + 1)]
        index = order.index(anchor) + 1
        order[index:index] = extra
        modes.update(dict.fromkeys(extra, "process"))
    plan["installation"]["restart_order"] = order


def prepare(path, size, *, qualified_releases, project=None):
    """Pin two endpoints from an accepted, unamended release. Preserve its rescue artifacts."""
    inst = d.load_installation(path)
    with d._lock(inst):
        d._unfinished(inst)
        window, directory, plan = d._accepted_window(inst)
        need(not d._amendments(window) and "worker_window" not in plan, "need a plain release")
        need(
            plan["state_schema_before"] == plan["state_schema"] == d._live_schema(inst)
            and "rollback_runtime" not in plan
            and "service_inputs" not in plan
            and plan["old_runtime"]["git_sha"] != plan["new_runtime"]["git_sha"],
            "require distinct same-schema release pair",
        )
        need(
            (plan["new_runtime"]["git_sha"], plan["old_runtime"]["git_sha"]) == qualified_releases,
            "release pair differs from qualified readers",
        )
        raw = d._private_bytes(path)
        hub = d._config_object(d._config_head(window, directory, plan))
        small = hub.get(COUNTS[0])
        need(type(small) is int and type(size) is int and 2 <= small < size <= 16, "invalid sizes")
        assert isinstance(small, int)
        base = Side(small, directory, d.bind_plan(plan)["sha256"], raw)
        base.check(path)
        target = copy.deepcopy(plan)
        _expand(target, small, size)
        target["worker_window"] = base.sha256
        out = Path(tempfile.mkdtemp(prefix="plan-workers-", dir=inst["ops_dir"]))
        for row in target["files"]:
            for label in ("before", "after"):
                snap = row[label]
                if snap is None:
                    continue
                value = d._private_bytes(directory / snap["copy"])
                need(digest(value) == snap["sha256"], "source snapshot changed")
                if label == "after" and row["kind"] in CONFIGS:
                    cfg = d._config_object(value)
                    need(
                        all(type(cfg.get(k)) is int and cfg[k] == small for k in COUNTS),
                        "both configurations must agree on all worker counts",
                    )
                    cfg.update(dict.fromkeys(COUNTS, size))
                    if row["kind"] == "hub_config" and project is not None:
                        need(
                            type(project) is str
                            and project
                            and not cfg.get("topic_worktree_projects"),
                            "unexpected project opt-in",
                        )
                        cfg["topic_worktree_projects"] = [project]
                    value = encode(cfg)
                    snap["sha256"] = digest(value)
                    row["changed"] = True
                d._write_private(out / snap["copy"], value)
        bound = d.bind_plan(target)
        d._write_private(out / "plan.json", d.canonical_document(bound))
        descriptor = encode(target["installation"])
        d._write_private(out / "installation.json", descriptor)
        need(
            d.load_installation(out / "installation.json") == target["installation"],
            "bad inventory",
        )
        d._sync_dir(out)
        d._sync_dir(out.parent)
        expanded = Side(size, out, bound["sha256"], descriptor)
        expanded.read()
        return base, expanded


def _install(window, path, source, target, host, fault):
    before, after = source.files(path), target.files(path)
    need(before.keys() == after.keys(), "worker paths changed")
    for file, data in after.items():
        live = d._private_bytes(file)
        need(live in (before[file], data), "unrelated worker edit")
        if live != data:
            d._effect(
                window,
                "worker-file:" + str(file),
                lambda f=file, b=data: d._atomic_file(f, b, 0o600),
                fault,
            )
        need(d._private_bytes(file) == data, "worker file readback failed")
    plan = target.check(path)
    need(
        d._effect(window, "worker-inventory", lambda: host.configure(plan), fault) is True,
        "worker inventory unconfirmed",
    )
    d._effect(window, "daemon-reload", host.manager.reload, fault)
    d._check_window_dependencies(plan, host.manager)


def _observed(path, target, window, manifest) -> dict[str, Any]:
    plan = target.check(path)
    identity = gate.window_identity(plan["installation"])
    rows = d._journal_rows(window / "journal.jsonl")
    need(
        [r.get("sha256") for r in rows if r["phase"] == "manifest_bound"] == [manifest]
        and not d._amendments(window),
        "worker window needs one binding and no amendments",
    )
    need(
        identity["window"] == window.name and identity["manifest_sha256"] == manifest,
        "accepted worker window changed",
    )
    hub, claude = (Path(plan["installation"]["hub_config"]), Path(plan["candidate_config"]))
    return dict(
        identity=identity,
        size=target.size,
        primary_sha256=digest(d._private_bytes(hub)),
        worker_sha256=digest(d._private_bytes(claude)),
        plan=target.sha256,
    )


def _check_pair(source, target, run):
    for side in (source, target):
        plan = side.read()
        for role in ("old", "new"):
            runtime = plan[role + "_runtime"]
            need(
                digest(Path(plan[role + "_wheel"]).read_bytes()) == plan[role + "_wheel_sha256"],
                "worker release artifact changed",
            )
            d._check_runtime(run, runtime, "worker runtime changed")
            d._validate_plan_configs(
                side.directory, plan, role + "_runtime", "after", "candidate_config", run
            )
        d._guard_rollback(plan, run)


def _restore(path, source, target, window, host, run, sleep, baseline, **failure):
    old, new = source.read(), target.read()
    inst = old["installation"]
    d._journal(window, "rollback_started", **failure)
    stage = "drain-return"
    try:
        need(
            d._effect(window, "drain-return", lambda: host.stop(new), None) is True,
            "return drain failed",
        )
        stage = "verify-drain"
        need(not d._busy(inst) and host.check("quiescent", old) is True, "busy return")
        need(d._live_schema(inst) == old["state_schema"], "return schema changed")
        d._guard_rollback(old, run)
        stage = "restore-files"
        _install(window, path, target, source, host, None)
        stage = "restart-original"
        need(
            d._effect(window, "restart-original", lambda: host.start(old), None) is True,
            "restart failed",
        )
        stage = "verify-original"
        d._verify(old["new_runtime"], old, host.manager, run, baseline, sleep)
        need(host.check("restored", old) is True, "return unconfirmed")
        source.check(path)
    except Exception as exc:
        d._journal(
            window,
            "RECOVERY_REQUIRED",
            **failure,
            return_stage=stage,
            return_error=type(exc).__name__,
        )
        raise
    d._journal(window, "ROLLED_BACK")


def recover(path, pair, window_id, host, run, sleep):
    """Separate attended recovery for a crash before any possible archive handoff."""
    small, large = pair
    need(large.read()["worker_window"] == small.sha256, "unrelated worker pair")
    inst = small.read()["installation"]
    with gate._gate_lock(inst), d._lock(inst):
        last = d.last_window(inst)
        need(last and last["id"] == window_id, "worker window not current")
        assert last is not None
        need(
            last["state"] not in d.WINDOW_DONE and gate._read_hold(inst) is None,
            "terminal window or possible handoff",
        )
        window = Path(inst["ops_dir"]) / window_id
        metadata = gate.strict_object(d._private_bytes(window / "metadata.json"))
        source, target = (
            (small, large) if metadata["plan_sha256"] == large.sha256 else (large, small)
        )
        prior = metadata["worker_source"]
        need(
            prior["plan"] == source.sha256
            and prior["descriptor"] == digest(source.descriptor)
            and prior["installation"] == source.read()["installation"]
            and metadata["plan_sha256"] == target.sha256
            and metadata["plan_dir"] == str(target.directory)
            and not d._amendments(window),
            "worker recovery binding changed",
        )
        rows = d._journal_rows(window / "journal.jsonl")
        need(not any(row["phase"] in d.WINDOW_DONE for row in rows), "window already closed")
        _check_pair(source, target, run)
        old = source.read()
        need(
            host.check("recovery", old) is True and not d._busy(inst),
            "recovery is not independently qualified",
        )
        baseline = d._with_socket(d._untouched_snapshot(old, host.manager), old, run, "new_runtime")
        _restore(path, source, target, window, host, run, sleep, baseline)


def _reserve(inst, identity, source, target, archive, receipts):
    """Consume the accepted source once, even if opening the next window fails."""
    need(
        all(isinstance(h, str) and d._HEX.fullmatch(h) for h in (archive, receipts)),
        "invalid worker archive evidence",
    )
    directory = Path(inst["ops_dir"]) / "worker-handoffs"
    try:
        directory.mkdir(mode=0o700)
    except FileExistsError:
        pass
    d._sync_dir(directory.parent)
    info = directory.lstat()
    need(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o700,
        "worker handoff directory must be private",
    )
    marker = directory / (identity["window"] + ".start")
    evidence = d.canonical_document(
        dict(
            source=identity,
            from_plan=source.sha256,
            to_plan=target.sha256,
            archive=archive,
            receipts=receipts,
        )
    )
    try:
        d._write_private(marker, evidence)
    except FileExistsError as exc:
        raise d.Refused("worker source already reserved") from exc
    d._sync_dir(directory)
    need(d._private_bytes(marker) == evidence, "worker reservation changed")


def change(
    path,
    pair,
    size,
    expected_window,
    host,
    consumer,
    run,
    sleep,
    *,
    archive_sha256,
    receipts_sha256,
    load=lambda: os.getloadavg()[0],
    fault=None,
):
    """One closed transition. The returned observation is handed over once outside deploy.lock."""
    small, large = pair
    need(type(size) is int and size in (small.size, large.size), "unexpected worker size")
    source, target = (small, large) if size == large.size else (large, small)
    old, new = source.read(), target.read()
    need(large.read()["worker_window"] == small.sha256, "unrelated worker pair")
    inst = old["installation"]
    with gate._gate_lock(inst), d._lock(inst):
        d._unfinished(inst)
        prior, directory, _ = d._accepted_window(inst)
        need(
            prior.name == expected_window
            and directory == source.directory
            and not d._amendments(prior),
            "wrong worker source window",
        )
        source.check(path)
        _check_pair(source, target, run)
        check = gate.run_consumer(consumer["check"], gate.TIMEOUTS["check"])
        identity = gate.window_identity(inst)
        need(identity["window"] == prior.name, "worker source changed")
        need(gate._check_confirms(check, identity), "source archive differs")
        baseline = d._preflight(old, host.manager, run, load, "new_runtime")
        d._check_window_dependencies(large.read(), host.manager)
        need(host.check("admission", old) is True, "worker admission refused")
        need(not d._busy(inst), "activity during preflight")
        _reserve(inst, identity, source, target, archive_sha256, receipts_sha256)
        need(not d._busy(inst), "activity after worker reservation")
        window, _ = d._open_window(
            inst,
            target.directory,
            baseline,
            worker_source=dict(
                id=prior.name,
                plan=source.sha256,
                descriptor=digest(source.descriptor),
                installation=inst,
            ),
        )
        stage = "drain"
        accepting = False
        try:
            need(
                d._effect(window, "drain", lambda: host.stop(old), fault) is True,
                "worker drain failed",
            )
            need(not d._busy(inst) and host.check("quiescent", old) is True, "worker activity")
            source.check(path)
            stage = "backup"
            d._backup_window(window, old, old["new_runtime"], run, fault)
            d._guard_rollback(old, run)
            stage = "install-files"
            _install(window, path, source, target, host, fault)
            stage = "bind-manifest"
            bound = d._bind_manifest(window, new, run, fault)
            stage = "start-held"
            need(
                d._effect(window, "start-held", lambda: host.start(new), fault) is True,
                "worker start failed",
            )
            stage = "verify-candidate"
            d._verify(new["new_runtime"], new, host.manager, run, baseline, sleep)
            need(host.check("candidate", new) is True, "worker observation failed")
            target.check(path)
            d._guard_rollback(new, run)
            latest = d.last_window(inst)
            need(latest and latest["id"] == window.name, "worker window superseded")
            need(digest(d._private_bytes(window / d.MANIFEST)) == bound, "manifest changed")
            accepting = True
            gate._write_hold(
                inst,
                dict(
                    state="worker_window",
                    window=window.name,
                    consumer=gate.consumer_id(consumer),
                    plan=target.sha256,
                    manifest=bound,
                    size=size,
                    descriptor=digest(target.descriptor),
                ),
            )
            d._journal(window, "ACCEPTED")
        except Exception as exc:
            if accepting:
                raise  # A terminal append or hold may already be durable. Inspect first.
            _restore(
                path,
                source,
                target,
                window,
                host,
                run,
                sleep,
                baseline,
                candidate_stage=stage,
                candidate_error=type(exc).__name__,
            )
            raise
        result = _observed(path, target, window, bound)
        observed = result["identity"]
        gate._record_dispatch(
            inst,
            consumer,
            gate._observation(
                observed["git_sha"], observed["manifest_path"], observed["manifest_sha256"]
            ),
        )
        return result


def confirm(path, consumer, observation, host):
    """Read only at the archive. Require its exact receipt and an independent fresh check."""
    inst = d.load_installation(path)
    with gate._gate_lock(inst):
        need(host.check("archive", observation) is True, "worker receipt missing")
        identity = observation["identity"]
        check = gate.run_consumer(consumer["check"], gate.TIMEOUTS["check"])
        need(gate._check_confirms(check, identity), "worker archive check failed")
        with d._lock(inst):
            window, directory, plan = d._accepted_window(inst)
            hold = gate._read_hold(inst)
            need(
                hold
                and hold.get("state") == "worker_window"
                and hold["window"] == window.name
                and hold["consumer"] == gate.consumer_id(consumer)
                and not d._amendments(window),
                "worker archive hold changed",
            )
            assert hold is not None
            side = Side(hold["size"], directory, hold["plan"], d._private_bytes(path))
            need(digest(side.descriptor) == hold["descriptor"], "worker descriptor changed")
            need(
                observation == _observed(path, side, window, hold["manifest"]),
                "worker evidence changed",
            )
            need(host.check("confirmed", plan) is True, "worker health or ingress changed")
            gate._receipt(inst, "workers", observation)
            gate._clear_hold(inst)
            return True
