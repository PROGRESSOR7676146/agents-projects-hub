#!/usr/bin/env python3
"""Execute or inspect one backup-bound, same-schema nightly Hub window."""

from __future__ import annotations

import argparse
import fcntl
import importlib.util
import json
import math
import os
import signal
import stat
import time
from dataclasses import dataclass
from pathlib import Path

from hermes_codex_router.nightly_maintenance import EffectNotSent, NightlyMaintenance

try:
    from scripts import hub_deploy_ticket as ticket
except ImportError:  # isolated Python beside the reviewed deploy sources
    spec = importlib.util.spec_from_file_location(
        "hub_deploy_ticket", Path(__file__).with_name("hub_deploy_ticket.py")
    )
    assert spec is not None and spec.loader is not None
    ticket = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ticket)

deploy = ticket.deploy
RECEIPT = "nightly-observation.json"
EXIT = {"ACCEPTED": 0, "ROLLED_BACK": 1, "INSPECTION_REQUIRED": 2, "REFUSED": 3}


@dataclass(frozen=True)
class Request:
    plan: Path
    plan_sha256: str
    ticket_sha256: str
    runs_dir: Path
    run_id: str
    run_started_at: float

    def binding(self):
        deploy.need(
            self.plan.is_absolute() and self.runs_dir.is_absolute(), "absolute paths required"
        )
        deploy.need(ticket.RUN_ID.fullmatch(self.run_id), "invalid backup run ID")
        deploy.need(
            deploy._HEX.fullmatch(self.plan_sha256) and deploy._HEX.fullmatch(self.ticket_sha256),
            "invalid plan or ticket digest",
        )
        deploy.need(
            math.isfinite(self.run_started_at) and self.run_started_at > 0,
            "invalid backup invocation start",
        )
        return {
            "version": 1,
            "plan_dir": str(self.plan),
            "plan_sha256": self.plan_sha256,
            "ticket_sha256": self.ticket_sha256,
            "runs_dir": str(self.runs_dir),
            "run_id": self.run_id,
            "run_started_at": self.run_started_at,
        }


class Budget:
    """Reserve time for restoration after the forward cutoff."""

    def __init__(
        self, deadline, recovery_seconds, *, monitor_service, now=time.time, clock=time.monotonic
    ):
        deploy.need(
            math.isfinite(deadline) and math.isfinite(recovery_seconds) and recovery_seconds > 0,
            "invalid execution budget",
        )
        self.clock = clock
        self.monitor_start = ["systemctl", "--user", "start", monitor_service]
        self.end = clock() + (deadline - now())
        self.cutoff = self.end - recovery_seconds
        self.recovering = False
        self.stop_requested = False

    def request_stop(self, _signum, _frame):
        self.stop_requested = True

    def remaining(self):
        deploy.need(self.recovering or not self.stop_requested, "nightly termination requested")
        end = self.end if self.recovering else self.cutoff
        left = end - self.clock()
        deploy.need(left > 0, "nightly execution budget expired")
        return left

    def run(self, argv):
        # Starting this oneshot synchronously waits for the entire monitor cycle.
        limit = 120 if argv == self.monitor_start else 45
        try:
            timeout = min(limit, self.remaining())
        except deploy.Refused as exc:
            raise EffectNotSent(str(exc)) from exc
        return deploy.run_command(argv, timeout=timeout)

    def sleep(self, seconds):
        deploy.need(self.remaining() > seconds, "nightly execution budget expired")
        time.sleep(seconds)

    def before_effect(self, boundary):
        if boundary.startswith("before:"):
            self.remaining()


def _window_for(installation, request):
    expected = request.binding()
    windows = []
    for window in Path(installation["ops_dir"]).glob("window-*"):
        data = json.loads(deploy._private_bytes(window / "metadata.json"))
        binding = data.get("nightly", {})
        if binding.get("run_id") != request.run_id:
            continue
        deploy.need(
            all(binding.get(key) == value for key, value in expected.items()),
            "backup run is already bound to a different request",
        )
        windows.append((window, data))
    deploy.need(len(windows) < 2, "multiple windows for the same backup run")
    return windows[0] if windows else None


