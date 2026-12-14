"""Cold restore with a new selection history, never a weaker archive check (ADR 0130)."""

from __future__ import annotations

import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import patch

from scripts import hub_claude_restore as restore_mod
from scripts import hub_claude_store as store
from scripts import hub_deploy
from tests.test_hub_claude_restore import RestoreFixture, _current, _no_run, _tree
from tests.test_hub_claude_store import HUB, OTHER_HUB


class BaselineTests(RestoreFixture):
    def setUp(self) -> None:
        super().setUp()
        self.target = self.base / "restored"

    def baseline(self, source: Path, *, hub: str = HUB) -> dict[str, Any]:
        return restore_mod.restore(
            self.target,
            source,
            hub_git_sha=hub,
            post_check=self.post_check,
            now=self.now,
            as_baseline=True,
        )

    def test_only_fresh_B_with_exact_evidence_and_provenance(self) -> None:
        x, a, b = self.chain()
        d = b["sha256"]
        store._record(
            self.store,
            "quarantine",
            HUB,
            d,
            {"scope": "predecessor", "previous_sha256": x["sha256"]},
        )
        store._record(self.store, "quarantine", OTHER_HUB, a["sha256"], {"damaged": True})
        source = self.capture_of(self.store)
        before = _tree(source)
        record = self.record(source)
        self.assertEqual(record["rollback"]["disposition"], "included")
        self.checked.clear()
        result = self.baseline(source)
        self.assertEqual(_tree(source), before)
        self.assertEqual(len(self.checked), 1)
        new = _current(self.target)
        # Same clock and digest as B: the allocator must not recycle its ID.
        self.assertNotIn(new["id"], (a["id"], b["id"]))
        self.assertEqual((new["previous"], new["sha256"], new["version"]), (None, d, b["version"]))
        self.assertEqual(
            store.stable_path(self.target).read_bytes(), store.stable_path(self.store).read_bytes()
        )
        for folder, names in {
            "selections": [new["id"]],
            "objects": [d],
            "candidates": [d + ".json"],
            "pairs": [store._pair_name(HUB, d)],
        }.items():
            self.assertEqual([p.name for p in (self.target / folder).iterdir()], names)
        for path in ("candidates/" + d + ".json", "pairs/" + store._pair_name(HUB, d)):
            self.assertEqual((self.target / path).read_bytes(), (self.store / path).read_bytes())
        self.assertEqual(_tree(self.target / "quarantine"), _tree(self.store / "quarantine"))
        self.assertTrue(store.quarantined(self.target, HUB, d, after=x["sha256"]))
        self.assertFalse(store.quarantined(self.target, HUB, d, after=a["sha256"]))
        status = store.status(self.target, hub_git_sha=HUB, now=self.now)
        self.assertIs(status["pair_verified"], True)
        self.assertEqual(status["rollback"], {"state": "none", "previous": None})
        self.assertEqual(status["boundary"]["unproven"], sorted(t["id"] for t in (x, a, b)))
        self.assertEqual(status["boundary"]["captures"], [record["capture_id"]])
        (receipt,) = (self.target / "results").iterdir()
        saved = json.loads(receipt.read_bytes())
        for key, expected in {
            "mode": "baseline",
            "hub_git_sha": HUB,
            "capture_id": record["capture_id"],
            "source_current": b["id"],
            "source_rollback": "included",
            "current": new["id"],
            "rollback": "none",
            "boundary": status["boundary"],
            "sha256": d,
            "version": b["version"],
        }.items():
            self.assertEqual((result[key], saved[key]), (expected, expected))
        with self.assertRaisesRegex(store.StoreRefused, "no previous selection"):
            self.roll(self.target, self.now + 1)
        # Default-mode users keep the captured rollback and receipt semantics.
        ordinary = self.base / "ordinary"
        self.assertEqual(self.restore(source, ordinary)["rollback"], "included")
        self.assertEqual(self.roll(ordinary, self.now + 2)["active"]["sha256"], a["sha256"])

    def refused(self, source: Path, reason: str, *, hub: str = HUB) -> None:
        before = _tree(source)
        self.target.mkdir(mode=0o700, exist_ok=True)
        identity = self.target.stat().st_ino
        self.checked.clear()
        with self.assertRaisesRegex(store.StoreRefused, reason):
            self.baseline(source, hub=hub)
        self.assertEqual(self.target.stat().st_ino, identity)
        self.assertEqual(_tree(self.target), {})
        self.assertEqual(_tree(source), before)
        self.assertEqual(list(self.base.glob(".restored.restore-*")), [])

    def test_missing_exact_pair_never_regates_or_falls_back(self) -> None:
        b, a = self.promoted()
        store.run_pair_gate(self.store, self.gate, OTHER_HUB, b, a, now=self.now)
        (self.store / "pairs" / store._pair_name(HUB, b["sha256"])).unlink()
        source = self.capture_of(self.store)
        with patch.object(store, "run_pair_gate", side_effect=_no_run):
            self.refused(source, "pair")
        self.assertFalse(self.checked)
        self.assertEqual(self.restore(source, self.target)["outcome"], "restored")

    def test_release_ban_and_damaged_ban_block_even_with_pair(self) -> None:
        b, _ = self.promoted()
        for ban in (
            {"outcome": "revert", "failure": "abandoned_by_switch"},
            {"scope": "predecessor"},
        ):
            store._record(self.store, "quarantine", HUB, b["sha256"], ban)
            self.refused(self.capture_of(self.store), "quarantin")
            self.assertFalse(self.checked)

    def test_no_shortcut_around_A_release_or_post_check(self) -> None:
        b, a = self.promoted()
        source = self.capture_of(self.store)
        self.refused(source, "another Hub release", hub=OTHER_HUB)
        self.post_failures.add(b["version"])
        self.refused(source, "post-check")
        self.assertEqual(len(self.checked), 1)
        self.post_failures.clear()
        path = store.object_path(source / "store", a["sha256"])
        path.parent.chmod(0o755)
        size = path.stat().st_size
        path.unlink()  # break the capture hardlink, never change the original
        path.write_bytes(b"!" * size)
        path.chmod(0o555)
        path.parent.chmod(0o555)
        self.refused(source, "does not match")
        self.assertFalse(self.checked)

    def test_valid_hashes_do_not_replace_semantic_checks(self) -> None:
        b, _ = self.promoted()
        source = self.capture_of(self.store)
        self.rewrite(source, lambda record: record["rollback"]["target"].update(version="1.0.0"))
        self.refused(source, "does not match")
        self.assertFalse(self.checked)
        # Even a positive receipt must refer to the saved build, not a different version.
        pair = store.pair(self.store, HUB, b["sha256"])
        assert pair is not None
        store._record(self.store, "pairs", HUB, b["sha256"], dict(pair, version="1.0.0"))
        self.refused(self.capture_of(self.store), "pair")
        self.assertFalse(self.checked)

    def test_interrupted_work_is_never_replaced_or_replayed(self) -> None:
        self.promoted()
        source = self.capture_of(self.store)
        self.target.mkdir(mode=0o700)
        pending = self.target / "pending.json"
        pending.write_bytes(b"pending")
        with self.assertRaisesRegex(store.StoreRefused, "absent or empty"):
            self.baseline(source)
        self.assertEqual(pending.read_bytes(), b"pending")
        pending.unlink()
        hold = self.ops / hub_deploy.ARCHIVE_GATE_DIR
        hold.mkdir(mode=0o700)
        (hold / "hold.json").write_text("{}")
        with self.assertRaisesRegex(hub_deploy.Refused, "archive consumer hold"):
            hub_deploy.claude_restore(
                {"ops_dir": str(self.ops), "claude_store": str(self.target)},
                source,
                discover=_no_run,
                as_baseline=True,
            )
        self.assertEqual(_tree(self.target), {})

    def test_full_boundary_cannot_be_truncated_to_retire_ids(self) -> None:
        self.promoted()
        full = [f"20000101T000000Z-{i:012x}" for i in range(store.MAX_BOUNDARY)]
        store._write_json(self.store / store.BOUNDARY, dict(store.EMPTY_BOUNDARY, unproven=full))
        self.refused(self.capture_of(self.store), "boundary")

    def test_source_without_predecessor_also_gets_new_id_and_keeps_limits(self) -> None:
        b = self.seed()
        store.ensure_pair(self.store, self.gate, HUB, now=self.now)
        first = self.baseline(self.capture_of(self.store))
        self.assertNotEqual(first["current"], b["id"])
        source = self.capture_of(self.target)
        self.target = self.base / "second"
        second = self.baseline(source)
        self.assertEqual(
            second["boundary"]["captures"], [first["capture_id"], second["capture_id"]]
        )
        self.assertEqual(second["boundary"]["unproven"], sorted([b["id"], first["current"]]))
        self.assertNotIn(second["current"], second["boundary"]["unproven"])

    def exercise_next_update(self, *, fail: bool) -> None:
        b, a = self.promoted()
        first = self.baseline(self.capture_of(self.store))
        self.store = self.target
        c = self.admit("2.1.330", self.now)
        ready = store.eligible_at(c)
        self.assertEqual(self.promote(now=ready - 1)["reason"], "soaking")
        if fail:
            self.post_failures.add(c["version"])
        self.checked.clear()
        outcome = self.promote(now=ready)
        if fail:
            self.assertEqual(outcome["outcome"], "failed_rolled_back")
            self.assertEqual(store.current_id(self.store), first["current"])
            self.assertEqual(len(self.checked), 2)  # C fails; B rechecked
        else:
            self.assertEqual(outcome["outcome"], "promoted")
            self.assertEqual(_current(self.store)["previous"], first["current"])
            self.assertEqual(self.roll(self.store, ready + 1)["outcome"], "rolled_back")
        again = self.base / "again"
        self.restore(self.capture_of(self.store), again)
        for root in (self.store, again):
            self.assertEqual(_current(root)["sha256"], b["sha256"])
            self.assertTrue(store.quarantined(root, HUB, c["sha256"]))
            self.assertFalse((root / "selections" / a["id"]).exists())
            self.assertEqual(
                store.status(root, hub_git_sha=HUB, now=ready + 2)["rollback"]["state"], "none"
            )
            with self.assertRaisesRegex(store.StoreRefused, "no previous selection"):
                self.roll(root, ready + 2)

    def test_new_failure_returns_to_B_and_rechecks_it(self) -> None:
        self.exercise_next_update(fail=True)

    def test_new_success_rolls_back_only_to_B(self) -> None:
        self.exercise_next_update(fail=False)

    def test_cli_explicit_mode_and_post_publication_uncertainty(self) -> None:
        b, _ = self.promoted()
        source = self.capture_of(self.store)
        args = ["--installation", str(self.base / "i.json"), "--as-baseline"]
        for action in ("claude-status", "claude-capture", "plan"):
            with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                hub_deploy.main([action, *args], runner=_no_run)
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            hub_deploy.main(
                ["claude-restore", *args[:-1], "--as-base", "--from", str(source)], runner=_no_run
            )
        install = {"claude_store": str(self.target), "ops_dir": str(self.ops)}
        release = {
            "git_sha": HUB,
            "root": "/home/example/release",
            "claude_executable": str(store.stable_path(self.target)),
        }
        sync = store._fsync_dir

        def fail_parent(path: Path) -> None:
            if path == self.base:
                raise OSError("parent sync failed")
            sync(path)

        with (
            patch.object(hub_deploy, "load_installation", return_value=install),
            patch.object(hub_deploy, "configured_release", return_value=release),
            patch.object(store, "release_post_check", return_value=self.post_check),
            patch.object(store, "_fsync_dir", side_effect=fail_parent),
        ):
            for code in (2, 3):
                out = io.StringIO()
                with redirect_stdout(out):
                    actual = hub_deploy.main(
                        ["claude-restore", *args, "--from", str(source)], runner=_no_run
                    )
                self.assertEqual(actual, code)
                if code == 2:
                    result = json.loads(out.getvalue())
                    self.assertIs(result["published"], True)
                    self.assertEqual(result["source_current"], b["id"])
                    self.assertEqual(result["current"], store.current_id(self.target))
