"""Backup-bound window and maintenance lifecycle on an isolated deployment fixture."""

import json
import sqlite3
import time
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import patch

import test_hub_deploy as fixture
import test_hub_deploy_ticket as admission_fixture

from hermes_codex_router.nightly_maintenance import EffectNotSent, NightlyMaintenance
from scripts import hub_deploy as deploy
from scripts import hub_deploy_nightly as nightly
from scripts import hub_deploy_ticket as ticket


class ProcessLost(BaseException):
    pass


class SimulatedMaintenance(NightlyMaintenance):
    def __init__(self, runner, manager):
        super().__init__(deploy, runner, lambda _: None, manager=manager)
        self.monitor_run = 0
        self.monitor_us = 0
        self.scheduled_monitor_running = False
        self.monitor_good = True
        self.before_stop = lambda: None

    def prepare(self, plan):
        self._inventory(plan)
        self.initial = {name: self._observe(name) for name in (*self.services, self.timer)}
        self.native = self._native()
        self._quiescent()
        return {"native": self.native, "initial": self.initial}

    def _load_profile(self):
        pass

    def _require_isolation(self):
        pass

    def _native(self, *, check_binary=False):
        return {"listener": 101}

    def _quiescent(self):
        self.before_stop()
        deploy.need(not deploy._busy(self.plan["installation"]), "work appeared")

    def _ready(self, name):
        deploy.need(self._observe(name) == "active", "not active")

    def _properties(self, name, keys):
        state = self.manager.states[name]
        if name == self.monitor and state == "active":
            self.manager.states[name] = state = "inactive"
            self.monitor_run += 1
            self.monitor_us = time.monotonic_ns() // 1000
        data = {
            "Type": "oneshot",
            "Result": "success" if self.monitor_good else "failed",
            "ExecMainStatus": "0",
            "ExecMainStartTimestampMonotonic": str(self.monitor_us),
            "InvocationID": str(self.monitor_run),
            "ActiveState": state,
            "SubState": "dead" if state == "inactive" else "running",
            "Job": "",
            "MainPID": "0" if state == "inactive" else "123",
            "ControlGroup": "",
        }
        if name == self.monitor and self.scheduled_monitor_running:
            data.update(ActiveState="activating", SubState="start", Job="123", MainPID="456")
        return {key: data[key] for key in keys}