def _state(window, data):
    return {
        "id": window.name,
        "run_id": data["nightly"]["run_id"],
        "plan_sha256": data["plan_sha256"],
        "ticket_sha256": data["nightly"]["ticket_sha256"],
        "backup_receipt_sha256": data["nightly"]["backup_receipt_sha256"],
    }


def read_status(installation, request):
    match = _window_for(installation, request)
    if match is None:
        return {"outcome": "REFUSED", "reason": "no window for backup run"}
    window, data = match
    expected = _state(window, data)
    observed = window / RECEIPT
    if observed.exists() or observed.is_symlink():
        record = json.loads(deploy._private_bytes(observed))
        deploy.need(
            record.get("outcome") in {"ACCEPTED", "ROLLED_BACK"}
            and all(record.get(k) == v for k, v in expected.items()),
            "observation changed",
        )
        return record
    return {**expected, "outcome": "INSPECTION_REQUIRED"}


def inspect_status(installation, request):
    """A read-only status must distinguish an unconsumed run from lock contention."""
    lock = Path(installation["ops_dir"]) / "deploy.lock"
    try:
        fd = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return read_status(installation, request)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"outcome": "INSPECTION_REQUIRED", "reason": "deployment lock held"}
        return read_status(installation, request)
    finally:
        os.close(fd)


def _verify_plan_toolchain(plan):
    from hermes_codex_router.nightly_compatibility import KIT_INFO
    from hermes_codex_router.nightly_selection import verify_kit

    evidence = plan.get("unattended")
    if evidence is None:
        deploy.need(
            not Path(__file__).with_name(KIT_INFO).exists(),
            "qualified runner requires an unattended plan",
        )
        return
    verify_kit(__file__, "hub_deploy_nightly.py", evidence["toolchain_sha256"])


class Admission:
    def __init__(self, installation, request, budget, maintenance, *, now=time.time):
        self.installation = installation
        self.request = request
        self.budget = budget
        self.maintenance = maintenance
        self.now = now
        self.binding = {}

    def admit(self):
        match = _window_for(self.installation, self.request)
        if match is not None:
            return read_status(self.installation, self.request)
        self.budget.remaining()
        previous = deploy.last_window(self.installation)
        if previous is not None:
            prior = Path(self.installation["ops_dir"]) / previous["id"]
            data = json.loads(deploy._private_bytes(prior / "metadata.json"))
            if "nightly" in data:
                receipt = prior / RECEIPT
                deploy.need(
                    receipt.is_file(), "previous nightly window awaits independent observation"
                )
                result = json.loads(deploy._private_bytes(receipt))
                deploy.need(
                    previous["state"] == result.get("outcome") == "ACCEPTED"
                    and all(result.get(k) == v for k, v in _state(prior, data).items()),
                    "previous nightly outcome needs inspection",
                )
        saved = deploy.verify_saved_plan(self.request.plan)
        _verify_plan_toolchain(saved)
        projected = ticket.project(
            self.installation, self.request.plan, self.request.plan_sha256, self.maintenance.runner
        )
        deploy.need(projected["sha256"] == self.request.ticket_sha256, "admission ticket changed")
        body = projected["ticket"]
        receipt = ticket.verify_backup(
            self.request.runs_dir,
            self.request.run_id,
            body["before_sha256"],
            run_started_at=self.request.run_started_at,
            now=self.now,
        )
        self.binding = {
            **self.request.binding(),
            "backup_receipt_sha256": receipt,
            "ticket": body,
        }
        return None

    def prepare(self, plan):
        baseline = self.maintenance.prepare(plan)
        if "supervision" in baseline:
            self.maintenance.bind_pollers(plan, self.binding, baseline)
        self.binding["maintenance"] = baseline

    def check_budget(self):
        self.budget.remaining()

    def files_installing(self):
        self.maintenance.files_installing = True

    def recover(self, window, metadata):
        self.budget.recovering = True
        return self.maintenance.recover(window, metadata, self.budget.before_effect)


def execute(installation, request, budget, maintenance, *, now=time.time, load=None):
    admission = Admission(installation, request, budget, maintenance, now=now)
    deploy.apply_window(
        installation,
        request.plan,
        maintenance.manager,
        maintenance.runner,
        maintenance.sleep,
        expected_digest=request.plan_sha256,
        nightly=admission,
        fault=budget.before_effect,
        **({} if load is None else {"load": load}),
    )
    return read_status(installation, request)


