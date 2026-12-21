"""A supervised deployment survives loss of either participant, using isolated files."""

import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_hub_deploy_nightly as fixture

from scripts import hub_archive_gate as gate
from scripts import hub_deploy as deploy
from scripts import hub_deploy_nightly as nightly
from scripts import hub_supervised_nightly as supervised


class Managed(supervised.SupervisedMaintenance, fixture.SimulatedMaintenance):
    pass


class SupervisedTests(fixture.NightlyFixture):
    def setUp(self):
        super().setUp()
        self.consumer = dict(check=["/check"], adopt=["/adopt"], migration_support=["/support"])
        self.archive_calls = []
        self.notices = []
        self.owner = {"unit": "installer.service", "invocation": "a" * 32}
        self.request = self.publish()
        self.hold = self.db.with_name(self.db.name + ".hold-ingress")
        self.pinned = self.old_sha
        self.alive = False
        self.polling = True
        self.addCleanup(patch.stopall)
        patch.object(supervised, "executor_identity", return_value=self.owner).start()
        patch.object(supervised, "executor_settled", side_effect=lambda *_: not self.alive).start()
        patch.object(
            supervised, "holds_descriptor", side_effect=lambda *_: self.hold.exists()
        ).start()
        patch.object(supervised, "fresh_poll", side_effect=lambda *_: self.polling).start()
        patch.object(gate, "run_consumer", side_effect=self.consume).start()

    def consume(self, argv, timeout, **kwargs):
        with deploy._lock(self.install):
            self.archive_calls.append(argv[0])
        if argv[0] == "/adopt":
            self.assertTrue(self.hold.is_file())
            self.assertEqual(argv[1:3], ["--observed-release", self.new_sha])
            self.pinned = self.new_sha
            return gate.Result("exited", 0, b'{"format":1,"state":"adopted"}')
        if self.pinned != self.old_sha:
            manifest = self.window() / deploy.MANIFEST
        elif self.manager.calls.count(("reload",)) == 1:
            return gate.Result(
                "exited",
                1,
                json.dumps(
                    dict(
                        format=1,
                        state="adoptable",
                        inputs="refused",
                        nightly_pending=False,
                        adoptable={"to": {"release_sha": self.new_sha}},
                    )
                ).encode(),
            )
        else:
            manifest = self.release_manifest
        body = dict(
            format=1,
            state="ready",
            inputs="match",
            nightly_pending=False,
            verified_release=dict(git_sha=self.pinned, manifest=nightly.ticket.file_ref(manifest)),
        )
        return gate.Result("exited", 0, json.dumps(body).encode())

    def window(self):
        match = nightly._window_for(self.install, self.request)
        assert match is not None
        return match[0]

    def guarded(self, *, observer=True, readers=None):
        self.ops_adapter = Managed(self.combined_runner, self.manager)
        self.ops_adapter.supervise(
            "installer.service",
            self.consumer,
            readers=readers or (self.old_sha, self.new_sha),
            observer_ready=lambda *_: observer,
        )
        return self.execute(self.request)

    def finish(self, notify=None):
        fresh = Managed(self.combined_runner, self.manager)
        fresh.monitor_us = self.ops_adapter.monitor_us
        result = supervised.finalize(
            self.install,
            self.request,
            self.budget,
            fresh,
            self.consumer,
            notify=notify or (lambda outcome: self.notices.append(outcome) or "a" * 64),
        )
        self.ops_adapter = fresh
        return result["outcome"]

    def test_pending_is_not_success_and_an_old_reader_cannot_unlock_or_reverse_it(self):
        self.assertEqual(self.guarded()["outcome"], "INSPECTION_REQUIRED")
        self.assertTrue(self.hold.exists())
        self.assertEqual(
            deploy.last_window(self.install),
            {"id": self.window().name, "state": "AWAITING_ARCHIVE"},
        )
        self.assertEqual(self.observe(self.request)["outcome"], "INSPECTION_REQUIRED")
        with self.assertRaises(deploy.Refused):
            nightly.recover(self.install, self.request, self.budget, self.ops_adapter)
        with self.assertRaises(deploy.Refused):
            deploy._unfinished(self.install)
        calls = list(self.manager.calls)
        self.assertEqual(self.finish(), "ACCEPTED")
        self.assertFalse(self.hold.exists())
        self.assertEqual(self.finish(), "ACCEPTED")
        self.assertEqual(self.manager.calls, calls)
        self.assertEqual(self.archive_calls.count("/adopt"), 1)
        self.assertEqual(self.notices, ["ACCEPTED"])
        deploy._unfinished(self.install)

    def test_lost_executor_after_cutover_restores_old_files_but_keeps_database(self):
        original = self.manager.reload

        def lost():
            original()
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute("CREATE TABLE retained (message TEXT)")
                db.execute("INSERT INTO retained VALUES ('kept')")
            raise fixture.ProcessLost

        with (
            patch.object(self.manager, "reload", side_effect=lost),
            self.assertRaises(fixture.ProcessLost),
        ):
            self.guarded()
        before = list(self.manager.calls)
        self.alive = True
        self.assertEqual(self.finish(), "INSPECTION_REQUIRED")
        self.assertEqual(self.manager.calls, before)
        self.assertTrue(self.hold.exists())
        self.alive = False
        self.assertEqual(self.finish(), "ROLLED_BACK")
        self.assertFalse(self.hold.exists())
        self.assertNotIn("/adopt", self.archive_calls)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT * FROM retained").fetchall(), [("kept",)])

    def test_archive_reply_lost_reconciles_by_check_only(self):
        self.guarded()

        def lose_reply(argv, *args, **kwargs):
            result = self.consume(argv, *args, **kwargs)
            if argv[0] == "/adopt":
                raise fixture.ProcessLost
            return result

        with (
            patch.object(gate, "run_consumer", side_effect=lose_reply),
            self.assertRaises(fixture.ProcessLost),
        ):
            self.finish()
        self.assertTrue(self.hold.exists())
        self.assertEqual(self.finish(), "ACCEPTED")
        self.assertEqual(self.archive_calls.count("/adopt"), 1)

    def test_missing_poll_is_visible_without_another_install_or_unlink(self):
        self.guarded()
        self.polling = False
        self.assertEqual(self.finish(), "INSPECTION_REQUIRED")
        self.assertFalse(self.hold.exists())
        self.assertEqual(self.finish(), "INSPECTION_REQUIRED")
        self.assertEqual(self.notices, ["INSPECTION_REQUIRED"])
        self.polling = True
        self.assertEqual(self.finish(), "ACCEPTED")
        self.assertEqual(self.archive_calls.count("/adopt"), 1)

    def test_replaced_marker_prevents_any_archive_dispatch(self):
        self.guarded()
        other = self.hold.with_suffix(".replacement")
        other.write_bytes(self.hold.read_bytes())
        other.chmod(0o600)
        os.replace(other, self.hold)
        self.assertEqual(self.finish(), "INSPECTION_REQUIRED")
        self.assertTrue(self.hold.exists())
        self.assertEqual(self.archive_calls, [])

    def test_unqualified_readers_or_missing_observer_cannot_close_ingress(self):
        with self.assertRaisesRegex(deploy.Refused, "qualified"):
            self.guarded(readers=(self.new_sha, self.old_sha))
        with self.assertRaisesRegex(deploy.Refused, "observer"):
            self.guarded(observer=False)
        self.assertFalse(self.hold.exists())
        self.assertEqual(self.manager.calls, [])

    def test_watcher_survives_executor_loss_with_pending_systemd_job(self):
        fresh = Managed(self.combined_runner, self.manager)
        stop = self.manager.stop

        def crash(unit):
            stop(unit)
            if unit == self.install["controller_unit"]:
                raise fixture.ProcessLost

        waiting = []

        def sleep(_):
            if not waiting:
                with (
                    patch.object(self.manager, "stop", side_effect=crash),
                    self.assertRaises(fixture.ProcessLost),
                ):
                    self.guarded()
                self.alive = True
                waiting.append(list(self.manager.calls))
            else:
                self.assertEqual(waiting[0], self.manager.calls)
                self.alive = False
                waiting.append("settled")

        fresh.sleep = sleep
        result = supervised.watch(
            self.install,
            self.request,
            self.budget,
            fresh,
            self.consumer,
            notify=lambda _: "b" * 64,
            executor_finished=lambda: False,
        )
        self.assertEqual(result["outcome"], "ROLLED_BACK")
        self.assertEqual(result["notification"], "confirmed")
        self.assertEqual(waiting[-1], "settled")

    def test_deadline_never_unlocks_and_restarted_watcher_reports_once(self):
        self.guarded()
        self.alive = True
        self.clock = 301
        for _ in range(2):
            result = supervised.watch(
                self.install,
                self.request,
                self.budget,
                self.ops_adapter,
                self.consumer,
                notify=lambda outcome: self.notices.append(outcome),
                executor_finished=lambda: True,
            )
            self.assertEqual(result["outcome"], "INSPECTION_REQUIRED")
            self.assertEqual(result["notification"], "attempted")
        self.assertTrue(self.hold.exists())
        self.assertEqual(self.notices, ["INSPECTION_REQUIRED"])

    def test_no_window_is_inert(self):
        self.assertEqual(self.finish(), "REFUSED")
        self.assertEqual(self.manager.calls, [])
        self.assertEqual(self.archive_calls, [])

    def test_post_stop_loss_recovers_without_repeating_stop(self):
        stop = self.manager.stop

        def crash(unit):
            stop(unit)
            if unit == self.install["controller_unit"]:
                raise fixture.ProcessLost

        with (
            patch.object(self.manager, "stop", side_effect=crash),
            self.assertRaises(fixture.ProcessLost),
        ):
            self.guarded()
        self.assertEqual(self.finish(), "ROLLED_BACK")
        self.assertNotIn(("stop", "worker.service"), self.manager.calls)
        self.assertNotIn("/adopt", self.archive_calls)

    def test_blocked_adoption_cannot_repeat_or_trigger_rollback(self):
        self.guarded()

        def refuse(argv, *args, **kwargs):
            if argv[0] == "/adopt":
                self.archive_calls.append(argv[0])
                return gate.Result("timeout", None, b"")
            return self.consume(argv, *args, **kwargs)

        calls = list(self.manager.calls)
        with patch.object(gate, "run_consumer", side_effect=refuse):
            self.assertEqual(self.finish(), "INSPECTION_REQUIRED")
            self.assertEqual(self.finish(), "INSPECTION_REQUIRED")
        self.assertEqual(self.manager.calls, calls)
        self.assertEqual(self.archive_calls.count("/adopt"), 1)
        self.assertTrue(self.hold.exists())

    def test_drift_after_archive_check_keeps_ingress_closed(self):
        self.guarded()

        def changed(argv, *args, **kwargs):
            result = self.consume(argv, *args, **kwargs)
            if self.pinned == self.new_sha:
                self.hub.write_text("drift")
            return result

        with patch.object(gate, "run_consumer", side_effect=changed):
            self.assertEqual(self.finish(), "INSPECTION_REQUIRED")
        self.assertTrue(self.hold.exists())
        self.assertNotIn("ACCEPTED", self.notices)

    def test_after_unlink_only_readback_is_needed(self):
        self.guarded()
        with (
            patch.object(supervised, "fresh_poll", side_effect=fixture.ProcessLost),
            self.assertRaises(fixture.ProcessLost),
        ):
            self.finish()
        self.assertFalse(self.hold.exists())
        self.assertEqual(self.finish(), "ACCEPTED")
        self.assertEqual(self.archive_calls.count("/adopt"), 1)

    def test_ambiguous_notification_is_never_repeated(self):
        self.guarded()

        def lost(outcome):
            self.notices.append(outcome)
            raise fixture.ProcessLost

        with self.assertRaises(fixture.ProcessLost):
            self.finish(lost)
        self.assertEqual(self.finish(), "ACCEPTED")
        self.assertEqual(self.notices, ["ACCEPTED"])
        self.assertEqual(
            supervised._read(
                supervised._report_dir(self.install, self.request) / "notify-ACCEPTED.json"
            )["state"],
            "attempted",
        )

    def test_consumer_or_backup_drift_cannot_unlock(self):
        self.guarded()
        with patch.dict(self.consumer, {"check": ["/another"]}), self.assertRaises(deploy.Refused):
            self.finish()
        (self.archive / self.request.run_id / "SUCCESS.json").write_text("{}")
        self.assertEqual(self.finish(), "INSPECTION_REQUIRED")
        self.assertTrue(self.hold.exists())
        self.assertFalse(self.archive_calls)

    def test_crash_in_restoration_never_causes_a_second_start(self):
        with (
            patch.object(self.manager, "reload", side_effect=fixture.ProcessLost),
            self.assertRaises(fixture.ProcessLost),
        ):
            self.guarded()
        original = self.manager.start

        def interrupted(unit):
            original(unit)
            raise fixture.ProcessLost

        with (
            patch.object(self.manager, "start", side_effect=interrupted),
            self.assertRaises(fixture.ProcessLost),
        ):
            self.finish()
        calls = list(self.manager.calls)
        self.assertEqual(self.finish(), "INSPECTION_REQUIRED")
        self.assertEqual(calls, self.manager.calls)
        self.assertTrue(self.hold.exists())

    def test_concurrent_finalizer_cannot_act(self):
        self.guarded()
        with gate._gate_lock(self.install), self.assertRaises(gate.Refused):
            self.finish()
        self.assertEqual(self.archive_calls, [])
        self.assertTrue(self.hold.exists())

    def test_disappeared_hold_after_switch_prevents_starting_open_pollers(self):
        with (
            patch.object(self.manager, "reload", side_effect=fixture.ProcessLost),
            self.assertRaises(fixture.ProcessLost),
        ):
            self.guarded()
        self.hold.unlink()
        calls = list(self.manager.calls)
        self.assertEqual(self.finish(), "INSPECTION_REQUIRED")
        self.assertEqual(calls, self.manager.calls)


