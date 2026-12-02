from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "prune_worktrees", ROOT / "scripts/prune-worktrees.py"
)
assert SPEC is not None and SPEC.loader is not None
PRUNE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = PRUNE  # dataclasses resolve annotations through it
SPEC.loader.exec_module(PRUNE)

DAY = 86400.0


class PruneWorktreesTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        base = Path(scratch.name).resolve()
        self.repo = base / "repo"
        self.archive = base / "archive"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        (self.repo / ".gitignore").write_text(".hub/\nnode_modules/\n")
        (self.repo / "app.txt").write_text("one\n")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "initial")

    def git(self, *args: str, cwd: Path | None = None) -> str:
        completed = subprocess.run(
            ("git", "-c", "user.name=Example", "-c", "user.email=dev@example.com", *args),
            cwd=cwd or self.repo,
            env=PRUNE.git_env(),
            capture_output=True,
            text=True,
            check=True,
        )
        return completed.stdout.strip()

    def add(self, name: str, *options: str, path: Path | None = None) -> Path:
        target = path or self.repo / ".hub" / "worktrees" / name
        self.git("worktree", "add", "-q", *options, str(target))
        return target

    def cli(self, command: str, days: float = 0.0, *extra: str) -> tuple[int, dict]:
        argv = [
            command,
            "--repo",
            str(self.repo),
            "--base",
            "main",
            "--archive-dir",
            str(self.archive),
            "--json",
            *extra,
        ]
        out = StringIO()
        with redirect_stdout(out):
            code = PRUNE.main(argv, now=time.time() + days * DAY)
        return code, json.loads(out.getvalue())

    def decision(self, payload: dict, path: Path) -> tuple[str, str]:
        for item in payload["decisions"]:
            if item["path"] == str(path):
                return item["action"], item["reason"]
        raise AssertionError(f"no decision for {path}")

    def listed(self) -> str:
        return self.git("worktree", "list", "--porcelain")

    def test_status_only_reads(self) -> None:
        path = self.add("dirty", "-b", "feature")
        (path / "app.txt").write_text("changed\n")
        code, payload = self.cli("status", 30)
        self.assertEqual(code, 0)
        self.assertEqual(self.decision(payload, path)[0], "archive")
        self.assertTrue(path.is_dir())
        self.assertFalse(self.archive.exists())
        self.assertEqual((path / "app.txt").read_text(), "changed\n")

    def test_clean_merged_worktree_waits_out_the_grace_period(self) -> None:
        path = self.add("clean", "-b", "done")
        _, payload = self.cli("status", 0)
        self.assertEqual(self.decision(payload, path), ("keep", "recently used"))
        code, payload = self.cli("apply", 2)
        self.assertEqual(code, 0)
        self.assertEqual(self.decision(payload, path), ("remove", "clean and merged"))
        self.assertFalse(path.exists())
        self.assertNotIn(str(path), self.listed())
        self.assertEqual(self.git("branch", "--list", "done"), "done")
        self.assertFalse(self.archive.exists())

    def test_stale_dirty_worktree_is_archived_restorably_then_removed(self) -> None:
        path = self.add("work", "-b", "feature")
        (path / "app.txt").write_text("edited\n")
        (path / "notes.txt").write_text("draft\n")
        (path / ".hub").mkdir()
        (path / ".hub" / "evidence.txt").write_text("evidence\n")
        (path / "node_modules").mkdir()
        (path / "node_modules" / "dep.js").write_text("rebuildable\n")
        _, payload = self.cli("apply", 3)
        self.assertEqual(self.decision(payload, path)[0], "keep")
        self.assertTrue(path.is_dir())

        code, payload = self.cli("apply", 8)
        self.assertEqual(code, 0)
        action, reason = self.decision(payload, path)
        self.assertEqual(action, "archive")
        self.assertIn("2 uncommitted or untracked files", reason)
        self.assertFalse(path.exists())
        self.assertEqual(self.git("branch", "--list", "feature"), "feature")
        [archive] = [r["archive"] for r in payload["results"] if r["path"] == str(path)]
        archive = Path(archive)
        with tarfile.open(archive / "files.tar.gz") as tar:
            self.assertEqual(sorted(tar.getnames()), [".hub/evidence.txt", "notes.txt"])
        meta = json.loads((archive / "meta.json").read_text())
        self.assertEqual(meta["branch"], "feature")
        self.assertEqual(oct(archive.stat().st_mode & 0o777), "0o700")

        restored = self.add("restored", path=self.repo.parent / "restored")
        self.git("checkout", "-q", "feature", cwd=restored)
        self.git("apply", str(archive / "uncommitted.patch"), cwd=restored)
        self.assertEqual((restored / "app.txt").read_text(), "edited\n")

    def test_unmerged_detached_head_stays_reachable_through_an_archive_ref(self) -> None:
        path = self.add("detached", "--detach")
        (path / "app.txt").write_text("unmerged\n")
        self.git("commit", "-q", "-am", "unmerged work", cwd=path)
        head = self.git("rev-parse", "HEAD", cwd=path)
        code, payload = self.cli("apply", 8)
        self.assertEqual(code, 0)
        self.assertEqual(self.decision(payload, path)[0], "remove")
        [ref] = [r["ref"] for r in payload["results"] if r["path"] == str(path)]
        self.assertTrue(ref.startswith("refs/archive/worktrees/"))
        self.assertEqual(self.git("rev-parse", ref), head)
        self.assertFalse(path.exists())

    def test_missing_directory_is_pruned_and_its_head_kept(self) -> None:
        path = self.add("vanished", "--detach")
        (path / "app.txt").write_text("lost?\n")
        self.git("commit", "-q", "-am", "only here", cwd=path)
        head = self.git("rev-parse", "HEAD", cwd=path)
        shutil.rmtree(path)
        code, payload = self.cli("apply", 0)
        self.assertEqual(code, 0)
        self.assertEqual(self.decision(payload, path)[0], "prune")
        self.assertNotIn(str(path), self.listed())
        [ref] = [r["ref"] for r in payload["results"] if r["path"] == str(path)]
        self.assertEqual(self.git("rev-parse", ref), head)

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_read_only_directory_is_kept_instead_of_half_removed(self) -> None:
        path = self.add("stuck", "-b", "stuck")
        (path / "ro").mkdir()
        (path / "ro" / "file.txt").write_text("keep me\n")
        (path / "ro").chmod(0o500)
        self.addCleanup((path / "ro").chmod, 0o700)
        code, payload = self.cli("apply", 8)
        self.assertEqual(code, 0)
        self.assertIn("read-only directory ro", self.decision(payload, path)[1])
        self.assertEqual(payload["results"], [])
        self.assertTrue((path / "ro" / "file.txt").is_file())

    def test_failed_removal_stops_and_keeps_the_archive(self) -> None:
        first = self.add("a-first", "-b", "first")
        second = self.add("b-second", "-b", "second")
        for path in (first, second):
            (path / "notes.txt").write_text("draft\n")
        real_git = PRUNE.git

        def failing_git(cwd: Path, *args: str, **kwargs: object) -> str:
            if args[:2] == ("worktree", "remove"):
                raise PRUNE.PruneError("simulated removal failure")
            return real_git(cwd, *args, **kwargs)

        with mock.patch.object(PRUNE, "git", failing_git):
            code, payload = self.cli("apply", 8)
        self.assertEqual(code, 1)
        [result] = payload["results"]
        self.assertEqual(result["action"], "failed")
        self.assertIn("simulated", result["reason"])
        with tarfile.open(Path(result["archive"]) / "files.tar.gz") as tar:
            self.assertEqual(tar.getnames(), ["notes.txt"])
        self.assertTrue(first.is_dir() and second.is_dir())

    def test_kept_missing_lane_blocks_the_global_prune(self) -> None:
        lane = self.add("lane", "-b", "lane/beta", path=self.repo.parent / "repo-beta")
        gone = self.add("gone", "-b", "gone")
        shutil.rmtree(lane)
        shutil.rmtree(gone)
        code, payload = self.cli("apply", 0)
        self.assertEqual(code, 0)
        self.assertEqual(payload["results"][0]["action"], "skipped")
        self.assertIn(str(lane), self.listed())
        self.assertIn(str(gone), self.listed())

    def test_protected_worktrees_are_kept_however_old(self) -> None:
        locked = self.add("locked", "-b", "long-lived")
        self.git("worktree", "lock", "--reason", "owner keeps it", str(locked))
        lane = self.add("lane", "-b", "lane/alpha", path=self.repo.parent / "repo-alpha")
        busy = self.add("busy", "-b", "busy")
        nested = self.add("nested", "-b", "nested")
        self.git("init", "-q", str(nested / "vendor"))
        operation = self.add("merging", "-b", "merging")
        admin = Path(self.git("rev-parse", "--absolute-git-dir", cwd=operation))
        (admin / "MERGE_HEAD").write_text(self.git("rev-parse", "HEAD") + "\n")
        large = self.add("large", "-b", "large")
        (large / "big.bin").write_bytes(b"x" * 2048)
        sleeper = subprocess.Popen(("sleep", "60"), cwd=busy)
        self.addCleanup(sleeper.wait)
        self.addCleanup(sleeper.kill)

        code, payload = self.cli("apply", 365, "--max-archive-mb", "0")
        self.assertEqual(code, 0)
        reasons = {path: self.decision(payload, path) for path in (locked, lane, busy, nested)}
        self.assertEqual(reasons[locked], ("keep", "locked: owner keeps it"))
        self.assertEqual(reasons[lane][0], "keep")
        self.assertIn("Hub lane", reasons[lane][1])
        self.assertEqual(reasons[busy][0], "keep")
        self.assertIn(f"pid {sleeper.pid}", reasons[busy][1])
        self.assertIn("nested repository", reasons[nested][1])
        self.assertIn("in progress", self.decision(payload, operation)[1])
        self.assertIn("too large", self.decision(payload, large)[1])
        self.assertEqual(payload["results"], [])
        for path in (locked, lane, busy, nested, operation, large):
            self.assertTrue(path.is_dir(), path)

    def test_check_and_warn_report_accumulation(self) -> None:
        self.add("first", "-b", "first")
        self.add("second", "-b", "second")
        self.assertEqual(self.cli("status", 0, "--check")[0], 0)
        self.assertEqual(self.cli("status", 2, "--check")[0], 1)
        self.assertEqual(self.cli("status", 0, "--check", "--threshold", "1")[0], 1)
        for threshold, expected in (("1", "NOTE: 2 linked worktrees"), ("5", "")):
            out = StringIO()
            with redirect_stdout(out):
                code = PRUNE.main(["warn", "--repo", str(self.repo), "--threshold", threshold])
            self.assertEqual(code, 0)
            self.assertEqual(out.getvalue()[: len(expected)], expected)
            if not expected:
                self.assertEqual(out.getvalue(), "")

    def test_missing_base_refuses(self) -> None:
        self.add("any", "-b", "any")
        out, err = StringIO(), StringIO()
        with redirect_stdout(out):
            with redirect_stderr(err):
                code = PRUNE.main(["status", "--repo", str(self.repo), "--base", "origin/none"])
        self.assertEqual(code, 2)
        self.assertIn("base origin/none not found", err.getvalue())


if __name__ == "__main__":
    unittest.main()