def _match_files(plan, role):
    for entry in plan["files"]:
        path = Path(entry["path"])
        data = deploy._file_bytes(path)
        expected = entry[role]
        if expected is None:
            deploy.need(data is None, "unexpected managed file")
        else:
            deploy.need(
                data is not None
                and ticket.file_ref(path)["sha256"] == expected["sha256"]
                and stat.S_IMODE(path.stat().st_mode)
                == entry["mode" if role == "before" else "after_mode"],
                "managed file drift",
            )


def _verify_snapshot(window, plan, metadata, rows, runner):
    manifest = window / deploy.MANIFEST
    pinned = [row["sha256"] for row in rows if row["phase"] == "manifest_bound"]
    descriptor = ticket.file_ref(manifest)
    deploy.need(pinned == [descriptor["sha256"]], "in-window manifest changed")
    result = ticket.runtime_json(
        plan["new_runtime"],
        runner,
        "release-manifest",
        "verify",
        str(manifest),
        "--state",
        plan["installation"]["state_db"],
    )
    expected = metadata["nightly"]["ticket"]
    backup = ticket.file_ref(window / "state.db")
    deploy.need(
        result["ok"] is True
        and result["configuration"] == expected["after"]["primary_configuration"]
        and result["state_backup"] == {**backup, "schema_version": plan["state_schema"]}
        and ticket.file_ref(manifest) == descriptor,
        "in-window snapshot or manifest verification failed",
    )
    for label, role in (("active_artifact", "target"), ("rollback_artifact", "rollback")):
        for key, value in {**expected[role]["wheel"], "git_sha": expected[role]["git_sha"]}.items():
            deploy.need(result[label][key] == value, "in-window artifact binding differs")
    return {"manifest": descriptor, "state_backup": backup}


def observe(installation, request, maintenance):
    """Verify the original terminal result with independent readback under the deploy lock."""
    with deploy._lock(installation):
        status = read_status(installation, request)
        if status["outcome"] != "INSPECTION_REQUIRED":
            return status
        match = _window_for(installation, request)
        assert match is not None
        window, data = match
        last = deploy.last_window(installation)
        if last is None or last["id"] != window.name or deploy._amendments(window):
            return status
        rows = deploy._journal_rows(window / "journal.jsonl")
        terminal = [i for i, row in enumerate(rows) if row["phase"] in deploy.WINDOW_DONE]
        if terminal != [len(rows) - 1] or last["state"] not in {"ACCEPTED", "ROLLED_BACK"}:
            return status
        if "supervision" in data["nightly"]["maintenance"]:
            return status
        record = readback(installation, request, maintenance, window, data, rows, last["state"])
        deploy._atomic_file(window / RECEIPT, deploy.canonical_document(record), 0o600)
        return record


def _verify_inputs(plan, maintenance, view):
    for unit, consumer in view["consumers"].items():
        argv = ticket.effective_argv(unit, maintenance.runner)
        deploy.need(
            ticket.digest(argv) == consumer["argv_sha256"], "loaded service command changed"
        )
    observed_inputs = ticket.runtime_json(
        plan["new_runtime"],
        maintenance.runner,
        "release-manifest",
        "backup-inputs",
        view["primary_configuration"]["path"],
        view["worker_configuration"]["path"],
    )
    deploy.need(
        observed_inputs.get("ok") is True
        and all(
            observed_inputs.get(key) == view[key]
            for key in ("projection_version", "databases", "registry")
        ),
        "installed backup input projection changed",
    )


def readback(installation, request, maintenance, window, data, rows, outcome):
    """Re-read live inputs with the deploy lock held. Never consult a saved observation."""
    plan = deploy.verify_saved_plan(request.plan, check_live=False)
    deploy.need(
        ticket.digest(plan) == request.plan_sha256 and plan["installation"] == installation,
        "saved plan differs from the original window",
    )
    _verify_plan_toolchain(plan)
    old = outcome == "ROLLED_BACK"
    role = "old_runtime" if old else "new_runtime"
    _match_files(plan, "before" if old else "after")
    maintenance.verify(window, plan, data, role)
    view = data["nightly"]["ticket"]["before" if old else "after"]
    _verify_inputs(plan, maintenance, view)
    snapshot = {} if old else _verify_snapshot(window, plan, data, rows, maintenance.runner)
    if not old and "unattended" in plan:
        ticket.publish_capsule(plan, Path(plan["unattended"]["capsules"]), maintenance.runner)
    return {
        **_state(window, data),
        **snapshot,
        "outcome": outcome,
        "git_sha": plan[role]["git_sha"],
    }