class SupervisionEvidenceTests(unittest.TestCase):
    def test_only_fresh_controller_poll_for_the_current_process_and_build_counts(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.db"
            with closing(sqlite3.connect(path)) as db:
                db.execute("""CREATE TABLE runtime_health(component,instance_id,pid,
                           release_git_sha,release_clean,transport_consecutive_failures,
                           transport_success_at,heartbeat_at)""")
                started = time.time() - 1
                now = datetime.now(UTC)
                for success, failures, expected in [
                    (None, 0, False),
                    (now - timedelta(seconds=3), 0, False),
                    (now, 1, False),
                    (now, 0, True),
                ]:
                    with db:
                        db.execute("DELETE FROM runtime_health")
                        db.execute(
                            "INSERT INTO runtime_health VALUES ('controller',?,42,'new',1,?,?,?)",
                            (
                                supervised.CONTROLLER_INSTANCE_ID,
                                failures,
                                success.isoformat() if success else None,
                                now.isoformat(),
                            ),
                        )
                    self.assertEqual(supervised.fresh_poll(path, 42, "new", started), expected)
                    self.assertFalse(supervised.fresh_poll(path, 43, "new", started))
                    self.assertFalse(supervised.fresh_poll(path, 42, "old", started))

    def test_real_descriptor_and_unlink_are_distinct(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "hold"
            path.touch(mode=0o600)
            pin = supervised._identity(path)
            with path.open("rb"):
                path.unlink()
                self.assertTrue(supervised.holds_descriptor(os.getpid(), pin))
            self.assertFalse(supervised.holds_descriptor(os.getpid(), pin))

    def test_no_job_missing_pid_and_empty_group_are_independent_conditions(self):
        manager = Mock(
            services=["worker.service"], timer="monitor.timer", monitor="monitor.service"
        )
        owner = dict(
            boot="boot", group="/fixture.service", unit="fixture.service", invocation="a" * 32
        )
        ended = dict(
            Id=owner["unit"],
            Restart="no",
            Job="",
            MainPID="0",
            ControlPID="0",
            InvocationID=owner["invocation"],
            ActiveState="failed",
            SubState="failed",
            ControlGroup="",
        )
        with (
            patch.object(
                supervised, "process_identity", return_value=SimpleNamespace(boot_id="boot")
            ),
            patch.object(Path, "read_text", return_value="populated 0\n") as events,
        ):
            manager._observe.return_value = "inactive"
            for field, value in (
                ("Job", "13"),
                ("MainPID", "44"),
                ("ControlPID", "5"),
                ("Restart", "always"),
                ("InvocationID", "b" * 32),
            ):
                manager._properties.return_value = {**ended, field: value}
                self.assertFalse(supervised.executor_settled(manager, owner))
            manager._properties.return_value = ended
            events.return_value = "populated 1\n"
            self.assertFalse(supervised.executor_settled(manager, owner))
            events.return_value = "populated 0\n"
            manager._observe.side_effect = lambda name: (
                "unknown" if name == "worker.service" else "inactive"
            )
            self.assertFalse(supervised.executor_settled(manager, owner))
            manager._observe.side_effect = None
            self.assertTrue(supervised.executor_settled(manager, owner))
            self.assertFalse(supervised.executor_settled(manager, {**owner, "boot": "other"}))


if __name__ == "__main__":
    unittest.main()
