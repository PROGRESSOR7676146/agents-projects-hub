"""Offline tests for the restore boundary and restore of the Claude CLI store (ADR 0130)."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import io
import json
import os
import time
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import patch

from scripts import hub_claude_restore as restore_mod
from scripts import hub_claude_store as store_mod
from scripts import hub_deploy
from tests.test_hub_claude_capture import CaptureFixture
from tests.test_hub_claude_store import DAY, HUB, OTHER_HUB, binary


def _tree(root: Path) -> dict[str, Any]:
    """Every path with its type, mode, link text and content digest."""
    result: dict[str, Any] = {}
    for path in sorted(root.rglob("*")):
        info = path.lstat()
        if path.is_symlink():
            result[str(path.relative_to(root))] = ("link", os.readlink(path))
        elif path.is_dir():
            result[str(path.relative_to(root))] = ("dir", info.st_mode & 0o7777)
        else:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            result[str(path.relative_to(root))] = ("file", info.st_mode & 0o7777, digest)
    return result


def _no_run(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("no command runs in these tests")


def _current(store: Path) -> dict[str, Any]:
    active = store_mod.current(store)
    assert active is not None
    return active


class RestoreFixture(CaptureFixture):
    def setUp(self) -> None:
        super().setUp()
        self.checked: list[Path] = []
        self.captures = 0

    def post_check(self, path: Path, version: str) -> bool:
        self.checked.append(path)
        return super().post_check(path, version)

    def chain(self) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        """X <- Y <- Z: a seed and two promotions; Z is current."""
        x = self.seed()
        self.admit("2.1.320", self.now - 2 * DAY)
        self.assertEqual(self.promote(now=self.now - DAY)["outcome"], "promoted")
        y = store_mod.current(self.store)
        self.admit("2.1.330", self.now - 2 * DAY)
        self.assertEqual(self.promote()["outcome"], "promoted")
        z = store_mod.current(self.store)
        assert y is not None and z is not None
        self.assertEqual((z["previous"], y["previous"]), (y["id"], x["id"]))
        return x, y, z

    def capture_of(self, store: Path) -> Path:
        self.captures += 1
        into = self.base / ("capture-%d" % self.captures)
        into.mkdir(mode=0o700)
        frozen = store_mod.capture_slice(
            store, into, hub_git_sha=HUB, now=self.now, deadline=time.monotonic() + 10
        )
        store_mod.complete_capture(into, frozen, hold_ms=1)
        return into

    def restore(self, source: Path, store: Path, **kwargs: Any) -> dict[str, Any]:
        return restore_mod.restore(
            store,
            source,
            hub_git_sha=kwargs.get("hub", HUB),
            post_check=self.post_check,
            now=self.now,
        )

    def record(self, source: Path) -> dict[str, Any]:
        return json.loads((source / "capture.json").read_text())

    def rewrite(self, source: Path, change: Any) -> None:
        record = self.record(source)
        change(record)
        (source / "capture.json").write_text(json.dumps(record))

    def roll(self, store: Path, at: float) -> dict[str, Any]:
        return store_mod.rollback(
            store, hub_git_sha=HUB, gate=self.gate, post_check=self.post_check, now=at
        )


class BoundaryTests(RestoreFixture):
    def test_new_store_has_an_empty_boundary_and_a_missing_one_is_damage(self) -> None:
        self.assertEqual(store_mod.boundary(self.store), store_mod.EMPTY_BOUNDARY)
        active, _ = self.promoted()
        (self.store / "boundary.json").unlink()
        for action in (
            lambda: self.rollback(),
            lambda: self.capture_of(self.store),
            lambda: store_mod.write_selection(
                self.store,
                active,
                previous=None,
                reason="test",
                hub_git_sha=HUB,
                now=self.now,
            ),
        ):
            with self.assertRaisesRegex(store_mod.StoreRefused, "restore boundary"):
                action()
        status = store_mod.status(self.store, hub_git_sha=HUB, now=self.now)
        self.assertEqual((status["boundary"], status["rollback"]["state"]), ("damaged", "unknown"))

    def test_boundary_format_is_exact(self) -> None:
        good = {"schema": 1, "captures": ["a" * 32], "unproven": ["20260101T000000Z-0123456789ab"]}
        self.assertEqual(store_mod.check_boundary(good), good)
        for bad in (
            dict(good, extra=1),
            dict(good, schema=2),
            dict(good, captures=["a" * 32, "a" * 32]),
            dict(good, captures=["A" * 32]),
            dict(good, unproven=["b", "a"]),
            dict(good, unproven=["20260101T000000Z-0123456789ab"] * 2),
            dict(good, unproven=["../x"]),
            None,
        ):
            with self.assertRaisesRegex(store_mod.StoreRefused, "invalid restore boundary"):
                store_mod.check_boundary(bad)

    def test_listed_target_is_refused_before_any_lookup(self) -> None:
        active, seeded = self.promoted()
        # A valid selection of that name exists; the boundary still wins.
        store_mod._write_json(
            self.store / "boundary.json", dict(store_mod.EMPTY_BOUNDARY, unproven=[seeded["id"]])
        )
        calls = len(self.gate_calls)
        with self.assertRaisesRegex(store_mod.StoreRefused, "beyond the restore boundary"):
            self.rollback()
        self.assertEqual(len(self.gate_calls), calls)  # refused before any gate
        self.assertEqual(store_mod.current(self.store), active)

    def test_listed_ids_are_never_allocated_including_suffixes(self) -> None:
        active, _ = self.promoted()
        base = store_mod._stamp(self.now + 10) + "-" + active["sha256"][:12]
        store_mod._write_json(
            self.store / "boundary.json",
            dict(store_mod.EMPTY_BOUNDARY, unproven=sorted([base, base + "-1"])),
        )
        identifier = store_mod.write_selection(
            self.store, active, previous=None, reason="test", hub_git_sha=HUB, now=self.now + 10
        )
        self.assertEqual(identifier, base + "-2")

    def test_status_distinguishes_boundary_from_a_lost_selection(self) -> None:
        self.seed()
        status = store_mod.status(self.store, hub_git_sha=HUB, now=self.now)
        self.assertEqual(status["rollback"], {"previous": None, "state": "none"})
        self.assertEqual(status["boundary"], store_mod.EMPTY_BOUNDARY)
        self.admit("2.1.320", self.now - 2 * DAY)
        self.promote()
        active = store_mod.current(self.store)
        assert active is not None
        status = store_mod.status(self.store, hub_git_sha=HUB, now=self.now)
        self.assertEqual(status["rollback"]["state"], "present")
        self.assertEqual(status["previous"]["id"], active["previous"])
        store_mod._remove_tree(self.store / "selections" / active["previous"])
        status = store_mod.status(self.store, hub_git_sha=HUB, now=self.now)
        self.assertEqual((status["rollback"]["state"], status["previous"]), ("missing", None))
        store_mod._write_json(
            self.store / "boundary.json",
            dict(store_mod.EMPTY_BOUNDARY, unproven=[active["previous"]]),
        )
        status = store_mod.status(self.store, hub_git_sha=HUB, now=self.now)
        self.assertEqual(status["rollback"]["state"], "boundary")

    def test_status_names_damaged_quarantine_records(self) -> None:
        active, seeded = self.promoted()
        legacy = {"failure": "x", "passed": False, "hub_git_sha": HUB, "sha256": active["sha256"]}
        store_mod._record(self.store, "quarantine", HUB, active["sha256"], legacy)
        damaged = {"scope": "predecessor", "previous_sha256": None}
        store_mod._record(self.store, "quarantine", OTHER_HUB, active["sha256"], damaged)
        store_mod._record(self.store, "quarantine", OTHER_HUB, seeded["sha256"], {})
        (self.store / "quarantine" / "not-a-pair.json").write_text("{}")
        status = store_mod.status(self.store, hub_git_sha=HUB, now=self.now)
        self.assertEqual(
            status["damaged_quarantine"],
            {
                "count": 3,
                "names": sorted(
                    [
                        OTHER_HUB + "-" + active["sha256"] + ".json",
                        OTHER_HUB + "-" + seeded["sha256"] + ".json",
                        "not-a-pair.json",
                    ]
                ),
            },
        )

    def test_capture_links_the_inherited_boundary_and_records_the_restored_one(self) -> None:
        active, seeded = self.promoted()
        into = self.capture_of(self.store)
        record = self.record(into)
        self.assertEqual(
            record["boundary"],
            {"schema": 1, "captures": [record["capture_id"]], "unproven": []},
        )
        sliced = into / "store" / "boundary.json"
        self.assertEqual(sliced.stat().st_ino, (self.store / "boundary.json").stat().st_ino)
        self.assertIn("boundary.json", [e["path"] for e in record["inventory"]])

    def test_capture_names_a_listed_previous_boundary(self) -> None:
        active, seeded = self.promoted()
        inherited = {"schema": 1, "captures": ["c" * 32], "unproven": [seeded["id"]]}
        store_mod._write_json(self.store / "boundary.json", inherited)
        record = self.record(self.capture_of(self.store))
        self.assertEqual(
            record["rollback"],
            {"previous": seeded["id"], "disposition": "boundary", "target": None},
        )
        self.assertEqual(record["boundary"]["captures"], ["c" * 32, record["capture_id"]])
        self.assertEqual(record["boundary"]["unproven"], [seeded["id"]])

    def test_capture_refuses_a_current_selection_beyond_the_boundary(self) -> None:
        active, _ = self.promoted()
        store_mod._write_json(
            self.store / "boundary.json", dict(store_mod.EMPTY_BOUNDARY, unproven=[active["id"]])
        )
        with self.assertRaisesRegex(store_mod.StoreRefused, "beyond the restore boundary"):
            self.capture_of(self.store)


class RestoreTests(RestoreFixture):
    def setUp(self) -> None:
        super().setUp()
        self.target = self.base / "restored"

    def test_restore_rebuilds_the_captured_store_and_its_boundary(self) -> None:
        x, y, z = self.chain()
        source = self.capture_of(self.store)
        before = _tree(source)
        self.checked.clear()
        result = self.restore(source, self.target)
        self.assertEqual(result["outcome"], "restored")
        record = self.record(source)
        self.assertEqual(
            {k: result[k] for k in ("capture_id", "current", "rollback", "boundary")},
            {
                "capture_id": record["capture_id"],
                "current": z["id"],
                "rollback": "included",
                "boundary": {
                    "schema": 1,
                    "captures": [record["capture_id"]],
                    "unproven": [x["id"]],
                },
            },
        )
        self.assertEqual(_tree(source), before)  # the capture directory is never changed
        self.assertEqual(store_mod.boundary(self.target), record["boundary"])
        self.assertEqual(store_mod.current(self.target), z)
        self.assertEqual(store_mod.selection(self.target, y["id"]), y)
        restored, sliced = _tree(self.target), _tree(source / "store")
        for path, value in sliced.items():
            if path != "boundary.json":
                self.assertEqual(restored[path], value)
        self.assertEqual(restored["results"][0], "dir")
        self.assertEqual(len([p for p in restored if p.startswith("results/")]), 1)
        copy = store_mod.object_path(self.target, z["sha256"])
        sliced_object = store_mod.object_path(source / "store", z["sha256"])
        self.assertNotEqual(copy.stat().st_ino, sliced_object.stat().st_ino)
        self.assertEqual(copy.stat().st_nlink, 1)  # a copy, never a link into the archive
        self.assertEqual(copy.read_bytes(), binary("2.1.330"))
        self.assertEqual(len(self.checked), 1)
        self.assertTrue(self.checked[0].parent.parent.name.startswith(".restored.restore-"))
        self.assertEqual(result["abandoned_staging"], [])
        status = store_mod.status(self.target, hub_git_sha=HUB, now=self.now)
        self.assertEqual((status["outcome"], status["rollback"]["state"]), ("current", "present"))
        self.assertTrue(status["pair_verified"])

    def test_restore_replaces_an_empty_directory_but_nothing_else(self) -> None:
        self.promoted()
        source = self.capture_of(self.store)
        self.target.mkdir(mode=0o700)
        self.assertEqual(self.restore(source, self.target)["outcome"], "restored")
        other = self.base / "other"
        other.mkdir(mode=0o700)
        (other / "keep").write_text("x")
        with self.assertRaisesRegex(store_mod.StoreRefused, "absent or empty"):
            self.restore(source, other)
        os.symlink(self.target, self.base / "alias")
        with self.assertRaisesRegex(store_mod.StoreRefused, "absent or empty"):
            self.restore(source, self.base / "alias")
        with self.assertRaisesRegex(store_mod.StoreRefused, "overlap"):
            self.restore(source, source / "store" / "nested")

    def assert_refused(self, source: Path, pattern: str, **kwargs: Any) -> None:
        before = _tree(source)
        with self.assertRaisesRegex((store_mod.StoreRefused, OSError), pattern):
            self.restore(source, self.target, **kwargs)
        self.assertFalse(os.path.lexists(self.target))
        self.assertEqual(sorted(p.name for p in self.base.iterdir() if "restore-" in p.name), [])
        self.assertEqual(_tree(source), before)

    def test_another_release_is_refused(self) -> None:
        self.promoted()
        self.assert_refused(self.capture_of(self.store), "another Hub release", hub=OTHER_HUB)

    def test_changed_content_is_refused_and_staging_removed(self) -> None:
        active, _ = self.promoted()
        source = self.capture_of(self.store)
        path = source / "store" / "candidates" / (active["sha256"] + ".json")
        data = path.read_bytes()
        path.unlink()  # the slice links it; never write the live store's inode
        path.write_bytes(data.replace(b"2.1.320", b"2.1.321"))
        path.chmod(0o600)
        self.assert_refused(source, "does not match")

    def test_source_changed_after_checking_cannot_enter(self) -> None:
        active, _ = self.promoted()
        source = self.capture_of(self.store)
        real = restore_mod.check_tree
        path = source / "store" / "store.json"

        def check_then_change(root: Path, entries: dict[str, Any]) -> None:
            real(root, entries)
            data = path.read_bytes()
            path.unlink()
            path.write_bytes(data.replace(b"1", b"2"))
            path.chmod(0o600)

        with patch.object(restore_mod, "check_tree", side_effect=check_then_change):
            with self.assertRaisesRegex(store_mod.StoreRefused, "does not match: store.json"):
                self.restore(source, self.target)
        self.assertFalse(os.path.lexists(self.target))

    def test_extra_or_missing_paths_are_refused(self) -> None:
        self.promoted()
        source = self.capture_of(self.store)
        extra = source / "store" / "quarantine" / "extra.json"
        extra.write_text("{}")
        extra.chmod(0o600)
        self.assert_refused(source, "unlisted path")
        extra.unlink()
        (source / "store" / "pairs").chmod(0o700)
        for item in (source / "store" / "pairs").iterdir():
            item.unlink()
        self.assert_refused(source, "misses inventory paths")

    def test_inventory_must_match_its_digest_and_the_store_layout(self) -> None:
        self.promoted()
        source = self.capture_of(self.store)
        original = self.record(source)
        self.rewrite(source, lambda r: r["inventory"].pop())
        self.assert_refused(source, "inventory digest mismatch")

        def add(entry: dict[str, Any]) -> Any:
            def change(record: dict[str, Any]) -> None:
                record.clear()
                record.update(json.loads(json.dumps(original)))
                record["inventory"] = sorted(
                    record["inventory"] + [entry], key=lambda item: item["path"]
                )
                record["inventory_sha256"] = hashlib.sha256(
                    store_mod._canonical(record["inventory"])
                ).hexdigest()

            return change

        for entry, pattern in (
            (
                {
                    "path": "pending.json",
                    "type": "file",
                    "mode": 384,
                    "size": 2,
                    "sha256": "0" * 64,
                },
                "unexpected inventory path",
            ),
            ({"path": "results", "type": "dir", "mode": 448}, "unexpected inventory path"),
            (
                {
                    "path": "pairs/../x.json",
                    "type": "file",
                    "mode": 384,
                    "size": 2,
                    "sha256": "0" * 64,
                },
                "invalid inventory path",
            ),
            (
                {
                    "path": "pairs/x.json",
                    "type": "file",
                    "mode": 0o620,
                    "size": 2,
                    "sha256": "0" * 64,
                },
                "unsafe mode",
            ),
            (
                {
                    "path": "pairs/x.json",
                    "type": "file",
                    "mode": 0o4600,
                    "size": 2,
                    "sha256": "0" * 64,
                },
                "unsafe mode",
            ),
            (
                {"path": "quarantine/a", "type": "link", "target": "/etc/passwd"},
                "unexpected inventory path",
            ),
            (
                {
                    "path": "selections/20260101T000000Z-0123456789ab/claude",
                    "type": "link",
                    "target": "/usr/bin/true",
                },
                "orphan path|invalid link",
            ),
        ):
            self.rewrite(source, add(entry))
            self.assert_refused(source, pattern)

    def test_record_must_use_this_kind_and_these_rules(self) -> None:
        self.promoted()
        source = self.capture_of(self.store)
        original = (source / "capture.json").read_bytes()
        for change, pattern in (
            (lambda r: r.update(rules={"store": 1, "quarantine_scope": 1}), "store rules"),
            (lambda r: r.update(kind="other"), "store rules"),
            (lambda r: r.update(extra=1), "invalid capture record"),
            (lambda r: r.update(boundary=None), "invalid restore boundary"),
            (lambda r: r["current"].update(previous=None), "invalid capture record"),
        ):
            (source / "capture.json").write_bytes(original)
            self.rewrite(source, change)
            self.assert_refused(source, pattern)
        (source / "capture.json").write_bytes(b"{")
        self.assert_refused(source, "not valid JSON")

    def test_record_claims_are_checked_against_the_slice(self) -> None:
        x, y, z = self.chain()
        source = self.capture_of(self.store)
        original = (source / "capture.json").read_bytes()
        for change, pattern in (
            (lambda r: r["boundary"].update(unproven=[]), "boundary does not match"),
            (lambda r: r["boundary"].update(captures=["d" * 32]), "boundary does not match"),
            (
                lambda r: r["rollback"].update(disposition="missing", target=None),
                "records outside the capture",
            ),
            (
                lambda r: r["rollback"].update(disposition="none", target=None),
                "does not match its record",
            ),
            (lambda r: r["current"].update(version="2.1.999"), "does not match its record"),
        ):
            (source / "capture.json").write_bytes(original)
            self.rewrite(source, change)
            self.assert_refused(source, pattern)

    def test_failed_post_check_publishes_nothing(self) -> None:
        self.promoted()
        source = self.capture_of(self.store)
        self.post_failures.add("2.1.320")
        self.assert_refused(source, "post-check")

    def test_rename_is_the_commit_point(self) -> None:
        self.promoted()
        source = self.capture_of(self.store)
        real = store_mod._fsync_dir

        def fsync(path: Path) -> None:
            if path == self.base:
                raise OSError("sync failed")
            real(path)

        with patch.object(store_mod, "_fsync_dir", side_effect=fsync):
            result = self.restore(source, self.target)
        self.assertEqual((result["outcome"], result["published"]), ("needs_inspection", True))
        self.assertIn("in place", result["reason"])
        self.assertEqual(_current(self.target)["id"], result["current"])

    def test_abandoned_staging_is_named_never_removed(self) -> None:
        self.promoted()
        source = self.capture_of(self.store)
        left = self.base / ".restored.restore-old"
        left.mkdir(mode=0o700)
        (left / "keep").write_text("x")
        result = self.restore(source, self.target)
        self.assertEqual(result["abandoned_staging"], [left.name])
        self.assertTrue((left / "keep").exists())


class NonWideningTests(RestoreFixture):
    """Restore, rollback, capture and restore again never widen rollback (ADR 0130)."""

    def test_rollback_after_restore_stops_at_the_boundary(self) -> None:
        x, y, z = self.chain()
        a = self.capture_of(self.store)
        first = self.base / "first"
        self.restore(a, first)
        self.assertEqual(store_mod.boundary(first)["unproven"], [x["id"]])
        back = self.roll(first, self.now + 100)  # to the restored target
        self.assertEqual(back["outcome"], "rolled_back")
        self.assertEqual(back["active"]["sha256"], y["sha256"])
        copied = _current(first)
        self.assertEqual(copied["previous"], x["id"])  # rollback copies the target's previous
        with self.assertRaisesRegex(store_mod.StoreRefused, "beyond the restore boundary"):
            self.roll(first, self.now + 200)
        b = self.capture_of(first)
        record = self.record(b)
        self.assertEqual(record["rollback"]["disposition"], "boundary")
        second = self.base / "second"
        self.restore(b, second)
        limit = store_mod.boundary(second)
        self.assertEqual(limit["captures"], [self.record(a)["capture_id"], record["capture_id"]])
        self.assertTrue(set(limit["unproven"]) >= set(store_mod.boundary(first)["unproven"]))
        with self.assertRaisesRegex(store_mod.StoreRefused, "beyond the restore boundary"):
            self.roll(second, self.now + 300)

    def test_inherited_predecessor_survives_a_capture_that_never_names_it(self) -> None:
        x, y, z = self.chain()
        a = self.capture_of(self.store)
        restored = self.base / "restored-a"
        self.restore(a, restored)
        # A local promotion after the restore: D <- Z, eligible as any local history.
        later = self.host_file("2.1.340")
        store_mod.admit(restored, later, "2.1.340", now=self.now - 2 * DAY, fetch=self.fetch_for())
        promoted = store_mod.promote(
            restored,
            hub_git_sha=HUB,
            gate=self.gate,
            post_check=self.post_check,
            now=lambda: self.now + 100,
            window_open=lambda: True,
        )
        self.assertEqual(promoted["outcome"], "promoted")
        d = _current(restored)
        self.assertEqual(d["previous"], z["id"])
        c = self.capture_of(restored)
        record = self.record(c)
        captured = {
            e["path"].split("/")[1]
            for e in record["inventory"]
            if e["path"].startswith("selections/")
        }
        self.assertEqual(captured, {d["id"], z["id"]})  # X is named by neither selection
        self.assertEqual(record["boundary"]["unproven"], sorted([x["id"], y["id"]]))
        again = self.base / "restored-c"
        self.restore(c, again)
        self.assertEqual(
            store_mod.boundary(again),
            {
                "schema": 1,
                "captures": [self.record(a)["capture_id"], record["capture_id"]],
                "unproven": sorted([x["id"], y["id"]]),
            },
        )
        back = self.roll(again, self.now + 200)  # to the restored current of capture A
        self.assertEqual((back["outcome"], back["active"]["sha256"]), ("rolled_back", z["sha256"]))
        with self.assertRaisesRegex(store_mod.StoreRefused, "beyond the restore boundary"):
            self.roll(again, self.now + 300)  # refused at Y
        status = store_mod.status(again, hub_git_sha=HUB, now=self.now + 300)
        self.assertEqual(status["rollback"], {"previous": y["id"], "state": "boundary"})


class RestoreCommandTests(RestoreFixture):
    def setUp(self) -> None:
        super().setUp()
        self.target = self.base / "restored"

    def installation(self, store: Path | None = None) -> dict[str, Any]:
        return {
            "claude_store": str(store or self.target),
            "ops_dir": str(self.ops),
            "claude_window": "02:00-05:30",
        }

    def active(self) -> dict[str, Any]:
        return {
            "root": "/home/example/release",
            "git_sha": HUB,
            "claude_executable": str(store_mod.stable_path(self.target)),
        }

    def run_restore(self, source: Path) -> dict[str, Any]:
        with patch.object(store_mod, "release_post_check", return_value=self.post_check):
            return hub_deploy.claude_restore(self.installation(), source, discover=self.active)

    def test_restore_holds_the_lock_and_refuses_a_busy_one_at_once(self) -> None:
        self.promoted()
        source = self.capture_of(self.store)
        fd = os.open(self.ops / "deploy.lock", os.O_CREAT | os.O_RDWR, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        with self.assertRaisesRegex(BlockingIOError, "deploy lock is busy"):
            self.run_restore(source)
        fcntl.flock(fd, fcntl.LOCK_UN)
        self.assertFalse(os.path.lexists(self.target))
        self.assertEqual(self.run_restore(source)["outcome"], "restored")

    def test_hold_window_and_another_release_refuse(self) -> None:
        self.promoted()
        source = self.capture_of(self.store)
        gate = self.ops / hub_deploy.ARCHIVE_GATE_DIR
        gate.mkdir(mode=0o700)
        (gate / "hold.json").write_text("{}")
        with self.assertRaisesRegex(hub_deploy.Refused, "archive consumer hold"):
            self.run_restore(source)
        (gate / "hold.json").unlink()
        with patch.object(self, "active", return_value=dict(self.active(), claude_executable="x")):
            with self.assertRaisesRegex(hub_deploy.Refused, "does not run the Claude CLI store"):
                self.run_restore(source)
        self.assertFalse(os.path.lexists(self.target))

    def test_command_maps_exit_codes_and_loads_an_absent_store(self) -> None:
        self.promoted()
        source = self.capture_of(self.store)
        args = argparse.Namespace(
            action="claude-restore",
            as_baseline=False,
            installation=str(self.base / "installation.json"),
            source=str(source),
        )
        calls: list[dict[str, Any]] = []

        def load(path: Path, **kwargs: Any) -> dict[str, Any]:
            calls.append(kwargs)
            return self.installation()

        with (
            patch.object(hub_deploy, "load_installation", side_effect=load),
            patch.object(hub_deploy, "configured_release", return_value=self.active()),
            patch.object(hub_deploy, "discover_installation", side_effect=AssertionError),
            patch.object(store_mod, "release_post_check", return_value=self.post_check),
        ):
            output = io.StringIO()
            with redirect_stdout(output):
                code = hub_deploy.claude_restore_main(args, _no_run, lambda p: 0)
            self.assertEqual((code, json.loads(output.getvalue())["outcome"]), (0, "restored"))
            output = io.StringIO()
            with redirect_stdout(output):
                code = hub_deploy.claude_restore_main(args, _no_run, lambda p: 0)
        self.assertEqual(code, 3)
        self.assertIn("absent or empty", json.loads(output.getvalue())["reason"])
        self.assertEqual(calls, [{"store_may_be_absent": True}] * 2)

    def test_parser_binds_from_to_restore_alone(self) -> None:
        for argv in (
            ["claude-restore", "--installation", "/home/example/i.json"],
            ["claude-status", "--installation", "/home/example/i.json", "--from", "/x"],
            [
                "claude-restore",
                "--installation",
                "/home/example/i.json",
                "--from",
                "/x",
                "--release",
                "v1.2.3",
            ],
        ):
            with self.assertRaises(SystemExit), redirect_stdout(io.StringIO()):
                with patch("sys.stderr", io.StringIO()):
                    hub_deploy.main(argv, runner=_no_run)


class HardeningTests(RestoreFixture):
    """Fail-closed cases from the independent review of the restore change."""

    def setUp(self) -> None:
        super().setUp()
        self.target = self.base / "restored"

    def test_fifo_record_refuses_without_blocking(self) -> None:
        source = self.base / "fifo-capture"
        (source / "store").mkdir(parents=True, mode=0o700)
        source.chmod(0o700)
        os.mkfifo(source / "capture.json", 0o600)
        with self.assertRaisesRegex(store_mod.StoreRefused, "invalid capture record"):
            self.restore(source, self.target)

    def test_unreadable_directory_refuses_restore_and_capture(self) -> None:
        self.promoted()
        source = self.capture_of(self.store)
        extra = source / "store" / "quarantine" / "hidden.json"
        extra.write_text("{}")
        extra.chmod(0o600)
        real = os.scandir

        def scandir(path: Any = ".") -> Any:
            if str(path).endswith("/quarantine"):
                raise PermissionError(13, "denied", str(path))
            return real(path)

        frozen = self.phase_one()  # the live store stays readable
        with patch.object(os, "scandir", side_effect=scandir):
            with self.assertRaises(PermissionError):
                self.restore(source, self.target)
            with self.assertRaises(PermissionError):
                store_mod.complete_capture(self.into, frozen, hold_ms=1)

    def test_every_suffix_is_checked_and_exhaustion_refuses(self) -> None:
        active, _ = self.promoted()
        base = store_mod._stamp(self.now + 10) + "-" + active["sha256"][:12]
        banned = sorted([base] + [base + "-" + str(i) for i in range(1, 1000)])
        store_mod._write_json(
            self.store / "boundary.json", dict(store_mod.EMPTY_BOUNDARY, unproven=banned)
        )
        with self.assertRaisesRegex(store_mod.StoreRefused, "no free selection ID"):
            store_mod.write_selection(
                self.store, active, previous=None, reason="test", hub_git_sha=HUB, now=self.now + 10
            )

    def test_boundary_needs_exact_types_and_unique_members(self) -> None:
        with self.assertRaisesRegex(store_mod.StoreRefused, "invalid restore boundary"):
            store_mod.check_boundary({"schema": True, "captures": [], "unproven": []})
        _, seeded = self.promoted()
        (self.store / "boundary.json").unlink()
        (self.store / "boundary.json").write_text(
            '{"schema": 1, "captures": [], "unproven": ["%s"], "unproven": []}' % seeded["id"]
        )
        (self.store / "boundary.json").chmod(0o600)
        with self.assertRaisesRegex(store_mod.StoreRefused, "restore boundary"):
            self.rollback()
        status = store_mod.status(self.store, hub_git_sha=HUB, now=self.now)
        self.assertEqual(status["boundary"], "damaged")
        (self.store / "boundary.json").unlink()
        (self.store / "boundary.json").write_text("[" * 100_000 + "]" * 100_000)
        status = store_mod.status(self.store, hub_git_sha=HUB, now=self.now)
        self.assertEqual(status["boundary"], "damaged")

    def test_invalid_pair_evidence_refuses_the_capture(self) -> None:
        active, _ = self.promoted()
        store_mod._write_json(self.store / "pairs" / (HUB + "-" + active["sha256"] + ".json"), {})
        with self.assertRaisesRegex(store_mod.StoreRefused, "invalid pair evidence"):
            self.capture_of(self.store)

    def rewrite_selection(self, identifier: str, **changes: Any) -> None:
        directory = self.store / "selections" / identifier
        directory.chmod(0o700)
        record = json.loads((directory / "selection.json").read_text())
        (directory / "selection.json").unlink()
        (directory / "selection.json").write_text(json.dumps(dict(record, **changes)))
        (directory / "selection.json").chmod(0o444)
        directory.chmod(0o555)

    def test_selection_and_receipt_times_are_integers(self) -> None:
        active, _ = self.promoted()
        self.rewrite_selection(active["id"], selected_at=None)
        with self.assertRaisesRegex(store_mod.StoreRefused, "invalid selection record"):
            self.capture_of(self.store)
        self.rewrite_selection(active["id"], selected_at=1)
        receipt = self.store / "candidates" / (active["sha256"] + ".json")
        record = json.loads(receipt.read_text())
        del record["admitted_at"]
        store_mod._write_json(receipt, record)
        with self.assertRaisesRegex(store_mod.StoreRefused, "admission receipt"):
            self.capture_of(self.store)

    def test_a_selection_naming_itself_refuses_the_capture(self) -> None:
        active, _ = self.promoted()
        self.rewrite_selection(active["id"], previous=active["id"])
        with self.assertRaisesRegex(store_mod.StoreRefused, "names itself"):
            self.capture_of(self.store)

    def test_capture_applies_the_restore_mode_policy(self) -> None:
        self.promoted()
        record = self.store / "quarantine" / (OTHER_HUB + "-" + "e" * 64 + ".json")
        store_mod._write_json(record, {"failure": "x"})
        for path, mode in (
            (record, 0o664),
            (self.store / "quarantine", 0o2700),
            (self.store / "quarantine", 0o500),
        ):
            original = path.stat().st_mode & 0o7777
            path.chmod(mode)
            with self.assertRaisesRegex(store_mod.StoreRefused, "unsafe mode"):
                self.capture_of(self.store)
            path.chmod(original)
        self.capture_of(self.store)

    def test_store_path_aliasing_the_capture_is_refused_by_identity(self) -> None:
        self.promoted()
        source = self.capture_of(self.store)
        with self.assertRaisesRegex(store_mod.StoreRefused, "overlap"):
            restore_mod.check_disjoint(source, source / "store" / "quarantine" / "x")
        restore_mod.check_disjoint(source, self.target)

    def test_cleanup_never_removes_a_replaced_staging_directory(self) -> None:
        self.promoted()
        source = self.capture_of(self.store)
        moved = self.base / "moved"

        def build(staging: Path, *args: Any, **kwargs: Any) -> dict[str, Any]:
            os.rename(staging, moved)
            staging.mkdir(mode=0o700)
            (staging / "keep").write_text("not Hub's")
            raise store_mod.StoreRefused("interrupted")

        with patch.object(restore_mod, "_build", side_effect=build):
            with self.assertRaisesRegex(store_mod.StoreRefused, "interrupted"):
                self.restore(source, self.target)
        replacement = [p for p in self.base.iterdir() if p.name.startswith(".restored.restore-")]
        self.assertEqual(len(replacement), 1)
        self.assertTrue((replacement[0] / "keep").exists())
        self.assertFalse(os.path.lexists(self.target))

    def test_only_directories_other_than_the_source_count_as_abandoned(self) -> None:
        self.promoted()
        source = self.base / ".restored.restore-capture"
        source.mkdir(mode=0o700)
        frozen = store_mod.capture_slice(
            self.store, source, hub_git_sha=HUB, now=self.now, deadline=time.monotonic() + 10
        )
        store_mod.complete_capture(source, frozen, hold_ms=1)
        (self.base / ".restored.restore-file").write_text("x")
        closed = self.base / "closed"
        (closed / "inner").mkdir(parents=True)
        closed.chmod(0)  # a link into it raises on any follow
        self.addCleanup(closed.chmod, 0o700)
        os.symlink(closed / "inner", self.base / ".restored.restore-link")
        result = self.restore(source, self.target)
        self.assertEqual(result["abandoned_staging"], [])

    def test_lock_release_after_publication_is_not_a_refusal(self) -> None:
        from contextlib import contextmanager

        self.promoted()
        source = self.capture_of(self.store)
        installation = {
            "claude_store": str(self.target),
            "ops_dir": str(self.ops),
            "claude_window": "02:00-05:30",
        }
        active = {
            "root": "/home/example/release",
            "git_sha": HUB,
            "claude_executable": str(store_mod.stable_path(self.target)),
        }

        @contextmanager
        def lock(*args: Any, **kwargs: Any) -> Any:
            yield
            raise OSError("close failed")

        with (
            patch.object(hub_deploy, "_lock", lock),
            patch.object(store_mod, "release_post_check", return_value=self.post_check),
        ):
            result = hub_deploy.claude_restore(installation, source, discover=lambda: active)
        self.assertEqual((result["outcome"], result["published"]), ("needs_inspection", True))
        self.assertTrue(store_mod.current(self.target))
