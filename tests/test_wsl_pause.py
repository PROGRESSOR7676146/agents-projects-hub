from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

from hermes_codex_router import wsl_pause as wp

ORDER = [
    "worker@a.service",
    "agents-projects-hub-sender.service",
    "hermes-gateway.service",
    "controller.service",
]
SHA = "a" * 40


class FakeHost:
    """In-memory service manager and clock; work is driven by callbacks."""

    def __init__(self):
        self.t = 0.0
        self.units = {u: "active" for u in [*ORDER, "monitor.timer"]}
        self.units["monitor.service"] = "inactive"
        self.calls = []
        self.timers = set()
        self.gateway_busy = False
        self.gateway_left_work = False
        self.approval = False
        self.upgrade = False
        self.on_stop: Callable[[str], object] = lambda unit: None
        self.on_tick: Callable[[], object] = lambda: None
        self.stuck = set()
        self.counters = {
            "queued_work": 0, "pending_delivery": 0, "unknown_delivery": 3,
            "unknown_progress_delivery": 1, "unresolved_uncertain_execution": 0,
            "stalled_provider_work": 0,
        }  # fmt: skip
        self.revision = {"status": "converged", "git_sha": SHA}
        self.boot = "boot-1"

    def state(self, unit):
        return self.units.get(unit, "inactive")

    def settled_stopped(self, unit):
        return self.state(unit) in ("inactive", "failed")

    def stop(self, unit):
        self.calls.append(("stop", unit))
        if unit not in self.stuck:
            self.units[unit] = "inactive"
        self.on_stop(unit)

    def start(self, unit):
        self.calls.append(("start", unit))
        self.units[unit] = "active"

    def arm_resume(self, name, seconds, argv):
        self.calls.append(("arm", seconds, argv[-1]))
        self.timers.add(name)

    def disarm_resume(self, name):
        self.calls.append(("disarm", name))
        self.timers.discard(name)

    def upgrade_running(self):
        return self.upgrade

    def status(self):
        return {
            "reliability": dict(self.counters),
            "runtime_health": {"deployment_revision": dict(self.revision)},
        }

    def boot_id(self):
        return self.boot

    def now(self):
        return self.t

    def wall(self):
        return 1_800_000_000 + self.t

    def sleep(self, seconds):
        self.t += seconds
        self.on_tick()

    def approvals(self, db):
        return self.approval

    def gateway_idle(self):
        wp.need(not self.gateway_busy, "Gateway work is active or unknown")

    def gateway_pending(self):
        return self.gateway_left_work


class WslPauseTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.db_path = self.dir / "state.db"
        with sqlite3.connect(self.db_path) as db:
            db.executescript(
                "CREATE TABLE provider_jobs(job_id TEXT, status TEXT);"
                "CREATE TABLE agent_sessions(status TEXT, writer_mode TEXT);"
                "CREATE TABLE telegram_outbox(status TEXT, attempt_count INTEGER, available_at TEXT);"
                "INSERT INTO provider_jobs VALUES('old','result_ready');"  # stale, never blocks
            )
        (self.dir / "ops").mkdir()
        self.installation = {
            "restart_order": ORDER, "monitor_timer": "monitor.timer",
            "monitor_service": "monitor.service", "state_db": str(self.db_path),
            "ops_dir": str(self.dir / "ops"), "hub_config": "unused",
        }  # fmt: skip
        self.pause = self.dir / "ops" / "wsl-pause"
        self.host: Any = FakeHost()

    def sql(self, statement):
        with sqlite3.connect(self.db_path) as db:
            db.execute(statement)

    def drain(self, wait=600, resume_after=5400):
        return wp.drain(
            self.host, self.installation, wait_seconds=wait, resume_after=resume_after,
            resume_argv=["resume"],
        )  # fmt: skip

    def receipt(self):
        return json.loads((self.pause / "receipt.json").read_text())

    def stops(self):
        return [c[1] for c in self.host.calls if c[0] == "stop"]

    def assert_running(self):
        self.assertTrue(all(self.host.state(u) == "active" for u in [*ORDER, "monitor.timer"]))
        self.assertEqual(self.host.timers, set())

    def test_scheduler_children_get_user_runtime_directory(self):
        with patch.object(wp, "load_hub_config"):
            host = wp.Host(self.installation)
        for supplied in (None, "/example/runtime"):
            with self.subTest(supplied=supplied), patch.dict(os.environ, clear=True):
                if supplied is not None:
                    os.environ["XDG_RUNTIME_DIR"] = supplied
                result = host.run(
                    sys.executable, "-c", "import os; print(os.getenv('XDG_RUNTIME_DIR'))"
                )
                self.assertEqual(result.stdout.strip(), supplied or f"/run/user/{os.getuid()}")
                self.assertEqual(os.getenv("XDG_RUNTIME_DIR"), supplied)

    def test_quiet_hub_stops_timer_then_controller_first_and_records_receipt(self):
        self.assertEqual(self.drain(), wp.EXIT_OK)
        self.assertEqual(self.stops(), ["monitor.timer", *reversed(ORDER)])
        arm = next(i for i, c in enumerate(self.host.calls) if c[0] == "arm")
        self.assertLess(arm, self.host.calls.index(("stop", "monitor.timer")))
        receipt = self.receipt()
        self.assertEqual(receipt["outcome"], "STOPPED")
        self.assertEqual(self.host.calls[arm][2], receipt["pause_id"])
        self.assertEqual(receipt["before"]["unknown_delivery"], 3)
        self.assertGreaterEqual(
            receipt["shutdown_within_seconds"], wp.MIN_HANDOFF - wp.SHUTDOWN_MARGIN
        )
        self.assertTrue(all(self.host.state(u) == "inactive" for u in ORDER))

    def test_waits_for_running_turn_then_settles(self):
        self.sql("INSERT INTO provider_jobs VALUES('j','executing')")
        self.host.on_tick = lambda: (
            self.host.t >= 30
            and self.sql("UPDATE provider_jobs SET status='completed' WHERE job_id='j'")
        )
        self.assertEqual(self.drain(), wp.EXIT_OK)
        self.assertGreaterEqual(self.host.t, 30 + wp.SETTLE)

    def test_sending_answer_writer_approval_gateway_or_upgrade_refuse_without_effects(self):
        cases = {
            "sending": lambda: self.sql("INSERT INTO telegram_outbox VALUES('sending',1,'2000')"),
            "writer": lambda: self.sql("INSERT INTO agent_sessions VALUES('active','local')"),
            "approval": lambda: setattr(self.host, "approval", True),
            "gateway": lambda: setattr(self.host, "gateway_busy", True),
            "upgrade": lambda: setattr(self.host, "upgrade", True),
            "inactive unit": lambda: self.host.units.__setitem__("worker@a.service", "failed"),
        }
        for name, setup in cases.items():
            with self.subTest(name):
                self.setUp()
                setup()
                with self.assertRaises(wp.Refused):
                    self.drain(wait=60)
                self.assertFalse([c for c in self.host.calls if c[0] in ("stop", "arm")])
                self.assertFalse((self.pause / "receipt.json").exists())

    def test_due_answer_defers_only_for_grace(self):
        self.sql("INSERT INTO telegram_outbox VALUES('pending',0,'2000-01-01T00:00:00+00:00')")
        self.assertEqual(self.drain(wait=900), wp.EXIT_OK)
        self.assertGreaterEqual(self.host.t, wp.DUE_GRACE + wp.SETTLE)

    def test_late_retry_and_spent_answers_do_not_block(self):
        self.sql("INSERT INTO telegram_outbox VALUES('pending',0,'2999-01-01T00:00:00+00:00')")
        self.sql("INSERT INTO telegram_outbox VALUES('pending',20,'2000-01-01T00:00:00+00:00')")
        self.assertEqual(self.drain(), wp.EXIT_OK)
        self.assertLess(self.host.t, wp.DUE_GRACE)

    def test_work_admitted_before_intake_closed_finishes_before_next_stop(self):
        def on_stop(unit):
            if unit == "controller.service":
                self.sql("INSERT INTO provider_jobs VALUES('late','executing')")

        self.host.on_stop = on_stop
        self.host.on_tick = lambda: (
            self.host.t >= 100
            and self.sql("UPDATE provider_jobs SET status='completed' WHERE job_id='late'")
        )
        self.assertEqual(self.drain(), wp.EXIT_OK)
        self.assertGreaterEqual(self.host.t, 100)

    def test_work_that_never_finishes_restores_hub(self):
        def on_stop(unit):
            if unit == "controller.service":
                self.sql("INSERT INTO provider_jobs VALUES('late','executing')")

        self.host.on_stop = on_stop
        self.assertEqual(self.drain(wait=120), wp.EXIT_REFUSED)
        self.assert_running()
        refused = json.loads((self.pause / "drain-refused.json").read_text())
        self.assertEqual(refused["stopped_then_restarted"], ["monitor.timer", "controller.service"])
        self.assertEqual(self.receipt()["outcome"], "RESTORED")

    def test_work_interrupted_by_the_last_stop_restores_hub(self):
        def on_stop(unit):
            if unit == "worker@a.service":
                self.sql("INSERT INTO telegram_outbox VALUES('sending',1,'2000')")

        self.host.on_stop = on_stop
        self.assertEqual(self.drain(), wp.EXIT_REFUSED)
        self.assert_running()

    def test_gateway_work_interrupted_by_its_stop_restores_hub(self):
        def on_stop(unit):
            if unit == "hermes-gateway.service":  # a cron claim between idle read and stop
                self.host.gateway_left_work = True

        self.host.on_stop = on_stop
        self.assertEqual(self.drain(), wp.EXIT_REFUSED)
        self.assert_running()
        self.assertEqual(self.receipt()["outcome"], "RESTORED")

    def test_failed_restore_leaves_pausing_receipt_for_the_timer(self):
        self.host.stuck.add("hermes-gateway.service")
        real_start = self.host.start
        self.host.start = lambda unit: None  # starts fail during the drain's restore
        self.assertEqual(self.drain(), wp.EXIT_PARTIAL)
        receipt = self.receipt()
        self.assertEqual(receipt["outcome"], "PAUSING")
        self.assertEqual(len(self.host.timers), 1)
        with self.assertRaises(wp.Refused):
            self.drain()
        self.host.start = real_start
        self.host.stuck.clear()
        code = wp.resume(
            self.host, self.installation, pause_id=receipt["pause_id"], from_timer=True
        )
        self.assertEqual(code, wp.EXIT_OK)
        self.assertTrue(all(self.host.state(u) == "active" for u in ORDER))
        self.assertEqual(self.receipt()["outcome"], "RESUMED")

    def test_unit_that_does_not_stop_or_receipt_failure_restores_hub(self):
        self.host.stuck.add("hermes-gateway.service")
        self.assertEqual(self.drain(), wp.EXIT_REFUSED)
        self.assert_running()
        self.setUp()
        self.host.boot_id = lambda: (_ for _ in ()).throw(OSError("unreadable"))
        self.assertEqual(self.drain(), wp.EXIT_REFUSED)
        self.assert_running()

    def test_too_little_handoff_time_restores_hub(self):
        def on_stop(unit):
            if unit == "controller.service":  # work admitted just before intake closed
                self.sql("INSERT INTO provider_jobs VALUES('late','executing')")

        self.host.on_stop = on_stop
        self.host.on_tick = lambda: (
            self.host.t >= 1100
            and self.sql("UPDATE provider_jobs SET status='completed' WHERE job_id='late'")
        )
        self.assertEqual(self.drain(wait=1800, resume_after=1900), wp.EXIT_REFUSED)
        self.assert_running()
        refused = json.loads((self.pause / "drain-refused.json").read_text())
        self.assertEqual(refused["reason"], "too little time left before auto-resume")

    def test_second_drain_during_a_pause_refuses_and_keeps_the_receipt(self):
        self.assertEqual(self.drain(), wp.EXIT_OK)
        receipt = self.receipt()
        with self.assertRaises(wp.Refused):
            self.drain()
        self.assertEqual(self.receipt(), receipt)

    def test_unarmable_resume_timer_refuses_before_any_effect(self):
        path = self.dir / "installation.json"
        path.write_text(json.dumps(self.installation))
        failure = subprocess.CalledProcessError(1, "systemd-run")
        with patch.object(self.host, "arm_resume", side_effect=failure):
            with self.assertRaisesRegex(wp.Refused, "could not arm the resume timer"):
                self.drain()
            code = wp.main(
                ["drain", "--installation", str(path), "--wait-seconds", "60"],
                host_factory=lambda _: self.host,
            )
        self.assertEqual(code, wp.EXIT_REFUSED)
        self.assertEqual(self.stops(), [])
        self.assertFalse((self.pause / "receipt.json").exists())
        self.assert_running()
        self.assertTrue(any(call[0] == "disarm" for call in self.host.calls))

    def test_drain_refuses_while_release_lock_is_held(self):
        with wp.flock(self.dir / "ops" / "deploy.lock"):
            with self.assertRaises(wp.Refused):
                self.drain()
        self.assertEqual(self.host.calls, [])

    def test_resume_is_idempotent_and_timer_run_is_bound_to_its_pause(self):
        self.assertEqual(self.drain(), wp.EXIT_OK)
        pause_id = self.receipt()["pause_id"]
        self.assertEqual(wp.resume(self.host, self.installation, pause_id="other"), wp.EXIT_OK)
        self.assertEqual(self.host.state("controller.service"), "inactive")
        code = wp.resume(self.host, self.installation, pause_id=pause_id, from_timer=True)
        self.assertEqual(code, wp.EXIT_OK)
        self.assertEqual(len(self.host.timers), 1)  # left for --collect, not stopped from inside
        self.assertEqual(self.receipt()["outcome"], "RESUMED")
        self.assertEqual(wp.resume(self.host, self.installation), wp.EXIT_OK)
        self.assertEqual(self.host.state("controller.service"), "active")

    def test_manual_resume_disarms_the_timer(self):
        self.assertEqual(self.drain(), wp.EXIT_OK)
        self.assertEqual(wp.resume(self.host, self.installation), wp.EXIT_OK)
        self.assert_running()

    def test_verify_after_restart(self):
        self.assertEqual(self.drain(), wp.EXIT_OK)
        self.host.units = {u: "active" for u in [*ORDER, "monitor.timer"]}  # boot start
        self.host.boot = "boot-2"
        self.assertEqual(wp.verify(self.host, self.installation, 60), wp.EXIT_OK)
        result = json.loads((self.pause / "verify.json").read_text())
        self.assertEqual(result["outcome"], "VERIFIED")
        self.assertEqual(self.receipt()["outcome"], "VERIFIED")

    def test_verify_fails_without_restart_and_on_growth_or_revision(self):
        self.assertEqual(self.drain(), wp.EXIT_OK)
        self.host.units = {u: "active" for u in [*ORDER, "monitor.timer"]}
        self.assertEqual(wp.verify(self.host, self.installation, 20), wp.EXIT_FAILED)
        self.host.boot = "boot-2"
        self.host.counters["unknown_delivery"] = 4
        self.host.revision["git_sha"] = "b" * 40
        self.assertEqual(wp.verify(self.host, self.installation, 20), wp.EXIT_FAILED)
        problems = json.loads((self.pause / "verify.json").read_text())["problems"]
        self.assertEqual(
            problems,
            ["revision not converged on the paused revision", "unknown_delivery grew 3->4"],
        )

    def test_verify_fails_on_inventory_change_and_missing_counters(self):
        self.assertEqual(self.drain(), wp.EXIT_OK)
        self.host.units = {u: "active" for u in [*ORDER, "monitor.timer"]}
        self.host.boot = "boot-2"
        del self.host.counters["stalled_provider_work"]
        self.assertEqual(wp.verify(self.host, self.installation, 20), wp.EXIT_FAILED)
        self.installation["restart_order"] = ORDER[1:]
        self.assertEqual(wp.verify(self.host, self.installation, 20), wp.EXIT_FAILED)
        problems = json.loads((self.pause / "verify.json").read_text())["problems"]
        self.assertIn("Hub unit inventory changed since the drain", problems)

    def test_missing_counters_or_malformed_revision_refuse_before_any_effect(self):
        del self.host.counters["unknown_delivery"]
        with self.assertRaises(wp.Refused):
            self.drain()
        self.setUp()
        self.host.revision["git_sha"] = "z" * 40
        with self.assertRaises(wp.Refused):
            self.drain()
        self.assertFalse([c for c in self.host.calls if c[0] in ("stop", "arm")])

    def test_check_reads_only(self):
        self.assertEqual(wp.check(self.host, self.installation), wp.EXIT_OK)
        self.sql("INSERT INTO provider_jobs VALUES('j','queued')")
        self.assertEqual(wp.check(self.host, self.installation), wp.EXIT_REFUSED)
        self.setUp()
        self.host.upgrade = True
        self.assertEqual(wp.check(self.host, self.installation), wp.EXIT_REFUSED)
        self.host.upgrade = False
        with wp.flock(self.dir / "ops" / "deploy.lock"):
            self.assertEqual(wp.check(self.host, self.installation), wp.EXIT_REFUSED)
        self.assertEqual(wp.check(self.host, self.installation), wp.EXIT_OK)
        self.assertEqual(self.host.calls, [])

    def test_cli_validates_budgets_and_reports_refusal(self):
        path = self.dir / "installation.json"
        path.write_text(json.dumps(self.installation))
        with self.assertRaises(SystemExit):
            wp.main(
                ["drain", "--installation", str(path), "--wait-seconds", "1800",
                 "--resume-after-seconds", "2000"],
                host_factory=lambda _: self.host,
            )  # fmt: skip
        self.host.gateway_busy = True
        code = wp.main(
            ["drain", "--installation", str(path), "--wait-seconds", "60"],
            host_factory=lambda _: self.host,
        )
        self.assertEqual(code, wp.EXIT_REFUSED)
        self.host.gateway_busy = False
        code = wp.main(
            ["drain", "--installation", str(path), "--wait-seconds", "120"],
            host_factory=lambda _: self.host,
        )
        self.assertEqual(code, wp.EXIT_OK)


if __name__ == "__main__":
    unittest.main()
