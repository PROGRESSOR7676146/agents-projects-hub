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
        (self.repo / "app.txt").write_text("A\n")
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
        argv = [command, "--repo", str(self.repo), "--base", "main"]
        argv += ["--archive-dir", str(self.archive), "--json", *extra]
        out = StringIO()
        with redirect_stdout(out):
            code = PRUNE.main(argv, now=time.time() + days * DAY)
        return code, json.loads(out.getvalue())

    def decision(self, payload: dict, path: Path) -> tuple[str, str]:
        for item in payload["decisions"]:
            if item["path"] == str(path):
                return item["action"], item["reason"]
        raise AssertionError(f"no decision for {path}")

    def result(self, payload: dict, path: Path) -> dict:
        [found] = [item for item in payload["results"] if item["path"] == str(path)]
        return found

    def listed(self) -> str:
        return self.git("worktree", "list", "--porcelain")

    def test_status_only_reads(self) -> None:
        path = self.add("dirty", "-b", "feature")
        (path / "app.txt").write_text("changed\n")
        code, payload = self.cli("status", 30)
        self.assertEqual(code, 0)
        self.assertEqual(self.decision(payload, path)[0], "archive")
        self.assertEqual(payload["results"], [])
        self.assertTrue(path.is_dir())
        self.assertFalse(self.archive.exists())

    def test_clean_merged_worktree_waits_out_the_grace_period(self) -> None:
        path = self.add("clean", "-b", "done")
        _, payload = self.cli("status", 0)
        self.assertEqual(self.decision(payload, path), ("keep", "recently used"))
        code, payload = self.cli("apply", 2)
        self.assertEqual(code, 0)
        self.assertEqual(self.decision(payload, path), ("remove", "clean and merged"))
        self.assertEqual(self.result(payload, path)["action"], "remove")
        self.assertFalse(path.exists())
        self.assertNotIn(str(path), self.listed())
        self.assertEqual(self.git("branch", "--list", "done"), "done")
        self.assertFalse(self.archive.exists())

    def test_staged_unstaged_and_untracked_work_is_restored_exactly(self) -> None:
        path = self.add("work", "-b", "feature")
        (path / "app.txt").write_text("B staged\n")
        self.git("add", "app.txt", cwd=path)
        (path / "app.txt").write_text("C in the worktree\n")
        (path / "build").mkdir()
        (path / "build" / "notes.txt").write_text("hand-written, not ignored\n")
        (path / "odd\rname").write_text("carriage return\n")
        os.symlink("app.txt", path / "alias")
        (path / ".hub").mkdir()
        (path / ".hub" / "evidence.txt").write_text("ignored evidence\n")
        (path / "node_modules").mkdir()
        (path / "node_modules" / "dep.js").write_text("rebuildable\n")
        _, payload = self.cli("apply", 3)
        self.assertEqual(self.decision(payload, path), ("keep", "active"))

        code, payload = self.cli("apply", 8)
        self.assertEqual(code, 0)
        self.assertEqual(self.decision(payload, path)[0], "archive")
        result = self.result(payload, path)
        self.assertEqual(result["action"], "archive")
        self.assertFalse(path.exists())
        archive = Path(result["archive"])
        self.assertEqual(oct(archive.stat().st_mode & 0o777), "0o700")
        with tarfile.open(archive / "files.tar.gz") as tar:
            names = sorted(tar.getnames())
        expected = sorted([".hub/evidence.txt", "alias", "build/notes.txt", "odd\rname"])
        self.assertEqual(names, expected)

        meta = json.loads((archive / "meta.json").read_text())
        restored = self.repo.parent / "restored"
        self.git("worktree", "add", "-q", "--detach", str(restored), meta["head"])
        self.git("apply", "--index", str(archive / "staged.patch"), cwd=restored)
        self.git("apply", str(archive / "unstaged.patch"), cwd=restored)
        with tarfile.open(archive / "files.tar.gz") as tar:
            tar.extractall(restored, filter="tar")
        self.assertEqual(self.git("show", ":app.txt", cwd=restored), "B staged")
        self.assertEqual((restored / "app.txt").read_text(), "C in the worktree\n")
        self.assertEqual((restored / "odd\rname").read_text(), "carriage return\n")
        self.assertEqual(os.readlink(restored / "alias"), "app.txt")
        self.assertFalse((restored / "node_modules").exists())

    def test_reflog_only_commit_gets_an_archive_ref(self) -> None:
        path = self.add("detached", "--detach")
        (path / "app.txt").write_text("left behind\n")
        self.git("commit", "-q", "-am", "only in the reflog", cwd=path)
        lost = self.git("rev-parse", "HEAD", cwd=path)
        self.git("checkout", "-q", "--detach", "main", cwd=path)
        code, payload = self.cli("apply", 8)
        self.assertEqual(code, 0)
        result = self.result(payload, path)
        self.assertEqual(result["action"], "remove")
        [ref] = result["refs"]
        self.assertTrue(ref.startswith("refs/archive/worktrees/"))
        self.assertEqual(self.git("rev-parse", ref), lost)
        self.assertFalse(path.exists())

    def test_unmerged_detached_head_gets_an_archive_ref(self) -> None:
        path = self.add("unmerged", "--detach")
        (path / "app.txt").write_text("unmerged\n")
        self.git("commit", "-q", "-am", "unmerged work", cwd=path)
        head = self.git("rev-parse", "HEAD", cwd=path)
        code, payload = self.cli("apply", 8)
        self.assertEqual(code, 0)
        self.assertIn("head not merged", self.decision(payload, path)[1])
        [ref] = self.result(payload, path)["refs"]
        self.assertEqual(self.git("rev-parse", ref), head)

    def test_missing_directory_is_left_registered(self) -> None:
        path = self.add("vanished", "-b", "vanished")
        shutil.rmtree(path)
        code, payload = self.cli("apply", 30)
        self.assertEqual(code, 0)
        self.assertIn("directory is missing", self.decision(payload, path)[1])
        self.assertIn(str(path), self.listed())

    def test_protected_worktrees_are_kept_however_old(self) -> None:
        parent = self.repo.parent
        locked = self.add("locked", "-b", "long-lived")
        self.git("worktree", "lock", "--reason", "owner keeps it", str(locked))
        lane = self.add("lane", "-b", "lane/alpha", path=parent / "repo-alpha")
        topic_lane = self.add(
            "topic-lane",
            "-b",
            "hub/topic-7",
            path=parent / "repo" / ".hub" / "topic-worktrees" / "hub-topic-7",
        )
        job = self.add("job", "-b", "job", path=parent / "job")
        job_lane = self.add("job-lane", "-b", "lane/beta", path=parent / "job-beta")
        busy = self.add("busy", "-b", "busy")
        nested = self.add("nested", "-b", "nested")
        (nested / "node_modules").mkdir()
        self.git("init", "-q", str(nested / "node_modules" / "pkg"))
        operation = self.add("merging", "-b", "merging")
        admin = Path(self.git("rev-parse", "--absolute-git-dir", cwd=operation))
        (admin / "MERGE_HEAD").write_text(self.git("rev-parse", "HEAD") + "\n")
        large = self.add("large", "-b", "large")
        (large / "big.bin").write_bytes(b"x" * 2048)
        hidden = self.add("hidden", "-b", "hidden")
        (hidden / "app.txt").write_text("hidden edit\n")
        self.git("update-index", "--assume-unchanged", "app.txt", cwd=hidden)
        sleeper = subprocess.Popen(("sleep", "60"), cwd=busy)
        self.addCleanup(sleeper.wait)
        self.addCleanup(sleeper.kill)

        code, payload = self.cli("apply", 365, "--max-archive-mb", "0", "--protect", str(job))
        self.assertEqual(code, 0)
        expected = {
            locked: "locked: owner keeps it",
            lane: "possible Hub lane of repo",
            topic_lane: "possible Hub lane of repo",
            job: "protected by --protect",
            job_lane: "possible Hub lane of job",
            busy: f"pid {sleeper.pid}",
            nested: "nested repository (node_modules/pkg/)",
            operation: "operation is in progress",
            large: "too large",
            hidden: "assume-unchanged",
        }
        for path, reason in expected.items():
            action, actual = self.decision(payload, path)
            self.assertEqual(action, "keep", path)
            self.assertIn(reason, actual)
            self.assertTrue(path.is_dir(), path)
        self.assertEqual(payload["results"], [])

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_read_only_directory_is_kept_instead_of_half_removed(self) -> None:
        path = self.add("stuck", "-b", "stuck")
        (path / "ro").mkdir()
        (path / "ro" / "file.txt").write_text("keep me\n")
        (path / "ro").chmod(0o500)
        self.addCleanup((path / "ro").chmod, 0o700)
        _, payload = self.cli("apply", 8)
        self.assertIn("directory ro is read-only", self.decision(payload, path)[1])
        self.assertEqual(payload["results"], [])
        self.assertTrue((path / "ro" / "file.txt").is_file())

    def test_worktree_of_another_user_is_kept(self) -> None:
        path = self.add("foreign", "-b", "foreign")
        (path / "notes.txt").write_text("draft\n")
        with mock.patch.object(PRUNE.os, "getuid", return_value=os.getuid() + 1):
            _, payload = self.cli("apply", 8)
        self.assertIn("owned by another user", self.decision(payload, path)[1])
        self.assertTrue(path.is_dir())

    def test_hidden_state_keeps_the_worktree(self) -> None:
        filtered = self.add("filtered", "-b", "filtered")
        submodule = self.add("submodule", "-b", "submodule")
        head = self.git("rev-parse", "HEAD")
        self.git("update-index", "--add", "--cacheinfo", f"160000,{head},vendor", cwd=submodule)
        self.git("commit", "-q", "-m", "gitlink", cwd=submodule)
        self.git("config", "filter.strip.clean", "cat")
        self.git("config", "filter.everything.clean", "cat")  # like a global Git LFS setup
        _, payload = self.cli("status", 8)
        self.assertEqual(self.decision(payload, filtered), ("remove", "clean and merged"))
        (filtered / ".gitattributes").write_text("app.txt filter=strip\n")
        self.git("add", ".gitattributes", cwd=filtered)
        self.git("commit", "-q", "-m", "attributes", cwd=filtered)
        _, payload = self.cli("apply", 8)
        self.assertIn("clean filter applies to app.txt", self.decision(payload, filtered)[1])
        self.assertTrue(filtered.is_dir())
        self.git("config", "--unset", "filter.strip.clean")
        _, payload = self.cli("apply", 8)
        self.assertIn("has submodules", self.decision(payload, submodule)[1])
        self.assertTrue(submodule.is_dir())

    def test_protect_matches_a_symlinked_path(self) -> None:
        path = self.add("linked", "-b", "linked")
        alias = self.repo.parent / "alias"
        os.symlink(path, alias)
        _, payload = self.cli("apply", 8, "--protect", str(alias))
        self.assertEqual(self.decision(payload, path), ("keep", "protected by --protect"))

    def test_fresh_file_named_like_an_internal_key_is_activity(self) -> None:
        path = self.add("named", "-b", "named")
        admin = Path(self.git("rev-parse", "--absolute-git-dir", cwd=path))
        (path / "<index>").write_text("edited just now\n")
        old = time.time() - 30 * DAY
        for item in (admin / "HEAD", admin / "index", admin / "logs" / "HEAD", path):
            os.utime(item, (old, old))
        _, payload = self.cli("status", 0)
        self.assertEqual(self.decision(payload, path), ("keep", "active"))

    def test_unreadable_reflog_stops_before_removal(self) -> None:
        path = self.add("reflog", "-b", "reflog")
        (path / "notes.txt").write_text("draft\n")
        real = PRUNE.run_git

        def failing(cwd: Path, *args: str, **kwargs: object) -> bytes:
            if args[:2] == ("log", "-g"):
                raise PRUNE.PruneError("simulated timeout")
            return real(cwd, *args, **kwargs)

        with mock.patch.object(PRUNE, "run_git", failing):
            code, payload = self.cli("apply", 8)
        self.assertEqual(code, 1)
        self.assertEqual(self.result(payload, path)["action"], "failed")
        self.assertTrue(path.is_dir())

    def test_nested_repository_created_during_the_sweep_keeps_the_worktree(self) -> None:
        path = self.add("late", "-b", "late")
        (path / "notes.txt").write_text("draft\n")
        real = PRUNE.write_archive

        def archive_then_clone(decision: object, target: Path) -> None:
            real(decision, target)
            self.git("init", "-q", str(path / "clone"))

        with mock.patch.object(PRUNE, "write_archive", archive_then_clone):
            _, payload = self.cli("apply", 8)
        self.assertIn("changed during the sweep", self.result(payload, path)["reason"])
        self.assertTrue((path / "clone" / ".git").is_dir())

    def test_failed_removal_stops_and_keeps_the_archive(self) -> None:
        first = self.add("a-first", "-b", "first")
        second = self.add("b-second", "-b", "second")
        for path in (first, second):
            (path / "notes.txt").write_text("draft\n")
        real = PRUNE.run_git

        def failing(cwd: Path, *args: str, **kwargs: object) -> bytes:
            if args[:2] == ("worktree", "remove"):
                raise PRUNE.PruneError("simulated removal failure")
            return real(cwd, *args, **kwargs)

        with mock.patch.object(PRUNE, "run_git", failing):
            code, payload = self.cli("apply", 8)
        self.assertEqual(code, 1)
        [result] = payload["results"]
        self.assertEqual(result["action"], "failed")
        self.assertIn("simulated", result["reason"])
        self.assertTrue(result["remnant"] and result["registered"])
        with tarfile.open(Path(result["archive"]) / "files.tar.gz") as tar:
            self.assertEqual(tar.getnames(), ["notes.txt"])
        self.assertTrue(first.is_dir() and second.is_dir())

    def test_an_edit_during_the_sweep_keeps_the_worktree(self) -> None:
        path = self.add("busy-edit", "-b", "edit")
        (path / "notes.txt").write_text("draft\n")
        real = PRUNE.write_archive

        def archive_then_edit(decision: object, target: Path) -> None:
            real(decision, target)
            (path / "notes.txt").write_text("a newer draft\n")

        with mock.patch.object(PRUNE, "write_archive", archive_then_edit):
            code, payload = self.cli("apply", 8)
        self.assertEqual(code, 0)
        result = self.result(payload, path)
        self.assertEqual(result["action"], "skipped")
        self.assertIn("changed during the sweep", result["reason"])
        self.assertEqual((path / "notes.txt").read_text(), "a newer draft\n")
        self.assertTrue(Path(result["archive"]).is_dir())

    def test_archive_directory_inside_the_worktree_is_refused(self) -> None:
        path = self.add("holder", "-b", "holder")
        (path / "notes.txt").write_text("draft\n")
        argv = ["apply", "--repo", str(self.repo), "--base", "main", "--json"]
        argv += ["--archive-dir", str(path / "archive")]
        out = StringIO()
        with redirect_stdout(out):
            PRUNE.main(argv, now=time.time() + 8 * DAY)
        result = self.result(json.loads(out.getvalue()), path)
        self.assertEqual(result["action"], "skipped")
        self.assertIn("inside this worktree", result["reason"])
        self.assertTrue(path.is_dir())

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
            self.assertTrue(out.getvalue().startswith(expected))
            self.assertEqual(bool(out.getvalue()), bool(expected))

    def test_missing_base_refuses(self) -> None:
        self.add("any", "-b", "any")
        err = StringIO()
        with redirect_stdout(StringIO()), redirect_stderr(err):
            code = PRUNE.main(["status", "--repo", str(self.repo), "--base", "origin/none"])
        self.assertEqual(code, 2)
        self.assertIn("base origin/none not found", err.getvalue())


if __name__ == "__main__":
    unittest.main()