class NightlyTests(admission_fixture.TicketFixture):
    def setUp(self):
        super().setUp()
        self.accepted_manifest()
        original = self.manifest_dir
        self.manifest_dir = self.ops / "window-00000000000000000001-example"
        original.rename(self.manifest_dir)
        self.release_manifest = self.manifest_dir / deploy.MANIFEST
        self.snapshot = self.manifest_dir / self.snapshot.name
        self.accepted_manifest()
        self.test_manifest = self.release_manifest
        self.manager = fixture.FakeManager(self.install)
        self.manager.states["codex.service"] = "failed"
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE provider_jobs (agent_id TEXT, status TEXT)")
        self.plan = self.plan_dir
        self.sleeps = []
        self.fail_verify_old = False
        self.archive = self.base / "runs"
        self.archive.mkdir(mode=0o700)
        self.start = 1795832105
        self.now = self.start + 120
        self.clock = 0
        self.budget = nightly.Budget(
            self.now + 300, 120, now=lambda: self.now, clock=lambda: self.clock
        )
        self.ops_adapter = SimulatedMaintenance(self.combined_runner, self.manager)
        self.ops_adapter.check_budget = self.budget.before_effect

    def publish(self, *, covered=True):
        projected = self.read()
        request = nightly.Request(
            self.plan_dir,
            self.plan_digest,
            projected["sha256"],
            self.archive,
            "20261128T021505Z-12345678",
            self.start,
        )
        path = self.archive / request.run_id
        path.mkdir(mode=0o700)
        (path / "bundle").mkdir(mode=0o700)
        bundle = path / "bundle/manifest.json"
        self.write_private(
            bundle,
            deploy.canonical_document(
                {
                    "format": 1,
                    "hub_baseline_sha256": projected["ticket"]["before_sha256"],
                }
            ),
        )
        self.write_private(
            path / "SUCCESS.json",
            deploy.canonical_document(
                {
                    "run_id": request.run_id,
                    "completed_at": self.start + 60,
                    "hub_snapshot": "c" * 64,
                    "home_snapshot": "d" * 64,
                    "manifest_sha256": ticket.file_ref(bundle)["sha256"],
                    "attachment_coverage": {"satisfies_update_artifact_precondition": covered},
                }
            ),
        )
        return request

    def combined_runner(self, argv, **kwargs):
        argv = list(map(str, argv))
        if argv[0] == "busctl":
            result = self.read_command(argv)
            if argv[-1] == "ExecStartEx" and self.manager.calls.count(("reload",)) == 1:
                response = json.loads(result.stdout)
                command = response["data"][0]
                saved = deploy.verify_saved_plan(self.plan_dir, check_live=False)
                cli = deploy._runtime_cli(saved["new_runtime"])
                command[0] = command[1][0] = cli
                if command[1][2] == self.old_state["claude_config"]:
                    command[1][2] = saved["candidate_config"]
                return SimpleNamespace(stdout=json.dumps(response))
            return result
        if argv[5:7] == ["release-manifest", "backup-inputs"]:
            return self.read_command(argv)
        if argv[5:7] == ["release-manifest", "verify"]:
            path = Path(argv[7])
            if path == self.test_manifest:
                return SimpleNamespace(stdout=path.read_text())
            data = json.loads(path.read_bytes())
            deploy.need(
                ticket.file_ref(Path(data["state_backup"]["path"]))["sha256"]
                == data["state_backup"]["sha256"],
                "damaged backup",
            )
            data["active_artifact"]["git_sha"] = self.new_sha
            data["rollback_artifact"]["git_sha"] = self.old_sha
            return SimpleNamespace(stdout=json.dumps({"ok": True, **data}))
        return fixture.WindowFixture.window_runner(
            cast(fixture.WindowFixture, self), argv, **kwargs
        )

    def execute(self, request):
        return nightly.execute(
            self.install,
            request,
            self.budget,
            self.ops_adapter,
            now=lambda: self.now,
            load=lambda: 0,
        )

    def observe(self, request):
        observer = SimulatedMaintenance(self.combined_runner, self.manager)
        observer.monitor_run = self.ops_adapter.monitor_run
        observer.monitor_us = self.ops_adapter.monitor_us
        observer.monitor_good = self.ops_adapter.monitor_good
        return nightly.observe(self.install, request, observer)

    def test_execute_binds_under_lock_observer_pins_result_and_retry_reads_original(self):
        request = self.publish()
        real = self.manager.stop

        def stop(unit):
            with self.assertRaises(BlockingIOError), deploy._lock(self.install):
                self.fail("service effect outside the deploy lock")
            status = nightly.read_status(self.install, request)
            self.assertEqual(status["outcome"], "INSPECTION_REQUIRED")
            self.assertEqual(len(status["backup_receipt_sha256"]), 64)
            real(unit)

        with patch.object(self.manager, "stop", side_effect=stop):
            pending = self.execute(request)
        self.assertEqual(pending["outcome"], "INSPECTION_REQUIRED")
        self.assertEqual(
            self.manager.calls[:3],
            [("stop", "monitor.timer"), ("stop", "controller.service"), ("stop", "worker.service")],
        )
        before = list(self.manager.calls)
        self.assertEqual(self.execute(request), pending)
        confirmed = self.observe(request)
        self.assertEqual(confirmed["outcome"], "ACCEPTED")
        self.assertIn("state_backup", confirmed)
        self.clock = 1000
        self.hub.write_text("{}")
        self.assertEqual(self.execute(request), confirmed)
        self.assertEqual(self.manager.calls, before)
        with self.assertRaisesRegex(deploy.Refused, "different request"):
            self.execute(replace(request, ticket_sha256="f" * 64))

    def test_observer_rechecks_kit_and_retries_lost_capsule_publication_receipt(self):
        request = self.publish()
        pending = self.execute(request)
        # Bind the optional unattended evidence when the fixture plan is created; external
        # publishing and kit custody have independent tests on real files.
        plan = deploy.verify_saved_plan(self.plan_dir, check_live=False)
        plan["unattended"] = {"toolchain_sha256": "b" * 64, "capsules": str(self.base / "capsules")}
        bound = deploy.bind_plan(plan)
        self.write_private(self.plan_dir / "plan.json", deploy.canonical_document(bound))
        request = replace(request, plan_sha256=bound["sha256"])
        window = self.ops / pending["id"]
        metadata = json.loads((window / "metadata.json").read_bytes())
        metadata["nightly"]["plan_sha256"] = metadata["plan_sha256"] = request.plan_sha256
        self.write_private(window / "metadata.json", deploy.canonical_document(metadata))
        with (
            patch(
                "hermes_codex_router.nightly_selection.verify_kit",
                side_effect=ValueError("wrong kit"),
            ),
            patch.object(ticket, "publish_capsule") as publish,
        ):
            with self.assertRaisesRegex(ValueError, "wrong kit"):
                self.observe(request)
            publish.assert_not_called()
        with (
            patch("hermes_codex_router.nightly_selection.verify_kit") as pin,
            patch.object(ticket, "publish_capsule", side_effect=[ProcessLost(), None]) as publish,
        ):
            with self.assertRaises(ProcessLost):
                self.observe(request)
            self.assertEqual(
                nightly.read_status(self.install, request)["outcome"], "INSPECTION_REQUIRED"
            )
            self.assertEqual(self.observe(request)["outcome"], "ACCEPTED")
            self.assertEqual(pin.call_count, 2)
            self.assertEqual(publish.call_count, 2)

    def test_backup_refusal_and_short_budget_leave_services_untouched(self):
        request = self.publish(covered=False)
        with self.assertRaisesRegex(deploy.Refused, "coverage"):
            self.execute(request)
        self.clock = 181
        with self.assertRaisesRegex(deploy.Refused, "budget"):
            self.execute(request)
        self.assertEqual(self.manager.calls, [])

    def test_failed_candidate_start_rolls_back_without_replaying_it(self):
        request = self.publish()
        self.manager.fail_start = True
        self.assertEqual(self.execute(request)["outcome"], "INSPECTION_REQUIRED")
        result = self.observe(request)
        self.assertEqual(result["outcome"], "ROLLED_BACK")
        self.assertEqual(result["git_sha"], self.old_sha)
        self.assertEqual(self.manager.calls.count(("start", self.install["controller_unit"])), 2)

    def test_scheduled_monitor_finishes_before_any_service_stop(self):
        request = self.publish()
        self.ops_adapter.scheduled_monitor_running = True
        calls_while_waiting = []

        def finish_monitor(_):
            calls_while_waiting.append(list(self.manager.calls))
            self.ops_adapter.scheduled_monitor_running = False

        self.ops_adapter.sleep = finish_monitor
        self.execute(request)
        self.assertEqual(calls_while_waiting, [[("stop", "monitor.timer")]])
        self.assertEqual(self.observe(request)["outcome"], "ACCEPTED")

    def test_work_arriving_while_monitor_drains_prevents_service_stop(self):
        request = self.publish()
        self.ops_adapter.scheduled_monitor_running = True

        def admit_job(_):
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute("INSERT INTO provider_jobs VALUES ('fixture','queued')")
            self.ops_adapter.scheduled_monitor_running = False

        self.ops_adapter.sleep = admit_job
        self.execute(request)
        self.assertEqual(self.observe(request)["outcome"], "ROLLED_BACK")
        self.assertNotIn(("stop", "controller.service"), self.manager.calls)
        self.assertEqual(len(deploy._busy(self.install)), 1)

    def test_monitor_wait_cannot_spend_recovery_reserve(self):
        request = self.publish()
        self.clock = self.budget.cutoff - 0.5
        self.ops_adapter.scheduled_monitor_running = True
        self.ops_adapter.sleep = self.budget.sleep
        result = self.execute(request)
        rows = deploy._journal_rows(self.ops / result["id"] / "journal.jsonl")
        self.assertIn({"phase": "apply_failed", "error": "nightly execution budget expired"}, rows)
        self.assertIn(
            {
                "phase": "nightly_monitor_incomplete",
                "role": "old_runtime",
                "reason": "monitor not idle",
            },
            rows,
        )
        self.assertEqual(
            self.manager.calls, [("stop", "monitor.timer"), ("start", "monitor.timer")]
        )
        self.assertEqual(self.observe(request)["outcome"], "INSPECTION_REQUIRED")

    def test_monitor_timeout_preserves_services_until_explicit_recovery(self):
        request = self.publish()
        self.ops_adapter.scheduled_monitor_running = True

        def advance(seconds):
            self.clock += seconds

        self.ops_adapter.sleep = advance
        with patch("hermes_codex_router.nightly_maintenance.time", wraps=time) as clock:
            clock.monotonic.side_effect = lambda: self.clock
            result = self.execute(request)
        self.assertEqual(self.clock, 60)
        self.assertEqual(self.observe(request)["outcome"], "INSPECTION_REQUIRED")
        self.assertEqual(
            self.manager.calls, [("stop", "monitor.timer"), ("start", "monitor.timer")]
        )
        rows = deploy._journal_rows(self.ops / result["id"] / "journal.jsonl")
        self.assertIn(
            {"phase": "apply_failed", "error": "monitor did not become idle before timeout"}, rows
        )
        self.assertNotIn("nightly_cutover", [row["phase"] for row in rows])
        self.assertEqual(self.execute(request), result)
        fresh = SimulatedMaintenance(self.combined_runner, self.manager)
        nightly.recover(self.install, request, self.budget, fresh)
        self.ops_adapter = fresh
        verified = self.observe(request)
        self.assertEqual((verified["outcome"], verified["git_sha"]), ("ROLLED_BACK", self.old_sha))
        self.assertEqual(self.manager.calls.count(("stop", "monitor.timer")), 1)

    def test_inactive_timer_stays_inactive(self):
        request = self.publish()
        timer = self.install["monitor_timer"]
        self.manager.states[timer] = "inactive"
        self.execute(request)
        self.assertEqual(self.observe(request)["outcome"], "ACCEPTED")
        self.assertNotIn(("start", timer), self.manager.calls)
        self.assertNotIn(("stop", timer), self.manager.calls)

    def test_damaged_backup_cannot_be_confirmed(self):
        request = self.publish()
        result = self.execute(request)
        self.assertEqual(result["outcome"], "INSPECTION_REQUIRED")
        (self.ops / result["id"] / "state.db").write_bytes(b"damaged")
        with self.assertRaisesRegex(deploy.Refused, "damaged"):
            self.observe(request)
        self.assertEqual(nightly.read_status(self.install, request), result)

    def test_refusal_after_closing_admission_preserves_arriving_job(self):
        request = self.publish()
        real = self.manager.stop

        def stop(unit):
            real(unit)
            if unit == self.install["controller_unit"]:
                with closing(sqlite3.connect(self.db)) as db, db:
                    db.execute("INSERT INTO provider_jobs VALUES ('fixture','queued')")

        with patch.object(self.manager, "stop", side_effect=stop):
            self.execute(request)
        self.assertEqual(self.observe(request)["outcome"], "ROLLED_BACK")
        self.assertNotIn(("stop", "worker.service"), self.manager.calls)
        self.assertEqual(len(deploy._busy(self.install)), 1)
        self.assertEqual(
            [name for op, name in self.manager.calls if op == "start"],
            ["controller.service", "monitor.service", "monitor.timer"],
        )

    def test_incomplete_monitor_cannot_be_confirmed(self):
        request = self.publish()
        self.ops_adapter.monitor_good = False
        result = self.execute(request)
        self.assertEqual(result["outcome"], "INSPECTION_REQUIRED")
        self.assertEqual(self.observe(request), result)
        last = deploy.last_window(self.install)
        assert last is not None
        self.assertEqual(last["state"], "CORE_HEALTHY_MONITOR_INCOMPLETE")

    def test_expiry_during_forward_work_reserves_time_to_restore(self):
        request = self.publish()
        real = self.manager.stop

        def expired(unit):
            real(unit)
            self.clock = 181

        with patch.object(self.manager, "stop", side_effect=expired):
            self.execute(request)
        self.assertTrue(self.budget.recovering)
        self.assertEqual(self.observe(request)["outcome"], "ROLLED_BACK")
        self.assertEqual(self.manager.states[self.install["monitor_timer"]], "active")
        self.assertNotIn(("stop", "worker.service"), self.manager.calls)

    def test_hard_loss_after_stop_requires_explicit_recovery(self):
        request = self.publish()
        real = self.manager.stop

        def interrupted(unit):
            real(unit)
            if unit == "controller.service":
                raise ProcessLost

        with (
            patch.object(self.manager, "stop", side_effect=interrupted),
            self.assertRaises(ProcessLost),
        ):
            self.execute(request)
        calls = list(self.manager.calls)
        self.assertEqual(self.execute(request)["outcome"], "INSPECTION_REQUIRED")
        self.assertEqual(self.observe(request)["outcome"], "INSPECTION_REQUIRED")
        self.assertEqual(self.manager.calls, calls)
        fresh = SimulatedMaintenance(self.combined_runner, self.manager)
        nightly.recover(self.install, request, self.budget, fresh)
        self.ops_adapter = fresh
        self.assertEqual(self.observe(request)["outcome"], "ROLLED_BACK")
        self.assertNotIn(("stop", "worker.service"), self.manager.calls)

    def test_hard_loss_after_switch_can_restore_files_and_preserve_new_database_rows(self):
        request = self.publish()
        real = self.manager.reload

        def interrupted():
            real()
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute("CREATE TABLE retained (message TEXT)")
                db.execute("INSERT INTO retained VALUES ('retained')")
            raise ProcessLost

        with (
            patch.object(self.manager, "reload", side_effect=interrupted),
            self.assertRaises(ProcessLost),
        ):
            self.execute(request)
        self.assertEqual(self.execute(request)["outcome"], "INSPECTION_REQUIRED")
        fresh = SimulatedMaintenance(self.combined_runner, self.manager)
        nightly.recover(self.install, request, self.budget, fresh)
        self.ops_adapter = fresh
        self.assertEqual(self.observe(request)["outcome"], "ROLLED_BACK")
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT message FROM retained").fetchone(), ("retained",))

    def test_readonly_status_reports_lock_contention(self):
        request = self.publish()
        with deploy._lock(self.install):
            self.assertEqual(
                nightly.inspect_status(self.install, request)["outcome"], "INSPECTION_REQUIRED"
            )
        self.assertEqual(nightly.inspect_status(self.install, request)["outcome"], "REFUSED")

    def test_isolation_checks_inactive_units_without_a_cgroup(self):
        maint = self.ops_adapter
        maint._inventory(deploy.verify_saved_plan(self.plan_dir))
        control = self.manager.property

        def props(unit, key):
            if key == "ControlGroup" and unit != maint.monitor:
                return "/app.slice/" + unit
            return control(unit, key)

        identity = SimpleNamespace(cgroup="0::/app.slice/executor.service")
        with (
            patch.object(self.manager, "property", side_effect=props),
            patch(
                "hermes_codex_router.nightly_maintenance.process_identity", return_value=identity
            ),
        ):
            NightlyMaintenance._require_isolation(maint)
            identity.cgroup = "0::/app.slice/controller.service/child"
            with self.assertRaisesRegex(deploy.Refused, "belongs to the restart set"):
                NightlyMaintenance._require_isolation(maint)

    def test_hard_loss_during_rollback_does_not_repeat_ambiguous_start(self):
        self.check_prior_start(ProcessLost, expect_restored=False)

    def test_explicit_not_sent_can_be_recovered(self):
        self.check_prior_start(EffectNotSent, expect_restored=True)

    def check_prior_start(self, error, *, expect_restored):
        request = self.publish()
        real_stop = self.manager.stop

        def interrupted(unit):
            real_stop(unit)
            if unit == "controller.service":
                raise ProcessLost

        with (
            patch.object(self.manager, "stop", side_effect=interrupted),
            self.assertRaises(ProcessLost),
        ):
            self.execute(request)
        real_start = self.manager.start

        def start(unit):
            if unit == "controller.service":
                raise error("interrupted")
            real_start(unit)

        self.ops_adapter = SimulatedMaintenance(self.combined_runner, self.manager)
        with patch.object(self.manager, "start", side_effect=start):
            if error is ProcessLost:
                with self.assertRaises(ProcessLost):
                    nightly.recover(self.install, request, self.budget, self.ops_adapter)
            else:
                nightly.recover(self.install, request, self.budget, self.ops_adapter)
        fresh = SimulatedMaintenance(self.combined_runner, self.manager)
        nightly.recover(self.install, request, self.budget, fresh)
        self.ops_adapter = fresh
        outcome = self.observe(request)["outcome"]
        self.assertEqual(outcome, "ROLLED_BACK" if expect_restored else "INSPECTION_REQUIRED")
        self.assertEqual(
            self.manager.states["controller.service"], "active" if expect_restored else "inactive"
        )

    def test_termination_during_monitor_uses_recovery_reserve(self):
        request = self.publish()
        real = self.manager.start

        def start(unit):
            real(unit)
            if unit == "monitor.service":
                self.budget.request_stop(None, None)

        with patch.object(self.manager, "start", side_effect=start):
            self.execute(request)
        self.assertTrue(self.budget.recovering)
        self.assertEqual(self.observe(request)["outcome"], "ROLLED_BACK")
        self.assertEqual(self.manager.calls.count(("start", "monitor.timer")), 1)

    def test_cli_unexpected_sqlite_failure_is_inspection(self):
        request = self.publish()
        with (
            patch.object(deploy, "load_installation", side_effect=sqlite3.OperationalError),
            patch("builtins.print") as output,
        ):
            code = nightly.main(
                [
                    "status",
                    "--installation",
                    str(self.input),
                    "--plan",
                    str(request.plan),
                    "--plan-sha256",
                    request.plan_sha256,
                    "--ticket-sha256",
                    request.ticket_sha256,
                    "--runs-dir",
                    str(request.runs_dir),
                    "--run-id",
                    request.run_id,
                    "--run-started-at",
                    str(request.run_started_at),
                ]
            )
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(output.call_args.args[0])["outcome"], "INSPECTION_REQUIRED")


if __name__ == "__main__":
    unittest.main()
