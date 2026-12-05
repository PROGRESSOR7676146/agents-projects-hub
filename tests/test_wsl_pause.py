from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from hermes_codex_router import wsl_pause as wp

ORDER = [
    "worker@a.service",
    "agents-projects-hub-sender.service",
    "hermes-gateway.service",
    "controller.service",
]


class FakeHost:
    """In-memory service manager and clock; work is driven by a callback."""

    def __init__(self, installation, db_path):
        self.installation = installation
        self.db_path = db_path
        self.t = 0.0
        self.units = {u: "active" for u in [*ORDER, "monitor.timer"]}
        self.units["monitor.service"] = "inactive"
        self.calls = []
        self.armed = False
        self.gateway_busy = False
        self.approval = False
        self.on_stop = lambda unit: None
        self.on_tick = lambda: None
        self.stuck = set()
        self.counters = {
            "queued_work": 0,
            "pending_delivery": 0,
            "unknown_delivery": 3,
            "unknown_progress_delivery": 1,
            "unresolved_uncertain_execution": 0,
            "stalled_provider_work": 0,
        }
        self.revision = {"status": "converged", "git_sha": "a" * 40}
        self.boot = "boot-1"

    def state(self, unit):
        return self.units.get(unit, "inactive")

    def stop(self, unit):
        self.calls.append(("stop", unit))
        if unit not in self.stuck:
            self.units[unit] = "inactive"
        self.on_stop(unit)

    def start(self, unit):
        self.calls.append(("start", unit))
        self.units[unit] = "active"

    def arm_resume(self, seconds, argv):
        self.calls.append(("arm", seconds))
        self.armed = True

    def disarm_resume(self):
        self.calls.append(("disarm",))
        self.armed = False

    def resume_armed(self):
        return self.armed

    def upgrade_running(self):
        return False

    def status(self):
        return {
            "reliability": dict(self.counters),
            "runtime_health": {"deployment_revision": dict(self.revision)},
        }

    def boot_id(self):
        return self.boot

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds
        self.on_tick()

    def approvals(self, db):
        return self.approval

    def gateway_idle(self):
        wp.need(not self.gateway_busy, "Gateway work is active or unknown")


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
        self.installation = {
            "restart_order": ORDER,
            "monitor_timer": "monitor.timer",
            "monitor_service": "monitor.service",
            "state_db": str(self.db_path),
            "ops_dir": str(self.dir / "ops"),
            "hub_config": "unused",
        }
        self.receipt = self.dir / "ops" / "wsl-pause" / "receipt.json"
        self.host = FakeHost(self.installation, self.db_path)

    def sql(self, statement):
        with sqlite3.connect(self.db_path) as db:
            db.execute(statement)

    def drain(self, wait=600):
        return wp.drain(
            self.host,
            self.installation,
            self.receipt,
            wait_seconds=wait,
            resume_after=5400,
            resume_argv=["resume"],
        )

    def test_quiet_hub_stops_timer_then_controller_first_and_records_receipt(self):
        self.assertEqual(self.drain(), wp.EXIT_OK)
        stops = [c[1] for c in self.host.calls if c[0] == "stop"]
        self.assertEqual(stops, ["monitor.timer", *reversed(ORDER)])
        self.assertLess(
            self.host.calls.index(("arm", 5400)), self.host.calls.index(("stop", "monitor.timer"))
        )
        receipt = json.loads(self.receipt.read_text())
        self.assertEqual(receipt["outcome"], "STOPPED")
        self.assertEqual(receipt["before"]["unknown_delivery"], 3)
        self.assertTrue(all(self.host.state(u) == "inactive" for u in ORDER))

    def test_waits_for_running_turn_then_settles(self):
        self.sql("INSERT INTO provider_jobs VALUES('j','executing')")
        self.host.on_tick = lambda: (
            self.host.t >= 30
            and self.sql("UPDATE provider_jobs SET status='completed' WHERE job_id='j'")
        )
        self.assertEqual(self.drain(), wp.EXIT_OK)
        first_stop = [c for c in self.host.calls if c[0] == "stop"]
        self.assertTrue(first_stop)
        self.assertGreaterEqual(self.host.t, 30 + wp.SETTLE)

    def test_sending_answer_and_approval_and_writer_keep_hub_busy(self):
        for setup in (
            "INSERT INTO telegram_outbox VALUES('sending',1,'2000-01-01')",
            "INSERT INTO agent_sessions VALUES('active','local')",
        ):
            with self.subTest(setup=setup):
                self.setUp()
                self.sql(setup)
                with self.assertRaises(wp.Refused):
                    self.drain(wait=60)
                self.assertFalse([c for c in self.host.calls if c[0] in ("stop", "arm")])
        self.setUp()
        self.host.approval = True
        with self.assertRaises(wp.Refused):
            self.drain(wait=60)

    def test_busy_gateway_refuses_without_effects(self):
        self.host.gateway_busy = True
        with self.assertRaises(wp.Refused):
            self.drain(wait=60)
        self.assertFalse([c for c in self.host.calls if c[0] in ("stop", "arm")])

    def test_due_answer_defers_only_for_grace(self):
        self.sql("INSERT INTO telegram_outbox VALUES('pending',0,'2000-01-01T00:00:00+00:00')")
        self.assertEqual(self.drain(wait=600), wp.EXIT_OK)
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

    def test_work_that_never_finishes_restores_every_stopped_unit(self):
        def on_stop(unit):
            if unit == "controller.service":
                self.sql("INSERT INTO provider_jobs VALUES('late','executing')")

        self.host.on_stop = on_stop
        self.assertEqual(self.drain(wait=120), wp.EXIT_REFUSED)
        self.assertTrue(all(self.host.state(u) == "active" for u in [*ORDER, "monitor.timer"]))
        self.assertFalse(self.host.armed)
        receipt = json.loads(self.receipt.read_text())
        self.assertEqual(receipt["outcome"], "REFUSED")
        self.assertEqual(receipt["stopped_then_restarted"], ["monitor.timer", "controller.service"])

    def test_unit_that_does_not_stop_is_restored(self):
        self.host.stuck.add("hermes-gateway.service")
        self.assertEqual(self.drain(), wp.EXIT_REFUSED)
        self.assertTrue(all(self.host.state(u) == "active" for u in ORDER))

    def test_preflight_refuses_inactive_unit_or_pause_in_progress(self):
        self.host.units["worker@a.service"] = "failed"
        with self.assertRaises(wp.Refused):
            self.drain()
        self.setUp()
        self.host.armed = True
        with self.assertRaises(wp.Refused):
            self.drain()

    def test_resume_is_idempotent_and_timer_run_does_not_stop_itself(self):
        self.assertEqual(self.drain(), wp.EXIT_OK)
        self.assertEqual(wp.resume(self.host, self.installation, from_timer=True), wp.EXIT_OK)
        self.assertTrue(self.host.armed)  # left for --collect, not stopped from inside
        self.assertEqual(wp.resume(self.host, self.installation), wp.EXIT_OK)
        self.assertFalse(self.host.armed)
        starts = [c[1] for c in self.host.calls if c[0] == "start"]
        self.assertEqual(starts, [*ORDER, "monitor.timer"])

    def test_verify_after_restart(self):
        self.assertEqual(self.drain(), wp.EXIT_OK)
        wp.resume(self.host, self.installation)
        self.host.boot = "boot-2"
        self.assertEqual(wp.verify(self.host, self.installation, self.receipt, 60), wp.EXIT_OK)
        result = json.loads(self.receipt.with_name("verify.json").read_text())
        self.assertEqual(result, {"outcome": "VERIFIED", "problems": [], "host_restarted": True})

    def test_verify_reports_growth_revision_and_inactive_units(self):
        self.assertEqual(self.drain(), wp.EXIT_OK)
        self.assertEqual(wp.verify(self.host, self.installation, self.receipt, 20), wp.EXIT_FAILED)
        wp.resume(self.host, self.installation)
        self.host.counters["unknown_delivery"] = 4
        self.host.revision["git_sha"] = "b" * 40
        self.assertEqual(wp.verify(self.host, self.installation, self.receipt, 20), wp.EXIT_FAILED)
        problems = json.loads(self.receipt.with_name("verify.json").read_text())["problems"]
        self.assertIn("unknown_delivery grew 3->4", problems)
        self.assertIn("revision not converged on the paused revision", problems)

    def test_check_reads_only(self):
        self.assertEqual(wp.check(self.host, self.installation), wp.EXIT_OK)
        self.sql("INSERT INTO provider_jobs VALUES('j','queued')")
        self.assertEqual(wp.check(self.host, self.installation), wp.EXIT_REFUSED)
        self.assertEqual(self.host.calls, [])

    def test_cli_validates_budgets(self):
        path = self.dir / "installation.json"
        path.write_text(json.dumps(self.installation))
        with self.assertRaises(SystemExit):
            wp.main(
                ["drain", "--installation", str(path), "--wait-seconds", "9000"],
                host_factory=lambda _: self.host,
            )
        code = wp.main(
            ["drain", "--installation", str(path), "--wait-seconds", "120"],
            host_factory=lambda _: self.host,
        )
        self.assertEqual(code, wp.EXIT_OK)


if __name__ == "__main__":
    unittest.main()
