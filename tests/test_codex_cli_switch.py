"""Interruption points in the Codex manifest transaction, no installed services."""

import sqlite3
from contextlib import closing, nullcontext
from pathlib import Path
from unittest.mock import ANY, Mock

from hermes_codex_router import cli_store as core
from hermes_codex_router import codex_gate as gate
from hermes_codex_router import codex_package as npm
from hermes_codex_router import codex_snapshot as snapshot
from hermes_codex_router import codex_switch as switch
from tests import test_codex_cli_store as fixtures

SHA = "a" * 40


class Crash(BaseException):
    pass


class Services:
    def __init__(self):
        self.calls = []
        self.running = {"a", "b"}
        self.stopped = False
        self.crash_at = ""
        self.failure = ""
        self.healthy = True

    def event(self, name):
        self.calls.append(name)
        if name == self.crash_at:
            self.crash_at = ""
            raise Crash()
        if name == self.failure:
            self.failure = ""
            raise ValueError(name)

    def preflight(self, old):
        self.event("preflight")
        return ["a", "b"] if self.healthy else []

    def stop_workers(self, workers):
        self.running.clear()
        self.event("stop_workers")

    def retained_server(self):
        return not self.stopped

    def stop_server(self):
        self.stopped = True
        self.event("stop_server")

    def check_state(self, old, new):
        self.event("snapshot")
        return True

    def ensure_server(self, manifest, *, lock_fd):
        self.stopped = False
        self.event("server")

    def verify_server(self, manifest):
        self.event("verify")

    def ensure_worker(self, unit, revision):
        if unit not in self.running:
            self.running.add(unit)
            self.event(unit)


