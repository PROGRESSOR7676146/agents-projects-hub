"""Interruption points in the Codex manifest transaction, no installed services."""

import sqlite3
from contextlib import closing
from unittest.mock import Mock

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

    def stop_server(self):
        self.stopped = True
        self.event("stop_server")

    def check_state(self, old, new):
        self.event("snapshot")
        return True

    def ensure_server(self, manifest):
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
        with closing(sqlite3.connect(home / "state_5.sqlite")) as db:
            db.execute("pragma journal_mode=wal")
            db.execute("create table fixture(value)")
            db.execute("insert into fixture values (3)")
            db.commit()
            target = self.root / "copy"
            snapshot.databases(home, target)
            self.assertFalse((target / "auth.json").exists())
            with closing(sqlite3.connect(target / "state_5.sqlite")) as copy:
                self.assertEqual(copy.execute("select value from fixture").fetchone(), (3,))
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