def recover(installation, request, budget, maintenance):
    """Explicit recovery only. Never continue the forward half of a bound run."""
    with deploy._lock(installation):
        match = _window_for(installation, request)
        deploy.need(match is not None, "backup run has no window")
        assert match is not None
        window, metadata = match
        deploy.need(
            "supervision" not in metadata["nightly"]["maintenance"],
            "supervised window requires its bound finalizer",
        )
        last = deploy.last_window(installation)
        deploy.need(last is not None and last["id"] == window.name, "window superseded")
        assert last is not None
        status = read_status(installation, request)
        rows = deploy._journal_rows(window / "journal.jsonl")
        if any(row["phase"] in deploy.WINDOW_DONE for row in rows):
            return status
        budget.recovering = True
        budget.remaining()
        plan = deploy.verify_saved_plan(request.plan, check_live=False)
        deploy.need(
            ticket.digest(plan) == request.plan_sha256 and plan["installation"] == installation,
            "saved plan differs from the original window",
        )
        _verify_plan_toolchain(plan)
        result = maintenance.resume_recovery(window, plan, metadata, rows, budget.before_effect)
        status = read_status(installation, request)
        if "reason" in result:
            status["reason"] = result["reason"]
        return status


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("execute", "observe", "status", "recover"))
    parser.add_argument("--installation", required=True, type=Path)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument("--ticket-sha256", required=True)
    parser.add_argument("--runs-dir", required=True, type=Path)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--run-started-at", required=True, type=float)
    parser.add_argument("--deadline", type=float)
    parser.add_argument("--recovery-reserve", type=float)
    parser.add_argument("--gateway-home", type=Path)
    args = parser.parse_args(argv)
    request = Request(
        args.plan,
        args.plan_sha256,
        args.ticket_sha256,
        args.runs_dir,
        args.run_id,
        args.run_started_at,
    )
    installation = None
    try:
        installation = deploy.load_installation(args.installation)
        if args.action == "status":
            result = inspect_status(installation, request)
        elif args.action == "observe":
            maintenance = NightlyMaintenance(
                deploy, lambda command: deploy.run_command(command, timeout=45), time.sleep
            )
            result = observe(installation, request, maintenance)
        else:
            deploy.need(
                args.deadline is not None
                and (args.action == "recover" or args.recovery_reserve is not None),
                "deadline and restoration reserve required",
            )
            reserve = 1 if args.action == "recover" else args.recovery_reserve
            budget = Budget(args.deadline, reserve, monitor_service=installation["monitor_service"])
            maintenance = NightlyMaintenance(
                deploy,
                budget.run,
                budget.sleep,
                gateway_home=args.gateway_home,
                check_budget=budget.before_effect,
            )
            previous = signal.signal(signal.SIGTERM, budget.request_stop)
            try:
                operation = recover if args.action == "recover" else execute
                result = operation(installation, request, budget, maintenance)
            finally:
                signal.signal(signal.SIGTERM, previous)
    except (Exception, KeyboardInterrupt) as exc:
        reason = str(exc) if isinstance(exc, deploy.Refused) else type(exc).__name__
        result = {"outcome": "INSPECTION_REQUIRED", "reason": reason}
        if args.action == "execute" and isinstance(
            exc, (deploy.Refused, EffectNotSent, FileNotFoundError)
        ):
            if installation is not None:
                try:
                    result = read_status(installation, request)
                except deploy.Refused:
                    result = {"outcome": "REFUSED"}
                except Exception:
                    result = {"outcome": "INSPECTION_REQUIRED"}
            else:
                result = {"outcome": "REFUSED"}
            result["reason"] = reason
    print(deploy.canonical_document(result).decode())
    return EXIT[result["outcome"]]


if __name__ == "__main__":
    raise SystemExit(main())
