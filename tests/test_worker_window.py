"""An accepted release stays pinned while its worker inventory changes."""

import json
from pathlib import Path
from unittest.mock import patch

from scripts import hub_archive_gate as gate
from scripts import hub_attended_prepare as attended
from scripts import hub_deploy as d
from scripts import hub_worker_window as workers
from tests.test_hub_deploy import WindowFixture


class Host:
    def __init__(self, case):
        self.case = case
        self.manager = case.manager
        self.events = []
        self.held = False
        self.fail: str | None = None

    def check(self, stage, plan):
        self.events.append(stage)
        if stage == self.fail:
            raise ValueError(stage)
        return True

    def stop(self, plan):
        self.events.append("stop")
        self.held = True
        return True

    def configure(self, plan):
        self.events.append("configure")
        for unit in plan["restart_order"]:
            self.manager.states[unit] = "active"
        return True

    def start(self, plan):
        self.events.append("start")
        return self.held


def check_result(identity):
    receipt = dict(
        format=1,
        state="ready",
        inputs="match",
        nightly_pending=False,
        verified_release=dict(
            git_sha=identity["git_sha"],
            manifest=dict(path=identity["manifest_path"], sha256=identity["manifest_sha256"]),
        ),
    )
    return gate.Result("exited", 0, json.dumps(receipt).encode())