class SwitchTests(fixtures.StoreFixture):
    def setUp(self):
        super().setUp()
        self.old = npm.publish(self.store, "1.2.3", fixtures.package(), now=10)
        self.new = npm.publish(self.store, "1.3.0", fixtures.package("1.3.0"), now=10)
        self.window = self.root / "window"
        self.window.mkdir(mode=0o700)
        self.manifest = self.root / "manifest.json"
        self.original = dict(
            hub_git_sha=SHA, codex_binary=switch.pin(self.store, self.old), other=True
        )
        core.write(self.manifest, self.original)
        self.services = Services()
        self.tx = switch.Transaction(self.store, self.manifest, self.window, SHA, self.services)
        self.gate = Mock(return_value="passed")
        gate.evidence(self.store, SHA, self.new, self.old, gate=self.gate)

    def run_switch(self, run="run1"):
        return self.tx.change(run, self.old, self.new, allowed=lambda: True)

    def test_preflight_and_lock_contention_do_not_stop(self):
        self.services.healthy = False
        self.assertEqual(self.run_switch()["outcome"], "skipped")
        with core.lock(self.store):
            self.assertEqual(self.run_switch("run2")["outcome"], "skipped")
        self.assertNotIn("stop_workers", self.services.calls)

    def test_normal_and_idempotent(self):
        result = self.run_switch()
        self.assertEqual(result["outcome"], "promoted")
        self.assertEqual(
            self.services.calls,
            [
                "preflight",
                "stop_workers",
                "stop_server",
                "snapshot",
                "server",
                "verify",
                "verify",
                "a",
                "b",
            ],
        )
        self.assertEqual(core.read(self.manifest)["codex_binary"], switch.pin(self.store, self.new))
        before = self.services.calls.copy()
        self.assertEqual(self.run_switch(), result)
        self.assertEqual(self.services.calls, before)
        gate.evidence(self.store, SHA, self.old, self.new, gate=self.gate)
        back = self.tx.change("back", self.new, self.old, allowed=lambda: True, rollback=True)
        self.assertEqual(back["outcome"], "rolled_back")
        self.assertEqual(core.read(self.manifest), self.original)

    def test_interruption_before_server_stop_keeps_verified_old_server(self):
        self.services.crash_at = "stop_workers"
        with self.assertRaises(Crash):
            self.run_switch()
        self.assertEqual(self.run_switch()["outcome"], "restored")
        self.assertEqual(self.services.running, {"a", "b"})
        self.assertNotIn("stop_server", self.services.calls)
        self.assertNotIn("server", self.services.calls)
        self.assertIn("verify", self.services.calls)

    def test_precommit_loss_restores_exact_old_manifest(self):
        self.services.crash_at = "verify"
        with self.assertRaises(Crash):
            self.run_switch()
        self.assertTrue((self.store / "pending.json").exists())
        self.assertNotEqual(core.read(self.manifest), self.original)
        self.assertEqual(self.run_switch()["outcome"], "restored")
        self.assertEqual(core.read(self.manifest), self.original)
        self.assertEqual(self.services.running, {"a", "b"})

    def test_foreign_edit_survives_interruption(self):
        self.services.crash_at = "server"
        with self.assertRaises(Crash):
            self.run_switch()
        core.write(self.manifest, {"foreign": True})
        self.assertEqual(self.run_switch()["outcome"], "inspection_required")
        self.assertEqual(core.read(self.manifest), {"foreign": True})
        self.assertFalse(self.services.running)
        self.assertTrue((self.store / "pending.json").exists())

    def test_postcommit_loss_starts_only_missing_workers(self):
        self.services.crash_at = "a"
        with self.assertRaises(Crash):
            self.run_switch()
        self.assertEqual(self.tx.status("run1")["outcome"], "service_pending")
        self.assertEqual(self.run_switch()["outcome"], "promoted")
        self.assertEqual(self.services.calls.count("a"), 1)
        self.assertEqual(self.services.calls.count("stop_server"), 1)

    def test_snapshot_and_postcheck_failure(self):
        self.services.failure = "snapshot"
        self.assertEqual(self.run_switch()["outcome"], "restored")
        self.assertEqual(core.read(self.manifest), self.original)
        self.services.failure = "verify"
        self.assertEqual(self.run_switch("retry")["outcome"], "restored")
        self.assertEqual(core.read(self.manifest), self.original)
        self.assertTrue(list((self.store / "quarantine").iterdir()))

    def test_gate_refuses_only_after_repeat_and_baseline(self):
        attempt = Mock(side_effect=["overload", "passed", "self_resume"])
        result = gate.evidence(self.store, "b" * 40, self.new, self.old, gate=attempt)
        self.assertEqual(result["outcome"], "inconclusive")
        self.assertFalse(list((self.store / "quarantine").iterdir()))
        attempt = Mock(side_effect=["overload", "passed", "overload"])
        result = gate.evidence(self.store, "b" * 40, self.new, self.old, gate=attempt)
        self.assertEqual(result["outcome"], "quarantined")
        self.assertEqual(
            gate.evidence(self.store, "b" * 40, self.new, self.old, gate=attempt), result
        )
        self.assertEqual(attempt.call_count, 3)
        gate.evidence(self.store, "b" * 40, self.new, self.new, gate=self.gate)

    def test_snapshot_includes_wal_excludes_login_and_rejects_unknown_db(self):
        home = self.root / "home"
        home.mkdir(mode=0o700)
        (home / "auth.json").write_text("never copy")
        with (
            closing(sqlite3.connect(home / "thread_history_1.sqlite")) as history,
            closing(sqlite3.connect(home / "state_5.sqlite")) as db,
        ):
            history.execute("pragma journal_mode=wal")
            history.execute("create table saved(value)")
            history.execute("insert into saved values ('earlier reply')")
            history.commit()
            db.execute("pragma journal_mode=wal")
            db.execute("create table fixture(value)")
            db.execute("insert into fixture values (3)")
            db.commit()
            target = self.root / "copy"
            snapshot.databases(home, target)
            self.assertFalse((target / "auth.json").exists())
            with closing(sqlite3.connect(target / "state_5.sqlite")) as copy:
                self.assertEqual(copy.execute("select value from fixture").fetchone(), (3,))
            with closing(sqlite3.connect(target / "thread_history_1.sqlite")) as copy:
                self.assertEqual(
                    copy.execute("select value from saved").fetchone(), ("earlier reply",)
                )
            (home / "unknown.sqlite").touch()
            with self.assertRaises(ValueError):
                snapshot.databases(home, self.root / "refused")

    def test_release_rollback_requires_complete_amendment_chain(self):
        original = core.sha(self.manifest)
        self.run_switch()
        chain = switch.chain(self.window, original, SHA)
        self.assertEqual(chain[-1]["new"], core.sha(self.manifest))
        with self.assertRaises(ValueError):
            switch.chain(self.window, "0" * 64, SHA)
        core.write(self.window / "codex-run1.json", dict(chain[0], sequence=2))
        with self.assertRaises(ValueError):
            switch.chain(self.window, original, SHA)

    def test_commit_lost_before_receipt_still_finishes_forward(self):
        from unittest.mock import patch

        write = core.write

        def crash(path, value):
            write(path, value)
            if path.parent == self.window:
                raise Crash()

        with patch.object(core, "write", crash), self.assertRaises(Crash):
            self.run_switch()
        target = core.sha(self.manifest)
        self.assertEqual(self.run_switch()["outcome"], "promoted")
        self.assertEqual(core.sha(self.manifest), target)
        self.assertEqual(self.services.calls.count("stop_server"), 1)

    def test_hub_rollback_keeps_confirmed_codex_and_refuses_foreign_edits(self):
        import json

        installed = self.manifest.read_bytes()
        self.run_switch()
        gate.evidence(self.store, "b" * 40, self.new, self.new, gate=self.gate)
        rollback = json.dumps(dict(self.original, hub_git_sha="b" * 40, other=False)).encode()
        current = self.manifest.read_bytes()
        projected = switch.rollback_manifest(self.window, installed, current, rollback, self.store)
        self.assertEqual(
            core.decode(projected),
            dict(core.decode(rollback), codex_binary=switch.pin(self.store, self.new)),
        )
        with self.assertRaises(ValueError):
            switch.rollback_manifest(self.window, installed, current + b" ", rollback, self.store)

    def test_first_switch_records_native_pin_and_returns_to_store_seed(self):
        original = self.root / "native"
        original.write_bytes(b"binary")
        original.chmod(0o500)
        external = dict(
            self.original, codex_binary={"path": str(original), "sha256": core.sha(original)}
        )
        core.write(self.manifest, external)
        gate.evidence(self.store, SHA, self.old, self.old, gate=self.gate)
        self.services.crash_at = "server"
        with self.assertRaises(Crash):
            self.run_switch()
        self.assertEqual(self.run_switch()["outcome"], "restored")
        self.assertEqual(core.read(self.manifest), external)
        self.assertEqual(self.run_switch("next")["outcome"], "promoted")
        gate.evidence(self.store, SHA, self.old, self.new, gate=self.gate)
        back = self.tx.change("back", self.new, self.old, allowed=lambda: True, rollback=True)
        self.assertEqual(back["outcome"], "rolled_back")
        self.assertEqual(core.read(self.manifest), self.original)

    def test_transient_rollback_start_failure_does_not_ban_return(self):
        self.run_switch()
        gate.evidence(self.store, SHA, self.old, self.new, gate=self.gate)
        self.services.failure = "server"
        self.assertEqual(
            self.tx.change("back", self.new, self.old, allowed=lambda: True, rollback=True)[
                "outcome"
            ],
            "restored",
        )
        self.assertEqual(
            self.tx.change("again", self.new, self.old, allowed=lambda: True, rollback=True)[
                "outcome"
            ],
            "rolled_back",
        )

    def test_cached_pair_without_readback_cannot_authorize_switch(self):
        (path,) = (self.store / "pairs").glob("*.json")
        old = core.read(path)
        old["checks"].remove("saved_answer_readback")
        core.write(path, old)
        with self.assertRaisesRegex(ValueError, "invalid_evidence"):
            gate.evidence(self.store, SHA, self.new, self.old, gate=None)

    def test_missing_history_cannot_reach_manifest_switch(self):
        from unittest.mock import patch

        home = self.root / "home"
        home.mkdir(mode=0o700)
        # The primary database and a complete rollout survive the partial restore.
        self._history_fixture(home)
        before = self.manifest.read_bytes()

        def check(old, new):
            return snapshot.rollback_check(
                home, npm.verify(self.store, new), npm.verify(self.store, old), new["version"]
            )

        with (
            patch.object(self.services, "check_state", side_effect=check),
            patch.object(gate, "command") as launch,
            patch.object(
                self.services, "ensure_server", wraps=self.services.ensure_server
            ) as server,
        ):
            result = self.run_switch()
        self.assertEqual(result["reason"], "snapshot_inconclusive")
        launch.assert_not_called()
        server.assert_called_once_with(self.original, lock_fd=ANY)
        self.assertEqual(before, self.manifest.read_bytes())
        self.assertFalse((self.store / "active.json").exists())
        self.assertFalse(list(self.window.glob("codex-*.json")))
        self.assertEqual(self.services.running, {"a", "b"})

    def _history_fixture(self, home, *, cwd="/home/example/work"):
        import json

        thread = "00000000-0000-4000-8000-000000000001"
        directory = home / "sessions/2026/01/01"
        directory.mkdir(parents=True)
        rollout = directory / f"rollout-example-{thread}.jsonl"
        rows = [
            ("session_meta", dict(id=thread, cwd=cwd)),
            ("event_msg", dict(type="task_started", turn_id="first")),
            ("turn_context", dict(turn_id="first", cwd=cwd)),
            (
                "event_msg",
                dict(type="task_complete", turn_id="first", last_agent_message="saved answer"),
            ),
            ("event_msg", dict(type="task_started", turn_id="later")),
            ("turn_context", dict(turn_id="later", cwd=cwd)),
            (
                "event_msg",
                dict(
                    type="task_complete",
                    turn_id="later",
                    error="overload",
                    last_agent_message="wrong",
                ),
            ),
        ]
        rollout.write_text("".join(json.dumps(dict(type=k, payload=v)) + "\n" for k, v in rows))
        rollout.chmod(0o600)
        with closing(sqlite3.connect(home / "state_5.sqlite")) as db:
            db.execute("create table threads(id, cwd, rollout_path, archived, updated_at)")
            db.execute("insert into threads values (?,?,?,0,1)", (thread, cwd, str(rollout)))
            db.commit()
        return thread, Path(cwd)

    def test_exact_reply_must_survive_before_continuation(self):
        from unittest.mock import patch

        from hermes_codex_router import codex_gate_actor as actor
        from hermes_codex_router.codex_appserver import StoredTurnOutcome, TurnResult

        home = self.root / "copy"
        home.mkdir(mode=0o700)
        thread, cwd = self._history_fixture(home)
        client = Mock()
        with patch.object(actor, "HOME", home):
            witness = actor.saved_answer(thread, cwd)
        self.assertEqual(witness, ("first", "saved answer"))
        for outcome in [
            StoredTurnOutcome("unknown"),
            StoredTurnOutcome("failed"),
            StoredTurnOutcome("completed", TurnResult("other", None, None)),
            StoredTurnOutcome("completed", None),
        ]:
            client.read_turn_outcome.return_value = outcome
            with self.assertRaisesRegex(ValueError, "saved_answer_unavailable"):
                actor.verify_answer(client, thread, cwd, witness)
        client.read_turn_outcome.return_value = StoredTurnOutcome(
            "completed", TurnResult("saved answer", None, None)
        )
        actor.verify_answer(client, thread, cwd, witness)
        client.read_turn_outcome.assert_called_with(thread_id=thread, turn_id="first", cwd=cwd)
        client.resume_thread.assert_not_called()

    def test_failed_only_rollout_cannot_hide_a_usable_sample(self):
        home = self.root / "home"
        home.mkdir(mode=0o700)
        thread, cwd = self._history_fixture(home)
        (home / snapshot.HISTORY).touch()
        other = "019abcde-1234-7fff-8fff-0123456789ab"
        rollout = next(home.rglob("*.jsonl"))
        failed = rollout.with_name(f"rollout-example-{other}.jsonl")
        lines = rollout.read_text().replace(thread, other).splitlines(keepends=True)
        failed.write_text("".join([lines[0], *lines[4:]]))
        failed.chmod(0o600)
        with closing(sqlite3.connect(home / "state_5.sqlite")) as db:
            db.execute("insert into threads values (?,?,?,0,2)", (other, str(cwd), str(failed)))
            db.commit()
        target = self.root / "copy"
        snapshot.databases(home, target)
        self.assertEqual(snapshot.sample(home, target), (thread, cwd))
        self.assertEqual([p.name for p in target.rglob("*.jsonl")], [rollout.name])

    def test_missing_turn_on_cold_client_stops_before_any_write(self):
        from unittest.mock import patch

        from hermes_codex_router import codex_gate_actor as actor
        from hermes_codex_router.codex_appserver import CodexAppServerClient
        from tests.test_codex_appserver import FakeTransport

        home = self.root / "copy"
        home.mkdir(mode=0o700)
        thread, cwd = self._history_fixture(home, cwd=str(self.root))
        # An empty history may already have been recreated by app-server.
        (home / snapshot.HISTORY).touch()
        summary = dict(id=thread, cwd=str(cwd), historyMode="paginated")
        transport = FakeTransport(
            [
                {"id": 1, "result": {"thread": summary}},
                {"id": 2, "result": {"data": [], "nextCursor": None}},
            ]
        )
        client = CodexAppServerClient(transport, initialized=True)
        with (
            patch.object(actor, "HOME", home),
            patch.object(actor.sys, "argv", ["gate", "1.3.0", thread, str(cwd)]),
            patch.object(actor.subprocess, "check_output", return_value="codex-cli 1.3.0"),
            patch.object(actor, "peer", return_value=nullcontext(client)) as peer,
            patch.object(actor, "turn") as turn,
            patch("builtins.print"),
            self.assertRaisesRegex(ValueError, "saved_answer_unavailable"),
        ):
            actor.check(Mock(server_port=1234), "1.3.0")
        peer.assert_called_once_with(actor.NEW, False)
        self.assertEqual(
            [m["method"] for m in transport.sent], ["thread/read", "thread/turns/list"]
        )
        turn.assert_not_called()
