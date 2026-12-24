"""Attended 0↔4 switch under an independently supervised archive exclusion.

No CLI or live adapter. The supervisor pins the pair, holds the backup lock,
owns the process/offset checks, and never opens ingress on a library return
alone. Only change() can return a new one-shot archive handoff.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import sqlite3
import stat
import time
from contextlib import closing
from pathlib import Path

from scripts import hub_archive_gate as gate
from scripts import hub_deploy as d
from scripts import hub_personal_plan as plan
from scripts.hub_deploy import need
from scripts.hub_worker_window import digest


def _check(consumer, identity):
    result = gate.run_consumer(consumer["check"], gate.TIMEOUTS["check"])
    need(gate._check_confirms(result, identity), "fresh archive check failed")


def _artifacts(pair, run):
    old = pair[0].read()
    for role in ("new", "rollback" if "rollback_runtime" in old else "old"):
        d._bound_digest(old[role + "_wheel"], old[role + "_wheel_sha256"])
        d._check_runtime(run, old[role + "_runtime"], "personal runtime changed")
    for side in pair:
        d._validate_plan_configs(
            side.directory, side.read(), "new_runtime", "after", "candidate_config", run
        )
    d._guard_rollback(old, run)


def _backup_digest(path):
    info = path.lstat()
    need(
        path.resolve() == path
        and stat.S_ISREG(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o600
        and info.st_nlink == 1,
        "unsafe backup",
    )
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _snapshots_match(window, hold):
    expected = hold["handoff"]["request"]["backups"]
    return all(
        _backup_digest(window / name) == expected[key]
        for key, name in (
            ("shared", "state.db"),
            ("antigravity-dm", "antigravity-dm.db"),
            ("opencode-dm", "opencode-dm.db"),
        )
    )


def _backup(window, old, run, fault):
    inst = old["installation"]
    db = Path(inst["state_db"])
    runtime = old["new_runtime"]
    d._backup_window(
        window, dict(old, state_schema_before=old["state_schema"]), runtime, run, fault
    )
    paths = {"shared": window / "state.db"}
    for agent in ("antigravity", "opencode"):
        source = db.with_name(f"{db.stem}-{agent}-dm{db.suffix}")
        need(source.resolve() == source and source.is_file(), "unexpected legacy database")
        target = window / (agent + "-dm.db")

        def copy(src=source, dest=target):
            run([d._runtime_cli(runtime), "backup", str(src), str(dest)])
            d._sync_output(dest)

        d._effect(window, "backup-" + agent, copy, fault)
        paths[agent + "-dm"] = target
    hashes = {}
    for name, path in paths.items():
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
            need(
                conn.execute("pragma user_version").fetchone() == (old["state_schema"],)
                and conn.execute("pragma integrity_check").fetchall() == [("ok",)]
                and not conn.execute("pragma foreign_key_check").fetchone(),
                "invalid personal backup",
            )
        hashes[name] = _backup_digest(path)
    return hashes


def _units(side):
    return [u for u in side.read()["restart_order"] if u != plan.GATEWAY]


def _dependencies(side, host):
    # A provider unit must not pull Gateway in through a systemd relationship.
    protected = side.read()
    protected["restart_order"] = _units(side)
    protected["untouched_units"] = [*protected["untouched_units"], plan.GATEWAY]
    d._check_window_dependencies(protected, host.manager)


def _install(path, window, source, target, host, run, sleep, baseline, fault):
    before, after = source.inputs(path), target.inputs(path)
    new = target.read()
    inst = new["installation"]
    listener = plan.listener_path(inst, "claude")
    need(before.keys() == after.keys() and len(after) == 4, "personal files differ")
    files = {
        "primary": Path(inst["hub_config"]),
        "worker": Path(new["candidate_config"]),
        "descriptor": path,
        "listener": listener,
    }
    need(set(files.values()) == set(after), "unexpected paths")
    for name, file in files.items():
        mode = 0o644 if file == listener else 0o600
        if file == listener:
            if not os.path.lexists(file.parent):
                if after[file] is None:
                    continue
                file.parent.mkdir(mode=0o755)
                d._sync_dir(file.parent.parent)
            info = file.parent.lstat()
            need(
                file.parent.resolve() == file.parent
                and info.st_uid == os.geteuid()
                and not info.st_mode & 0o022
                and set(file.parent.iterdir()) <= {file},
                "unsafe listener directory",
            )
        current = d._file_bytes(file)
        need(current in (before[file], after[file]), "unrelated personal edit")
        if current is not None:
            need(
                file.stat().st_uid == os.geteuid() and stat.S_IMODE(file.stat().st_mode) == mode,
                "unexpected personal file mode",
            )
        if current != after[file]:
            d._effect(window, name, lambda f=file, m=mode: d._atomic_file(f, after[f], m), fault)
        need(d._file_bytes(file) == after[file], "personal file readback failed")
    target.check(path)
    d._effect(window, "reload", host.manager.reload, fault)
    need(
        d._effect(window, "configure", lambda: host.services("configure", _units(target)), fault)
        is True,
        "listener enablement unconfirmed",
    )
    _dependencies(target, host)
    need(
        d._effect(window, "start-held", lambda: host.services("start", _units(target)), fault)
        is True,
        "held start failed",
    )
    d._verify(new["new_runtime"], new, host.manager, run, baseline, sleep)
    need(host.check("held", target) is True, "pollers not held")
    target.check(path)


def _now():
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


def _boot_id():
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def _request(path, source, target, consumer, identity):
    return dict(
        operation=secrets.token_hex(32),
        boot_id=_boot_id(),
        consumer=gate.consumer_id(consumer),
        source=identity,
        previous=source.binding(path),
        candidate=target.binding(path),
    )


def _drain(window, host, side, fault):
    _dependencies(side, host)
    need(
        d._effect(window, "drain", lambda: host.services("stop", _units(side)), fault) is True,
        "poller drain failed",
    )
    inst = side.read()["installation"]
    need(
        not d._busy(inst) and host.check("quiescent", side) is True, "unconfirmed drain or offsets"
    )


def _binding(reservation):
    request = reservation["request"]
    generation = reservation["generation"]
    need(
        type(generation) is int
        and type(request["archive"]["generation"]) is int
        and generation == request["archive"]["generation"] + 1
        and reservation["exclusive"] is True
        and reservation["before"] == request["archive"]["before"],
        "invalid personal reservation",
    )
    return dict(
        operation=request["operation"],
        generation=generation,
        reservation_sha256=digest(d.canonical_document(reservation)),
    )


def _cohort(host, side, path):
    readers = host.cohort(side)
    need(
        isinstance(readers, dict) and set(readers) == set(side.binding(path)["readers"]),
        "incomplete personal cohort",
    )
    for row in readers.values():
        need(
            isinstance(row, dict)
            and set(row) == {"pid", "marker"}
            and type(row["pid"]) is int
            and row["pid"] > 0
            and isinstance(row["marker"], str)
            and re.fullmatch("[a-f0-9]{32}", row["marker"]),
            "invalid personal reader",
        )
    for key in ("pid", "marker"):
        need(len({r[key] for r in readers.values()}) == len(readers), "duplicate personal reader")
    return readers


def change(
    path,
    pair,
    enabled,
    expected_window,
    host,
    consumer,
    run,
    sleep,
    *,
    fault=None,
    load=os.getloadavg,
):
    """Prepare and accept Hub once. Hand off only outside deploy.lock. Never retry."""
    need(type(enabled) is bool, "invalid direction")
    source, target = pair if enabled else pair[::-1]
    old, new = source.read(), target.read()
    inst = old["installation"]
    with gate._gate_lock(inst):
        with d._lock(inst):
            d._unfinished(inst)
            plan.verify_pair(path, pair)
            prior, directory, _ = d._accepted_window(inst)
            need(
                prior.name == expected_window
                and directory == source.directory
                and not d._amendments(prior),
                "unexpected personal source window",
            )
            source.check(path)
            _artifacts(pair, run)
            identity = gate.window_identity(inst)
            baseline = d._preflight(old, host.manager, run, lambda: load()[0], "new_runtime")
            need(host.check("admission", source) is True, "personal admission refused")
            request = _request(path, source, target, consumer, identity)
        _check(consumer, identity)
        archive = host.plan(request)
        need(
            type(archive["generation"]) is int
            and archive["generation"] >= 0
            and type(archive["until_ns"]) is int
            and archive["until_ns"] > _now()
            and d._HEX.fullmatch(archive["before"])
            and d._HEX.fullmatch(archive["tools"]),
            "invalid archive generation, tool bindings or deadline",
        )
        request = dict(request, archive=archive)
        reservation = host.acquire(request)
        need(
            reservation["request"] == request
            and reservation["exclusive"] is True
            and reservation["before"] == archive["before"]
            and type(reservation["generation"]) is int
            and reservation["generation"] == archive["generation"] + 1,
            "no durable archive exclusion",
        )
        with d._lock(inst):
            d._unfinished(inst)
            need(
                gate.window_identity(inst) == identity and not d._busy(inst),
                "source changed under guard",
            )
            source.check(path)
            need(host.check("reserved", reservation) is True, "lost archive exclusion")
            meta = dict(operation=request["operation"], id=prior.name, installation=inst)
            hold = dict(state="personal", reservation=reservation)
            gate._write_hold(inst, hold)
            window, _ = d._open_window(inst, target.directory, baseline, personal_source=meta)
            _drain(window, host, source, fault)
            source.check(path)
            plan.verify_pair(path, pair)
            backups = _backup(window, old, run, fault)
            d._guard_rollback(old, run)
            need(host.check("backed_up", backups) is True, "unverified personal backup")
            _install(path, window, source, target, host, run, sleep, baseline, fault)
            bound = d._bind_manifest(
                window, dict(new, state_schema_before=new["state_schema"]), run, fault
            )
            plan.verify_pair(path, pair)
            target.check(path)
            need(host.check("candidate", target) is True, "candidate verification failed")
            d._journal(window, "ACCEPTED", personal=_binding(reservation))
            observed = gate.window_identity(new["installation"])
            need(
                observed["window"] == window.name and observed["manifest_sha256"] == bound,
                "personal window changed",
            )
            deadline = min(archive["until_ns"], _now() + 300_000_000_000)
            need(_now() < deadline, "archive authorization expired")
            final = dict(
                reservation=reservation, target=observed, backups=backups, deadline_ns=deadline
            )
        handoff = host.finalize(final)
        need(
            handoff["request"] == final
            and d._HEX.fullmatch(handoff["writer"])
            and d._HEX.fullmatch(handoff["after"])
            and handoff["after"] != reservation["before"],
            "invalid archive proposal",
        )
        with d._lock(inst):
            need(
                gate._read_hold(inst) == hold
                and gate.window_identity(target.check(path)["installation"]) == observed
                and host.check("dispatch", handoff) is True
                and _now() < deadline,
                "personal observation changed",
            )
            gate._record_dispatch(
                inst,
                consumer,
                gate._observation(
                    observed["git_sha"], observed["manifest_path"], observed["manifest_sha256"]
                ),
            )
            gate._write_hold(inst, dict(hold, handoff=handoff))
        return handoff


def _bound(path, pair, consumer, hold, inst):
    need(hold and hold.get("state") == "personal", "no pending personal operation")
    request = hold["reservation"]["request"]
    need(request["boot_id"] == _boot_id(), "personal boot changed")
    source, target = pair if request["candidate"]["enabled"] else pair[::-1]
    plan.verify_pair(path, pair)
    need(
        request["consumer"] == gate.consumer_id(consumer)
        and source.binding(path) == request["previous"]
        and target.binding(path) == request["candidate"],
        "personal operation changed",
    )
    latest = d.last_window(inst)
    window = Path(inst["ops_dir"]) / latest["id"]
    meta = gate.strict_object(d._private_bytes(window / "metadata.json"))
    if latest["id"] == request["source"]["window"]:
        need(
            "handoff" not in hold
            and gate.window_identity(source.check(path)["installation"]) == request["source"],
            "source changed before opening",
        )
        return source, target, window, meta, "UNOPENED"
    need(
        meta["personal_source"]
        == dict(
            operation=request["operation"],
            id=request["source"]["window"],
            installation=source.read()["installation"],
        )
        and meta["plan_sha256"] == target.sha256
        and meta["plan_dir"] == str(target.directory)
        and not d._amendments(window),
        "unbound personal window",
    )
    if latest["state"] in ("ACCEPTED", "ROLLED_BACK"):
        row = d._journal_rows(window / "journal.jsonl")[-1]
        need(
            d._same(row.get("personal"), _binding(hold["reservation"])),
            "personal generation changed",
        )
    return source, target, window, meta, latest["state"]


def settle(path, pair, host, consumer, run, sleep, *, fault=None):
    """Inspect a sealed outcome. Only proven cancellation permits an interrupted return."""
    inst = pair[0].read()["installation"]
    with gate._gate_lock(inst):
        hold = gate._read_hold(inst)
        with d._lock(inst):
            bound = _bound(path, pair, consumer, hold, inst)
        need("opening" not in hold, "personal window already verified; inspect opening")
        proof = host.prove(hold)
        reservation = hold["reservation"]
        request = reservation["request"]
        result = proof["outcome"]
        need(
            proof["operation"] == request["operation"]
            and proof["hold_sha256"] == digest(d.canonical_document(hold))
            and proof["exclusive"] is True
            and proof["sealed"] is True
            and result in ("cancelled", "applied"),
            "ambiguous archive operation",
        )
        with d._lock(inst):
            need(
                gate._read_hold(inst) == hold and bound == _bound(path, pair, consumer, hold, inst),
                "personal hold changed",
            )
            source, target, window, meta, state = bound
            if result == "cancelled":
                if "handoff" in hold:
                    need(_snapshots_match(window, hold), "personal snapshots changed")
                need(proof["pin"] == reservation["before"], "wrong source pin")
                identity = request["source"]
                side = source
                if state not in ("ROLLED_BACK", "UNOPENED"):
                    need(host.check("recovery", hold) is True, "return not reconciled")
                    d._journal(window, "rollback_started")
                    _drain(window, host, pair[1], fault)
                    _artifacts(pair, run)
                    _install(
                        path, window, target, source, host, run, sleep, meta["untouched"], fault
                    )
                    d._journal(window, "ROLLED_BACK", personal=_binding(reservation))
            else:
                handoff = hold.get("handoff")
                need(
                    handoff
                    and handoff["request"]["reservation"] == reservation
                    and handoff["after"] == proof["pin"]
                    and state == "ACCEPTED",
                    "unconfirmed personal handoff",
                )
                identity = handoff["request"]["target"]
                side = target
                need(
                    gate.window_identity(target.check(path)["installation"]) == identity,
                    "personal target changed",
                )
            side.check(path)
            need(
                digest(d._private_bytes(Path(identity["manifest_path"])))
                == identity["manifest_sha256"],
                "personal manifest changed",
            )
            latest = d.last_window(inst)
        _check(consumer, identity)
        with d._lock(inst):
            need(
                gate._read_hold(inst) == hold
                and latest == d.last_window(inst)
                and _bound(path, pair, consumer, hold, inst)[:4] == bound[:4],
                "personal window changed",
            )
            side.check(path)
            need(
                digest(d._private_bytes(Path(identity["manifest_path"])))
                == identity["manifest_sha256"],
                "manifest changed during archive check",
            )
            if "handoff" in hold:
                need(_snapshots_match(window, hold), "personal snapshots changed")
            if result == "applied":
                need(
                    gate.window_identity(side.read()["installation"]) == identity,
                    "archive inputs changed",
                )
            need(host.check("confirmed", side) is True, "personal services or hold changed")
            # The archive exclusion outlives ingress release. This receipt
            # authorizes inspection for opening, never an automatic retry.
            opening = dict(
                proof=proof,
                identity=identity,
                window=latest,
                generation=reservation["generation"],
                cohort=_cohort(host, side, path),
                verified_ns=time.time_ns(),
            )
            gate._write_hold(inst, dict(hold, opening=opening))
            return result


def finish(path, pair, host, consumer):
    """Stage archive closure. Only independent confirmation can retire the hold."""
    inst = pair[0].read()["installation"]
    with gate._gate_lock(inst):
        hold = gate._read_hold(inst)
        need(hold and "opening" in hold, "no verified personal opening")
        need("closure" not in hold, "personal closure already staged")
        opening = hold["opening"]
        proof = opening["proof"]
        original = {k: v for k, v in hold.items() if k != "opening"}
        need(
            proof["hold_sha256"] == digest(d.canonical_document(original))
            and proof["outcome"] in ("applied", "cancelled"),
            "opening evidence differs",
        )
        with d._lock(inst):
            source, target, _, _, _ = _bound(path, pair, consumer, hold, inst)
            side = target if proof["outcome"] == "applied" else source
            side.check(path)
            need(
                d.last_window(inst) == opening["window"] and host.check("opened", side) is True,
                "fresh poll evidence missing",
            )
        closed = host.closed(opening)
        need(
            closed["closed"] is True
            and closed["pin"] == proof["pin"]
            and closed["opening_sha256"] == digest(d.canonical_document(opening)),
            "unconfirmed archive closure",
        )
        _check(consumer, opening["identity"])
        with d._lock(inst):
            need(
                gate._read_hold(inst) == hold and d.last_window(inst) == opening["window"],
                "opening changed",
            )
            _bound(path, pair, consumer, hold, inst)
            side.check(path)
            identity = opening["identity"]
            need(
                digest(d._private_bytes(Path(identity["manifest_path"])))
                == identity["manifest_sha256"]
                and host.check("opened", side) is True,
                "open inventory changed",
            )
            need(d._same(_cohort(host, side, path), opening["cohort"]), "personal readers changed")
            gate._write_hold(inst, dict(hold, closure=closed))
            return "awaiting_confirmation"
