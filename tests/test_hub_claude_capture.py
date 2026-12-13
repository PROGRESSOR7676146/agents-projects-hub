"""Offline tests for the archive capture of the Claude CLI store (ADR 0130)."""

from __future__ import annotations

import argparse
import errno
import fcntl
import hashlib
import io
import json
import os
import threading
import time
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import patch

from scripts import hub_claude_store as store_mod
from scripts import hub_deploy
from tests.test_hub_claude_store import DAY, HUB, OTHER_HUB, StoreFixture


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _no_run(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("no command runs in these tests")


def _owner(path: Path) -> int:
    return os.geteuid()


def _lock_is_free(ops: Path) -> bool:
    fd = os.open(ops / "deploy.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False
    finally:
        os.close(fd)


class CaptureFixture(StoreFixture):
    def setUp(self) -> None:
        super().setUp()
        self.into = self.base / "capture"
        self.into.mkdir(mode=0o700)

    def promoted(self) -> tuple[dict[str, Any], dict[str, Any]]:
        """A seeded store promoted once: current has a rollback target."""
        seeded = self.seed()
        self.admit("2.1.320", self.now - 2 * DAY)
        result = self.promote()
        self.assertEqual(result["outcome"], "promoted")
        active = store_mod.current(self.store)
        assert active is not None
        return active, seeded

    def phase_one(self, **kwargs: Any) -> dict[str, Any]:
        self.identity = store_mod.check_slice_target(self.store, self.into)
        return store_mod.capture_slice(
            self.store,
            self.into,
            hub_git_sha=kwargs.get("hub", HUB),
            now=self.now,
            deadline=time.monotonic() + kwargs.get("budget", 10.0),
        )

    def capture(self, **kwargs: Any) -> dict[str, Any]:
        frozen = self.phase_one(**kwargs)
        return store_mod.complete_capture(self.into, frozen, hold_ms=1)

    def files(self) -> set[str]:
        root = self.into / "store"
        return {str(p.relative_to(root)) for p in root.rglob("*")}


class SliceTests(CaptureFixture):
    def test_slice_links_regular_files_and_recreates_links(self) -> None:
        active, seeded = self.promoted()
        self.admit("2.1.330", self.now)  # an unselected candidate stays out
        store_mod.save_result(self.store, {"outcome": "current"}, now=self.now)
        record = self.capture()
        sliced = self.into / "store"
        for digest in (active["sha256"], seeded["sha256"]):
            original = self.store / "objects" / digest / "claude"
            copy = sliced / "objects" / digest / "claude"
            self.assertEqual(copy.stat().st_ino, original.stat().st_ino)
            self.assertEqual(oct(copy.stat().st_mode & 0o7777), "0o555")
            self.assertTrue((sliced / "candidates" / (digest + ".json")).is_file())
        self.assertEqual(os.readlink(sliced / "current"), "selections/" + active["id"])
        link = sliced / "selections" / active["id"] / "claude"
        self.assertTrue(link.is_symlink())
        self.assertEqual(os.readlink(link), "../../objects/" + active["sha256"] + "/claude")
        names = self.files()
        self.assertFalse(any(name.startswith("results") and name != "results" for name in names))
        self.assertEqual(
            len([n for n in names if n.startswith("objects/") and n.count("/") == 1]), 2
        )
        self.assertNotIn("pending.json", names)
        # The sliced tree is itself a valid store at the captured selection.
        self.assertEqual(store_mod.current(sliced), store_mod.selection(sliced, active["id"]))
        self.assertEqual(record["current"]["id"], active["id"])
        self.assertEqual(record["rollback"]["disposition"], "included")
        self.assertEqual(record["rollback"]["target"]["id"], seeded["id"])
        self.assertEqual(record["hub_git_sha"], HUB)

    def test_capture_record_is_written_last_and_covers_only_the_slice(self) -> None:
        self.promoted()
        record = self.capture()
        published = json.loads((self.into / "capture.json").read_text())
        self.assertEqual(published, record)
        self.assertEqual(sorted(os.listdir(self.into)), ["capture.json", "store"])
        inventory = record["inventory"]
        self.assertEqual([e["path"] for e in inventory], sorted(self.files()))
        canonical = json.dumps(inventory, sort_keys=True, separators=(",", ":")).encode()
        self.assertEqual(record["inventory_sha256"], hashlib.sha256(canonical).hexdigest())
        for entry in inventory:
            if entry["type"] == "file":
                path = self.into / "store" / entry["path"]
                self.assertEqual(entry["sha256"], _digest(path))
                self.assertEqual(entry["size"], path.stat().st_size)
        self.assertEqual(len(record["capture_id"]), 32)
        self.assertEqual(record["kind"], "hub-claude-store-capture")
        self.assertEqual(record["rules"], {"store": 1, "quarantine_scope": 2})

    def test_slice_survives_every_later_store_write(self) -> None:
        active, seeded = self.promoted()
        store_mod._record(
            self.store, "quarantine", OTHER_HUB, active["sha256"], {"failure": "x", "at": 1}
        )
        frozen = self.phase_one()
        before = {
            str(p.relative_to(self.into)): _digest(p)
            for p in self.into.rglob("*")
            if p.is_file() and not p.is_symlink()
        }
        # After the lock: rollback, promote again, replace every mutable record
        # class, then remove the captured objects as prune does.
        self.assertEqual(self.rollback()["outcome"], "rolled_back")
        self.admit("2.1.340", self.now - 2 * DAY)
        self.promote()
        store_mod.save_result(self.store, {"outcome": "current"}, now=self.now)
        for kind in ("pairs", "quarantine"):
            for path in (self.store / kind).glob("*.json"):
                store_mod._write_json(path, {"replaced": True})
        for digest in (active["sha256"], seeded["sha256"]):
            (self.store / "candidates" / (digest + ".json")).unlink()
            store_mod._remove_tree(self.store / "objects" / digest)
        record = store_mod.complete_capture(self.into, frozen, hold_ms=1)
        after = {
            str(p.relative_to(self.into)): _digest(p)
            for p in self.into.rglob("*")
            if p.is_file() and not p.is_symlink() and p.name != "capture.json"
        }
        self.assertEqual(after, before)
        self.assertEqual(record["current"]["id"], active["id"])
        objects = {e["path"]: e["sha256"] for e in record["inventory"] if e["type"] == "file"}
        self.assertEqual(objects["objects/%s/claude" % active["sha256"]], active["sha256"])

    def test_nothing_is_hashed_under_the_lock(self) -> None:
        self.promoted()
        with patch.object(store_mod, "sha256_file", side_effect=AssertionError("hashed")):
            frozen = self.phase_one()
        record = store_mod.complete_capture(self.into, frozen, hold_ms=1)
        self.assertEqual(record["rollback"]["disposition"], "included")

    def test_seeded_store_has_no_rollback_target(self) -> None:
        seeded = self.seed()
        record = self.capture()
        self.assertEqual(
            record["rollback"], {"previous": None, "disposition": "none", "target": None}
        )
        self.assertEqual(record["current"]["id"], seeded["id"])

    def test_quarantined_rollback_target_is_named_but_left_out(self) -> None:
        active, seeded = self.promoted()
        store_mod._record(
            self.store,
            "quarantine",
            HUB,
            seeded["sha256"],
            {"scope": "predecessor", "previous_sha256": active["sha256"], "failure": "x"},
        )
        record = self.capture()
        self.assertEqual(record["rollback"]["disposition"], "quarantined")
        self.assertEqual(record["rollback"]["previous"], seeded["id"])
        self.assertIsNone(record["rollback"]["target"])
        self.assertNotIn("selections/" + seeded["id"], self.files())
        self.assertNotIn("objects/" + seeded["sha256"], self.files())

    def test_damaged_predecessor_scope_never_lifts_the_quarantine(self) -> None:
        # Only a well-formed digest narrows a verdict to one predecessor
        # (reported by an external backup consumer, 2026-12-13).
        missing = object()
        cases = {
            "active digest": ("active", "quarantined"),
            "other valid digest": ("f" * 64, "included"),
            "legacy record without scope": ("legacy", "quarantined"),
            "missing": (missing, "quarantined"),
            "null": (None, "quarantined"),
            "number": (7, "quarantined"),
            "short": ("abc", "quarantined"),
            "upper case": ("F" * 64, "quarantined"),
            "list": (["f" * 64], "quarantined"),
            "empty record": ("empty", "quarantined"),
            "misspelt scope": ("misspelt", "quarantined"),
        }
        for name, (previous, disposition) in cases.items():
            with self.subTest(name):
                self.setUp()
                active, seeded = self.promoted()
                record: dict[str, Any] = {"scope": "predecessor", "failure": "x"}
                if previous == "legacy":
                    record = {
                        "failure": "x",
                        "passed": False,
                        "hub_git_sha": HUB,
                        "sha256": seeded["sha256"],
                    }
                elif previous == "empty":
                    record = {}
                elif previous == "misspelt":
                    record = {"scope": "predecesor", "previous_sha256": "f" * 64}
                elif previous == "active":
                    record["previous_sha256"] = active["sha256"]
                elif previous is not missing:
                    record["previous_sha256"] = previous
                store_mod._record(self.store, "quarantine", HUB, seeded["sha256"], record)
                self.assertEqual(
                    store_mod.quarantined(
                        self.store, HUB, seeded["sha256"], after=active["sha256"]
                    ),
                    disposition == "quarantined",
                )
                self.assertEqual(self.capture()["rollback"]["disposition"], disposition)
                self.assertIn(f"quarantine/{HUB}-{seeded['sha256']}.json", self.files())
                self.assertEqual(
                    "objects/" + seeded["sha256"] in self.files(), disposition == "included"
                )
                if disposition == "quarantined":
                    with self.assertRaisesRegex(store_mod.StoreRefused, "quarantined"):
                        self.rollback(at=self.now + 60)
                    self.assertEqual(store_mod.current(self.store), active)
                else:
                    result = self.rollback(at=self.now + 60)
                    self.assertEqual(result["outcome"], "rolled_back")
                    self.assertEqual(result["active"]["sha256"], seeded["sha256"])

    def test_invalid_rollback_target_refuses_instead_of_a_smaller_capture(self) -> None:
        active, seeded = self.promoted()
        record = self.store / "selections" / seeded["id"] / "selection.json"
        os.chmod(record.parent, 0o700)
        record.unlink()
        with self.assertRaisesRegex(store_mod.StoreRefused, "rollback target is invalid"):
            self.phase_one()
        self.assertEqual(os.listdir(self.into), [])

    def test_target_pruned_after_successive_rollbacks_is_recorded_as_missing(self) -> None:
        # A -> B -> C -> D -> E ten days apart; retention keeps E, D, C, B. Three
        # rollbacks then select B again, whose previous is the pruned A.
        seeded = self.seed()
        at = self.now - 30 * DAY
        for version in ("2.1.320", "2.1.330", "2.1.340", "2.1.350"):
            at += 10 * DAY
            self.admit(version, at - 2 * DAY)
            self.assertEqual(self.promote(now=at)["outcome"], "promoted")
        self.assertFalse((self.store / "objects" / seeded["sha256"]).exists())
        for _ in range(3):
            self.assertEqual(self.rollback(at=at + DAY)["outcome"], "rolled_back")
        active = store_mod.current(self.store)
        assert active is not None
        self.assertEqual(active["previous"], seeded["id"])
        record = self.capture()
        self.assertEqual(
            record["rollback"],
            {"previous": seeded["id"], "disposition": "missing", "target": None},
        )
        self.assertNotIn("selections/" + seeded["id"], self.files())

    def test_failed_lookup_of_the_switch_journal_is_not_absence(self) -> None:
        self.promoted()
        real = Path.lstat

        def lstat(path: Path, *args: Any, **kwargs: Any) -> os.stat_result:
            if path.name == "pending.json":
                raise OSError(errno.EIO, "I/O error")
            return real(path, *args, **kwargs)

        with patch.object(Path, "lstat", lstat), self.assertRaises(OSError):
            self.phase_one()
        self.assertEqual(os.listdir(self.into), [])

    def test_admission_receipt_must_match_its_selection(self) -> None:
        active, _ = self.promoted()
        receipt = self.store / "candidates" / (active["sha256"] + ".json")
        store_mod._write_json(receipt, {"sha256": active["sha256"], "version": "9.9.9"})
        frozen = self.phase_one()
        with self.assertRaisesRegex(store_mod.StoreRefused, "admission receipt"):
            store_mod.complete_capture(self.into, frozen, hold_ms=1)
        self.assertFalse((self.into / "capture.json").exists())

    def test_changed_rollback_relation_is_refused_in_phase_two(self) -> None:
        active, seeded = self.promoted()
        frozen = self.phase_one()
        directory = self.into / "store" / "selections" / active["id"]
        os.chmod(directory, 0o700)
        record = json.loads((directory / "selection.json").read_text())
        (directory / "selection.json").unlink()
        (directory / "selection.json").write_text(json.dumps(dict(record, previous=None)))
        (directory / "selection.json").chmod(0o444)
        os.chmod(directory, 0o555)
        with self.assertRaisesRegex(store_mod.StoreRefused, "does not match its record"):
            store_mod.complete_capture(self.into, frozen, hold_ms=1)

    def test_unfinished_switch_refuses_before_linking(self) -> None:
        active, seeded = self.promoted()
        store_mod._write_json(
            self.store / "pending.json",
            {
                "phase": "switching",
                "from": seeded["id"],
                "to": active["id"],
                "hub_git_sha": HUB,
                "on_success": [],
                "on_revert": [],
            },
        )
        with self.assertRaisesRegex(store_mod.StoreRefused, "unfinished switch"):
            self.phase_one()
        self.assertEqual(os.listdir(self.into), [])

    def test_capture_directory_must_be_private_empty_outside_and_on_one_filesystem(
        self,
    ) -> None:
        self.seed()
        (self.into / "x").write_text("Base owns this")
        with self.assertRaisesRegex(store_mod.StoreRefused, "empty"):
            store_mod.check_slice_target(self.store, self.into)
        (self.into / "x").unlink()
        self.into.chmod(0o755)
        with self.assertRaisesRegex(store_mod.StoreRefused, "mode 0700"):
            store_mod.check_slice_target(self.store, self.into)
        self.into.chmod(0o700)
        inside = self.store / "results" / "capture"
        inside.mkdir(mode=0o700)
        with self.assertRaisesRegex(store_mod.StoreRefused, "outside the store"):
            store_mod.check_slice_target(self.store, inside)
        alias = self.base / "alias"
        alias.symlink_to(self.into)
        with self.assertRaisesRegex(store_mod.StoreRefused, "canonical"):
            store_mod.check_slice_target(self.store, alias)
        real = store_mod._device
        with patch.object(store_mod, "_device", side_effect=lambda p: real(p) + (p == self.into)):
            with self.assertRaisesRegex(store_mod.StoreRefused, "filesystem"):
                store_mod.check_slice_target(self.store, self.into)
        store_mod.check_slice_target(self.store, self.into)
        shared = self.base / "shared"
        shared.mkdir()
        shared.chmod(0o777)  # writable by others, no sticky bit
        exposed = shared / "capture"
        exposed.mkdir(mode=0o700)
        with self.assertRaisesRegex(store_mod.StoreRefused, "ancestor"):
            store_mod.check_slice_target(self.store, exposed)

    def test_cleanup_acts_only_on_the_validated_directory_and_its_own_files(self) -> None:
        self.promoted()
        self.phase_one()
        (self.into / "keep").write_text("not Hub's")
        store_mod.clear_slice(self.into, self.identity)
        self.assertEqual(os.listdir(self.into), ["keep"])
        # A directory swapped in under the same name is never emptied.
        self.into.rename(self.base / "moved")
        other = self.base / "other"
        other.mkdir(mode=0o700)
        (other / "store").mkdir()
        self.into.symlink_to(other)
        with self.assertRaisesRegex(store_mod.StoreRefused, "capture directory changed"):
            store_mod.clear_slice(self.into, self.identity)
        self.into.unlink()
        self.into.mkdir(mode=0o700)
        with self.assertRaisesRegex(store_mod.StoreRefused, "capture directory changed"):
            store_mod.clear_slice(self.into, self.identity)
        self.assertEqual(os.listdir(other), ["store"])

    def test_work_deadline_stops_linking_and_cleanup_empties_only_the_slice(self) -> None:
        self.promoted()
        with self.assertRaisesRegex(store_mod.StoreRefused, "deadline"):
            self.phase_one(budget=-1.0)
        store_mod.clear_slice(self.into, self.identity)
        self.assertEqual(os.listdir(self.into), [])
        self.assertTrue(self.into.is_dir())
        # Cleanup never changes the shared inodes of the live store.
        active = store_mod.current(self.store)
        assert active is not None
        store_mod.verify_object(self.store, active["sha256"])

    def test_record_count_is_bounded(self) -> None:
        active, _ = self.promoted()
        for hub in ("c" * 40, "d" * 40):
            store_mod._record(self.store, "quarantine", hub, active["sha256"], {"failure": "x"})
        with patch.object(store_mod, "MAX_CAPTURE_RECORDS", 2):
            with self.assertRaisesRegex(store_mod.StoreRefused, "too many"):
                self.phase_one()

    def test_changed_slice_is_refused_in_phase_two(self) -> None:
        self.promoted()
        frozen = self.phase_one()
        (self.into / "store" / "quarantine" / "extra.json").write_text("{}")
        with self.assertRaisesRegex(store_mod.StoreRefused, "slice changed"):
            store_mod.complete_capture(self.into, frozen, hold_ms=1)
        self.assertFalse((self.into / "capture.json").exists())

    def test_retargeted_link_is_refused_in_phase_two(self) -> None:
        active, seeded = self.promoted()
        frozen = self.phase_one()
        current = self.into / "store" / "current"
        current.unlink()
        current.symlink_to("selections/" + seeded["id"])
        with self.assertRaisesRegex(store_mod.StoreRefused, "slice changed"):
            store_mod.complete_capture(self.into, frozen, hold_ms=1)


class CaptureCommandTests(CaptureFixture):
    def installation(self) -> dict[str, Any]:
        return {
            "claude_store": str(self.store),
            "ops_dir": str(self.ops),
            "claude_window": "02:00-05:30",
        }

    def active(self) -> dict[str, Any]:
        return {
            "root": "/home/example/release",
            "git_sha": HUB,
            "claude_executable": str(store_mod.stable_path(self.store)),
        }

    def run_capture(self, wait: float = 0.0) -> dict[str, Any]:
        return hub_deploy.claude_capture(
            self.installation(), self.into, wait=wait, discover=self.active
        )

    def test_phase_two_runs_after_the_lock_is_released(self) -> None:
        self.promoted()
        seen: list[bool] = []
        real = store_mod.complete_capture

        def complete(*args: Any, **kwargs: Any) -> dict[str, Any]:
            seen.append(_lock_is_free(self.ops))
            return real(*args, **kwargs)

        held: list[bool] = []
        real_slice = store_mod.capture_slice

        def capture_slice(*args: Any, **kwargs: Any) -> dict[str, Any]:
            held.append(not _lock_is_free(self.ops))
            return real_slice(*args, **kwargs)

        with (
            patch.object(store_mod, "complete_capture", side_effect=complete),
            patch.object(store_mod, "capture_slice", side_effect=capture_slice),
        ):
            result = self.run_capture()
        self.assertEqual((held, seen), ([True], [True]))
        self.assertEqual(result["outcome"], "captured")
        self.assertGreaterEqual(result["hold_ms"], 0)
        self.assertTrue((self.into / "capture.json").is_file())

    def test_busy_lock_refuses_after_the_bounded_wait(self) -> None:
        self.promoted()
        fd = os.open(self.ops / "deploy.lock", os.O_CREAT | os.O_RDWR, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        started = time.monotonic()
        with self.assertRaisesRegex(BlockingIOError, "deploy lock is busy"):
            self.run_capture(wait=0.3)
        self.assertGreaterEqual(time.monotonic() - started, 0.3)
        self.assertEqual(os.listdir(self.into), [])

    def test_lock_released_within_the_wait_is_taken(self) -> None:
        fd = os.open(self.ops / "deploy.lock", os.O_CREAT | os.O_RDWR, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        threading.Timer(0.2, fcntl.flock, (fd, fcntl.LOCK_UN)).start()
        with hub_deploy._lock(self.installation(), wait=5.0):
            self.assertFalse(_lock_is_free(self.ops))
        self.assertTrue(_lock_is_free(self.ops))

    def test_failed_capture_is_cleaned_after_the_lock_is_released(self) -> None:
        self.promoted()
        cleaned: list[bool] = []
        real_clear = store_mod.clear_slice

        def clear(into: Path, identity: tuple[int, int]) -> None:
            cleaned.append(_lock_is_free(self.ops))
            real_clear(into, identity)

        real_symlink = os.symlink

        def symlink(source: Any, target: Any, *args: Any, **kwargs: Any) -> None:
            if str(target).startswith(str(self.into)):
                raise OSError("disk full")
            real_symlink(source, target, *args, **kwargs)

        with (
            patch.object(store_mod, "clear_slice", side_effect=clear),
            patch.object(store_mod.os, "symlink", side_effect=symlink),
            self.assertRaisesRegex(OSError, "disk full"),
        ):
            self.run_capture()
        self.assertEqual(cleaned, [True])
        self.assertEqual(os.listdir(self.into), [])

    def test_refused_target_directory_is_never_cleaned(self) -> None:
        self.promoted()
        (self.into / "keep").write_text("Base owns this")
        with self.assertRaisesRegex(store_mod.StoreRefused, "empty"):
            self.run_capture()
        self.assertEqual(os.listdir(self.into), ["keep"])

    def test_unfinished_window_refuses_but_archive_hold_does_not(self) -> None:
        self.promoted()
        gate = self.ops / hub_deploy.ARCHIVE_GATE_DIR
        gate.mkdir(mode=0o700)
        (gate / "hold.json").write_text("{}")
        self.assertEqual(self.run_capture()["outcome"], "captured")
        store_mod.clear_slice(self.into, store_mod._identity(self.into))
        window = self.ops / "window-example"
        window.mkdir(mode=0o700)
        for name, content in (
            ("journal.jsonl", b'{"phase":"PLANNED"}\n'),
            ("metadata.json", b"{}"),
        ):
            hub_deploy._write_private(window / name, content)
        with self.assertRaisesRegex(hub_deploy.Refused, "unfinished window"):
            self.run_capture()
        self.assertEqual(os.listdir(self.into), [])

    def test_command_prints_one_result_and_maps_exit_codes(self) -> None:
        self.promoted()
        args = argparse.Namespace(
            action="claude-capture",
            installation=str(self.base / "installation.json"),
            into=str(self.into),
            wait=None,
        )
        with (
            patch.object(hub_deploy, "load_installation", return_value=self.installation()),
            patch.object(hub_deploy, "discover_installation", return_value=self.active()),
        ):
            output = io.StringIO()
            with redirect_stdout(output):
                code = hub_deploy.claude_capture_main(args, _no_run, None, _owner, object())
            self.assertEqual(code, 0)
            result = json.loads(output.getvalue())
            self.assertEqual(result["outcome"], "captured")
            self.assertEqual(result["capture"], str(self.into / "capture.json"))
            output = io.StringIO()
            with redirect_stdout(output):
                code = hub_deploy.claude_capture_main(args, _no_run, None, _owner, object())
        self.assertEqual(code, 3)
        self.assertIn("empty", json.loads(output.getvalue())["reason"])

    def test_wait_is_bounded(self) -> None:
        self.assertEqual(hub_deploy._capture_wait(None), 60.0)
        self.assertEqual(hub_deploy._capture_wait("600"), 600.0)
        for bad in ("601", "-1", "nan", "x"):
            with self.assertRaises(hub_deploy.Refused):
                hub_deploy._capture_wait(bad)


class WriterBarrierTests(CaptureFixture):
    def installation(self) -> dict[str, Any]:
        return {"claude_store": str(self.store), "ops_dir": str(self.ops)}

    def test_store_preparation_takes_the_deploy_lock(self) -> None:
        old_root = self.base / "releases" / "old"
        (old_root / "bin").mkdir(parents=True)
        embedded = old_root / "bin/claude"
        embedded.write_bytes(b"#!/bin/sh\necho '2.1.316 (Claude Code)'\n")
        embedded.chmod(0o755)
        old = {"root": str(old_root), "git_sha": "c" * 40, "claude_executable": str(embedded)}
        new = {"root": str(self.base / "releases/new"), "git_sha": HUB}
        held: list[bool] = []
        real_seed = store_mod.seed

        def root() -> str:
            return old["root"]

        def seed(*args: Any, **kwargs: Any) -> dict[str, Any]:
            held.append(not _lock_is_free(self.ops))
            return real_seed(*args, **kwargs)

        fd = os.open(self.ops / "deploy.lock", os.O_CREAT | os.O_RDWR, 0o600)
        self.addCleanup(os.close, fd)
        with (
            patch.object(store_mod, "release_gate", return_value=self.gate),
            patch.object(store_mod, "release_post_check", return_value=self.post_check),
            patch.object(store_mod, "seed", side_effect=seed),
            patch.object(hub_deploy, "STORE_LOCK_WAIT", 0.2),
        ):
            fcntl.flock(fd, fcntl.LOCK_EX)
            with self.assertRaisesRegex(BlockingIOError, "deploy lock is busy"):
                hub_deploy.prepare_claude_store(self.installation(), old, new, active_root=root)
            self.assertIsNone(store_mod.current_id(self.store))
            fcntl.flock(fd, fcntl.LOCK_UN)
            gate = self.ops / hub_deploy.ARCHIVE_GATE_DIR
            gate.mkdir(mode=0o700)
            (gate / "hold.json").write_text("{}")
            with self.assertRaisesRegex(hub_deploy.Refused, "archive consumer hold"):
                hub_deploy.prepare_claude_store(self.installation(), old, new, active_root=root)
            (gate / "hold.json").unlink()
            # A release activated after this plan's discovery: nothing is touched.
            with self.assertRaisesRegex(hub_deploy.Refused, "plan again"):
                hub_deploy.prepare_claude_store(
                    self.installation(), old, new, active_root=lambda: "/home/example/other"
                )
            self.assertEqual(held, [])
            hub_deploy.prepare_claude_store(self.installation(), old, new, active_root=root)
        self.assertEqual(held, [True])

    def test_run_receipt_is_written_under_the_lock(self) -> None:
        self.seed()
        installation = dict(self.installation(), claude_window="02:00-05:30")
        active = {
            "root": "/home/example/release",
            "git_sha": HUB,
            "claude_executable": str(store_mod.stable_path(self.store)),
        }
        held: list[bool] = []
        real_save = store_mod.save_result

        def save(*args: Any, **kwargs: Any) -> Path:
            held.append(not _lock_is_free(self.ops))
            return real_save(*args, **kwargs)

        args = argparse.Namespace(
            action="claude-rollback",
            installation=str(self.base / "installation.json"),
            release=None,
            rollback_release=None,
            window=None,
            plan=None,
            config=None,
            adopt=False,
            recover=False,
            drop_amendments=False,
            candidate=None,
            candidate_version=None,
        )
        with (
            patch.object(hub_deploy, "load_installation", return_value=installation),
            patch.object(hub_deploy, "discover_installation", return_value=active),
            patch.object(store_mod, "save_result", side_effect=save),
            patch.object(store_mod, "release_gate", return_value=self.gate),
            patch.object(store_mod, "release_post_check", return_value=self.post_check),
            redirect_stdout(io.StringIO()) as output,
        ):
            code = hub_deploy.claude_main(args, _no_run, None, _owner, object())
        self.assertEqual(code, 3)  # a seeded store has no previous selection
        self.assertEqual(held, [True])
        self.assertIn("receipt", json.loads(output.getvalue()))

    def test_writers_wait_a_bounded_time(self) -> None:
        self.assertEqual(
            hub_deploy.CLAUDE_LOCK_WAIT,
            {"claude-status": 0.0, "claude-promote": 30.0, "claude-rollback": 10.0},
        )