class WorkerWindows(WindowFixture):
    def write_layout(self, pinned=False):
        super().write_layout(pinned)
        # Snapshot the same private inputs regardless of the test runner's umask.
        self.hub.chmod(0o600)
        (self.configs / f"claude-{self.old_sha[:7]}.json").chmod(0o600)

    def setUp(self):
        super().setUp()
        self.small = 2
        self.large = 3
        self.host = Host(self)
        self.consumer = {
            name: ["/example", name] for name in ("adopt", "check", "migration_support")
        }
        self.plan_data = d.verify_saved_plan(self.plan)
        for agent in ("codex", "claude"):
            unit = workers.instance(agent, self.small)
            self.install["restart_order"].insert(0, unit)
            self.manager.states[unit] = "active"
            self.plan_data["unit_runtime_modes"][unit] = "process"
        self.write_input()
        self.plan_data["installation"] = self.install
        self.plan_data["restart_order"] = self.install["restart_order"]
        for entry in self.plan_data["files"]:
            if entry["kind"] not in ("hub_config", "claude_config"):
                continue
            file = self.plan / entry["after"]["copy"]
            data = json.loads(file.read_bytes()) | dict.fromkeys(workers.COUNTS, self.small)
            file.write_text(json.dumps(data))
            entry["after"]["sha256"] = workers.digest(file.read_bytes())
            entry["changed"] = True
        (self.plan / "plan.json").write_bytes(d.canonical_document(d.bind_plan(self.plan_data)))
        check_patch = patch.object(
            gate,
            "run_consumer",
            side_effect=lambda *args: check_result(
                gate.window_identity(d.load_installation(self.input))
            ),
        )
        self.consumer_check = check_patch.start()
        self.addCleanup(check_patch.stop)
        self.assertEqual(self.execute()["outcome"], "ACCEPTED")
        self.pair = workers.prepare(
            self.input,
            self.large,
            qualified_releases=(self.new_sha, self.old_sha),
            project="example",
        )
        self.ids = [self.require_window()["id"]]

    def change(self, size, fault=None, *, archive="a" * 64):
        return workers.change(
            self.input,
            self.pair,
            size,
            self.ids[-1],
            self.host,
            self.consumer,
            self.window_runner,
            self.sleeps.append,
            archive_sha256=archive,
            receipts_sha256="b" * 64,
            load=lambda: 0,
            fault=fault,
        )

    def reservation(self):
        return self.ops / "worker-handoffs" / (self.ids[-1] + ".start")

    def test_busy_before_or_during_admission_does_not_reserve(self):
        for stage in ("initial", "final"):
            self.host.events.clear()
            busy = [("example", "executing", 1)]
            with (
                patch.object(d, "_busy", side_effect=[busy] if stage == "initial" else [[], busy]),
                self.assertRaisesRegex(d.Refused, "provider jobs busy|activity during preflight"),
            ):
                self.change(self.large)
            self.assertEqual(self.host.events, [] if stage == "initial" else ["admission"])
            self.assertFalse(self.reservation().exists())
            self.assertEqual(self.require_window()["id"], self.ids[-1])
        self.change(self.large)
        self.assertTrue(self.reservation().is_file())

    def test_refused_admission_and_invalid_evidence_leave_source_unspent(self):
        self.host.fail = "admission"
        with self.assertRaisesRegex(ValueError, "admission"):
            self.change(self.large)
        self.assertFalse(self.reservation().exists())
        self.host.fail = None
        with self.assertRaisesRegex(d.Refused, "invalid worker archive evidence"):
            self.change(self.large, archive="bad")
        self.assertFalse(self.reservation().exists())
        self.assertNotIn("stop", self.host.events)

    def test_previous_reservation_even_if_unreadable_is_never_reused(self):
        marker = self.reservation()
        marker.parent.mkdir(mode=0o700)
        marker.write_bytes(b"incomplete")
        with self.assertRaisesRegex(d.Refused, "already reserved"):
            self.change(self.large)
        self.assertEqual(marker.read_bytes(), b"incomplete")
        self.assertNotIn("stop", self.host.events)

    def test_interruption_after_reservation_is_fenced_before_window(self):
        original = gate.window_identity(self.install)
        with (
            patch.object(d, "_open_window", side_effect=OSError("interrupted")),
            self.assertRaises(OSError),
        ):
            self.change(self.large)
        marker = self.reservation()
        data = json.loads(marker.read_bytes())
        self.assertEqual(data["source"], original)
        self.assertEqual(data["from_plan"], self.pair[0].sha256)
        self.assertEqual(data["to_plan"], self.pair[1].sha256)
        self.assertEqual(data["archive"], "a" * 64)
        self.assertEqual(data["receipts"], "b" * 64)
        with self.assertRaisesRegex(d.Refused, "already reserved"):
            self.change(self.large)
        self.assertEqual(gate.window_identity(self.install), original)
        self.assertNotIn("stop", self.host.events)

    def test_busy_after_reservation_keeps_fence_without_stopping(self):
        with (
            patch.object(d, "_busy", side_effect=[[], [], [("example", "queued", 1)]]),
            self.assertRaisesRegex(d.Refused, "activity after worker reservation"),
        ):
            self.change(self.large)
        self.assertTrue(self.reservation().is_file())
        self.assertEqual(self.require_window()["id"], self.ids[-1])
        self.assertNotIn("stop", self.host.events)

    def test_redirected_reservation_directory_refuses_before_effects(self):
        marker = self.reservation()
        marker.parent.symlink_to(self.ops, target_is_directory=True)
        with self.assertRaises(d.Refused):
            self.change(self.large)
        self.assertFalse(marker.exists())
        self.assertNotIn("stop", self.host.events)

    def test_two_distinct_accepted_windows_with_real_deployer_status_and_holds(self):
        original = self.input.read_bytes(), self.hub.read_bytes()
        for size in (self.large, self.small):
            observation = self.change(size)
            current = d.load_installation(self.input)
            identity = gate.window_identity(current)
            self.assertEqual(identity, observation["identity"])
            self.assertNotIn(identity["window"], self.ids)
            self.ids.append(identity["window"])
            status = d.window_status(current)
            assert status is not None
            self.assertEqual(status["state"], "ACCEPTED")
            self.assertEqual(status["rollback_git_sha"], self.old_sha)
            self.assertEqual(status["amendments"], [])
            journal = d._journal_rows(self.ops / identity["window"] / "journal.jsonl")
            self.assertEqual(
                [r.get("sha256") for r in journal if r["phase"] == "manifest_bound"],
                [identity["manifest_sha256"]],
            )
            self.assertEqual(
                json.loads(Path(status["manifest"]).read_bytes())["configuration"]["sha256"],
                workers.digest(self.hub.read_bytes()),
            )
            self.assertEqual(json.loads(self.hub.read_bytes())["max_parallel_roots"], size)
            with self.assertRaisesRegex(d.Refused, "hold"):
                d._unfinished(current)
            with self.assertRaisesRegex(d.Refused, "worker"):
                d.rollback_window(
                    current,
                    identity["window"],
                    self.manager,
                    self.window_runner,
                    self.sleeps.append,
                )
            with d._lock(current):
                self.assertTrue(self.host.held)
            self.assertTrue(workers.confirm(self.input, self.consumer, observation, self.host))
            d._unfinished(current)
        self.assertEqual((self.input.read_bytes(), self.hub.read_bytes()), original)

    def test_failure_after_config_reverts_all_files_before_acceptance(self):
        original = self.input.read_bytes(), self.hub.read_bytes()
        self.host.fail = "candidate"
        with self.assertRaisesRegex(ValueError, "candidate"):
            self.change(self.large)
        self.assertEqual(self.require_window()["state"], "ROLLED_BACK")
        self.assertEqual((self.input.read_bytes(), self.hub.read_bytes()), original)
        self.assertIsNone(gate._read_hold(self.install))
        self.assertEqual(self.require_status()["state"], "ROLLED_BACK")
        self.assertIn("restored", self.host.events)

    def returned(self):
        self.host.fail = "candidate"
        with self.assertRaisesRegex(ValueError, "candidate"):
            self.change(self.large)
        return self.ops / self.require_window()["id"]

    def test_forward_install_reads_verified_return_without_unspending_source(self):
        source = gate.window_identity(self.install)
        window = self.returned()
        before = self.reservation().read_bytes()
        journal = (window / "journal.jsonl").read_bytes()
        prior, directory, plan, manifest, latest = attended.install_source(self.install, self.input)
        self.assertEqual((prior.name, directory, plan), (self.ids[0], self.plan, self.plan_data))
        self.assertEqual((str(manifest), latest), (source["manifest_path"], window.name))
        self.assertEqual(attended.install_identity(self.install, self.input), source)
        for check in (d._accepted_window, gate.window_identity):
            with self.assertRaises(d.Refused):
                check(self.install)
        with self.assertRaises(d.Refused):
            self.change(self.large)
        self.assertEqual(before, self.reservation().read_bytes())
        self.assertEqual(journal, (window / "journal.jsonl").read_bytes())

    def test_failed_contraction_allows_forward_install_from_verified_expansion(self):
        observation = self.change(self.large)
        self.ids.append(observation["identity"]["window"])
        self.assertTrue(workers.confirm(self.input, self.consumer, observation, self.host))
        expanded = d.load_installation(self.input)
        source = gate.window_identity(expanded)
        self.host.fail = "candidate"
        with self.assertRaisesRegex(ValueError, "candidate"):
            self.change(self.small)
        marker = self.reservation().read_bytes()
        self.assertEqual(attended.install_identity(expanded, self.input), source)
        self.assertEqual(self.reservation().read_bytes(), marker)
        status = d.window_status(expanded)
        assert status is not None
        self.assertEqual(status["state"], "ROLLED_BACK")
        with self.assertRaises(d.Refused):
            self.change(self.small)

    def test_return_reader_refuses_changed_evidence_and_possible_dispatch(self):
        window = self.returned()
        for file in (
            self.reservation(),
            window / "metadata.json",
            self.input,
            self.hub,
            Path(self.plan_data["candidate_config"]),
            self.ops / self.ids[0] / d.MANIFEST,
            self.plan / "plan.json",
            self.pair[1].directory / "plan.json",
        ):
            with self.subTest(file=file):
                original = file.read_bytes()
                file.write_bytes(original + b" " if file in (self.input, self.hub) else b"{}")
                with self.assertRaises((d.Refused, KeyError, ValueError)):
                    attended.install_source(self.install, self.input)
                file.write_bytes(original)
        hold = self.ops / d.ARCHIVE_GATE_DIR
        hold.mkdir(exist_ok=True)
        for path in (
            hold / "hold.json",
            self.reservation().with_name(window.name + ".intent"),
            hold / "dispatch-example.json",
        ):
            path.write_bytes(
                d.canonical_document({"observation": {"manifest_path": str(window / d.MANIFEST)}})
            )
            path.chmod(0o600)
            with self.assertRaises(d.Refused):
                attended.install_source(self.install, self.input)
            path.unlink()
        d._journal(window, "ACCEPTED")
        d._journal(window, "ROLLED_BACK")
        with self.assertRaises(d.Refused):
            attended.install_source(self.install, self.input)

    def test_failed_compensation_preserves_both_failure_phases(self):
        self.host.fail = "candidate"
        stop = self.host.stop

        def stop_once(plan):
            if self.host.held:
                raise TimeoutError("sensitive")
            return stop(plan)

        with patch.object(self.host, "stop", side_effect=stop_once):
            with self.assertRaises(TimeoutError):
                self.change(self.large)
        window = self.ops / self.require_window()["id"]
        rows = d._journal_rows(window / "journal.jsonl")
        self.assertEqual(rows[-1]["phase"], "RECOVERY_REQUIRED")
        self.assertEqual(rows[-1]["candidate_stage"], "verify-candidate")
        self.assertEqual(rows[-1]["return_stage"], "drain-return")
        self.assertEqual(rows[-1]["candidate_error"], "ValueError")
        self.assertEqual(rows[-1]["return_error"], "TimeoutError")
        self.assertNotIn("sensitive", str(rows[-1]))
        with self.assertRaises(d.Refused):
            attended.install_source(self.install, self.input)

    def test_unknown_archive_and_stale_observation_stay_fenced(self):
        observation = self.change(self.large)
        self.host.fail = "archive"
        with self.assertRaisesRegex(ValueError, "archive"):
            workers.confirm(self.input, self.consumer, observation, self.host)
        self.assertIsNotNone(gate._read_hold(self.install))
        self.host.fail = None
        with self.assertRaises(d.Refused):
            workers.confirm(
                self.input, self.consumer, observation | {"size": self.small}, self.host
            )
        self.assertIsNotNone(gate._read_hold(self.install))

    def test_refuse_unexpected_window_and_mutated_templates_before_stopping(self):
        self.ids.append("stale")
        with self.assertRaises(d.Refused):
            self.change(self.large)
        self.ids.pop()
        self.hub.write_bytes(self.hub.read_bytes() + b" ")
        with self.assertRaises(d.Refused):
            self.change(self.large)
        self.assertNotIn("stop", self.host.events)

    def test_failed_archive_readback_and_ordinary_verify_cannot_open_worker_gate(self):
        observation = self.change(self.large)
        self.consumer_check.side_effect = None
        self.consumer_check.return_value = gate.Result("timeout", None, b"")
        with self.assertRaisesRegex(d.Refused, "check failed"):
            workers.confirm(self.input, self.consumer, observation, self.host)
        with self.assertRaises(d.Refused):
            gate.verify(d.load_installation(self.input), self.consumer, observation["identity"])
        self.assertTrue(gate._read_hold(self.install))

    def test_abort_after_first_replacement_restores_before_any_manifest(self):
        before = self.input.read_bytes()

        def fault(phase):
            if phase == "effect:worker-file:" + str(self.input):
                raise RuntimeError("interrupted")

        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            self.change(self.large, fault)
        self.assertEqual(before, self.input.read_bytes())
        self.assertEqual(self.require_status()["state"], "ROLLED_BACK")
        self.assertNotIn("candidate", self.host.events)

    def test_unknown_terminal_write_never_reopens_or_attempts_return(self):
        journal = d._journal

        def lost_reply(window, phase, **kw):
            journal(window, phase, **kw)
            if phase == "ACCEPTED":
                raise OSError("lost")

        with patch.object(d, "_journal", lost_reply), self.assertRaisesRegex(OSError, "lost"):
            self.change(self.large)
        self.assertEqual(self.require_window()["state"], "ACCEPTED")
        self.assertIsNotNone(gate._read_hold(self.install))
        self.assertNotIn("restored", self.host.events)
        self.assertTrue(self.host.held)

    def test_pre_accept_crash_after_first_replacement_has_a_bound_recovery(self):
        original = self.input.read_bytes()

        def fault(phase):
            if phase == "effect:worker-file:" + str(self.input):
                raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.change(self.large, fault)
        window = self.require_window()["id"]
        self.assertNotEqual(original, self.input.read_bytes())
        with self.assertRaisesRegex(d.Refused, "not current"):
            workers.recover(
                self.input,
                self.pair,
                self.ids[0],
                self.host,
                self.window_runner,
                self.sleeps.append,
            )
        workers.recover(
            self.input, self.pair, window, self.host, self.window_runner, self.sleeps.append
        )
        self.assertEqual(original, self.input.read_bytes())
        self.assertEqual(self.require_status()["state"], "ROLLED_BACK")
        with self.assertRaises(d.Refused):
            workers.recover(
                self.input, self.pair, window, self.host, self.window_runner, self.sleeps.append
            )

    def test_no_return_after_any_possible_handoff(self):
        observed = self.change(self.large)
        with self.assertRaises(d.Refused):
            workers.recover(
                self.input,
                self.pair,
                observed["identity"]["window"],
                self.host,
                self.window_runner,
                self.sleeps.append,
            )
        self.assertTrue(gate._read_hold(self.install))
        self.assertNotIn("restored", self.host.events)

    def test_old_incompatible_rescue_is_refused_before_changes(self):
        with self.assertRaisesRegex(d.Refused, "qualified readers"):
            workers.prepare(self.input, self.large, qualified_releases=(self.new_sha, "e" * 40))
        self.assertFalse(self.host.events)

    def test_public_config_never_reaches_a_worker_stop(self):
        self.hub.chmod(0o644)
        with self.assertRaisesRegex(d.Refused, "unsafe private"):
            self.change(self.large)
        self.assertNotIn("stop", self.host.events)
