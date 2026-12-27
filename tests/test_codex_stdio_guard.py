"""Guarded stdio is one local, same-package amendment, never a generic path edit."""

import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hermes_codex_router import codex_comparison
from hermes_codex_router import codex_stdio_guard as guard
from scripts import hub_deploy
from tests.test_hub_deploy import WindowFixture


def prepare(home):
    version = home / ".nvm/versions/node/v5.0.0"
    package = version / "lib/node_modules/@openai/codex"
    launcher = version / "bin/codex"
    launcher.parent.mkdir(parents=True)
    launcher.symlink_to("../lib/node_modules/@openai/codex/bin/codex.js")
    node = launcher.with_name("node")
    shutil.copyfile(sys.executable, node)
    js = package / "bin/codex.js"
    js.parent.mkdir(parents=True)
    js.write_text("never run")
    (package / "package.json").write_text(json.dumps({"name": "@openai/codex", "version": "1.2.3"}))
    image = package / guard.IMAGE
    image.parent.mkdir(parents=True)
    shutil.copyfile(sys.executable, image)
    helper = image.with_name("helper")
    helper.write_text("verified")
    # A hosted interpreter may be group-writable. Keep fixture modes
    # independent of the source executable and the runner's umask.
    (home / ".local/bin").mkdir(parents=True)
    for root in (home / ".nvm", home / ".local"):
        root.chmod(0o700)
        for item in root.rglob("*"):
            if not item.is_symlink():
                item.chmod(0o700 if item.is_dir() or item in (image, node, js) else 0o600)
    tree = {
        str(p.relative_to(package)): (
            bool(p.stat().st_mode & 0o111),
            hashlib.sha256(p.read_bytes()).hexdigest(),
        )
        for p in package.rglob("*")
        if p.is_file()
    }
    pin = hashlib.sha256(repr(sorted(tree.items())).encode()).hexdigest()
    path = home / ".local/bin" / ("codex-stdio-" + pin)
    shutil.copyfile(guard.__file__, path)
    path.chmod(0o500)
    return launcher, path, pin, helper


class GuardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.enterContext(patch.object(guard, "home", return_value=self.home))
        self.old, self.path, self.pin, self.helper = prepare(self.home)

    def test_doctor_follows_numeric_nvm_move_without_node_and_never_executes(self):
        root = self.old.parents[1]
        new = root.with_name("v12.0.1")
        self.old.with_name("node").unlink()
        root.rename(new)
        alias = self.home / ".nvm/alias/default"
        alias.parent.mkdir(mode=0o700)
        alias.write_text("5")
        alias.chmod(0o600)
        with patch.object(os, "execve", side_effect=AssertionError):
            info = codex_comparison._stdio(self.path)
            self.assertEqual(info["source"], "guarded_npm")
            self.assertEqual(
                info["sha256"], hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest()
            )
            root.mkdir()
            alias.write_text("12")
            self.assertEqual(codex_comparison._stdio(self.path)["status"], "observed")
            for value in ("", "default", "../12", "6", "5"):
                alias.write_text(value)
                self.assertEqual(codex_comparison._stdio(self.path)["status"], "unverified")

    def test_drift_or_lookalike_does_not_observe_or_launch(self):
        for change in ("changed", "link", "extra", "mode", "wrapper"):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as tmp:
                h = Path(tmp)
                old, path, pin, helper = prepare(h)
                if change == "changed":
                    helper.write_text("changed")
                elif change == "link":
                    helper.unlink()
                    helper.symlink_to(old)
                elif change == "extra":
                    helper.with_name("extra").touch()
                elif change == "mode":
                    helper.chmod(0o777)
                else:
                    path.chmod(0o700)
                    path.write_text("#!/bin/sh\nexit 0\n")
                    path.chmod(0o500)
                with (
                    patch.object(guard, "home", return_value=h),
                    patch.object(os, "execve", side_effect=AssertionError),
                ):
                    self.assertEqual(codex_comparison._stdio(path)["status"], "unverified")
                    with self.assertRaises((OSError, ValueError)):
                        guard.check_transition(old, path, pin)

    def test_argv_fd_signals_and_no_silent_version_selection(self):
        with patch.object(guard.signal, "signal"), patch.object(os, "execve") as execute:
            guard.launch(self.path, ["app-server", "--stdio"])
            fd, argv, env = execute.call_args.args
            self.assertIsInstance(fd, int)
            self.assertEqual(argv[1:], ["app-server", "--stdio"])
            self.assertEqual(env["CODEX_MANAGED_BY_NPM"], "1")
            with self.assertRaises(OSError):
                os.fstat(fd)
        self.helper.write_text("other")
        with patch.object(os, "execve", side_effect=AssertionError), self.assertRaises(ValueError):
            guard.launch(self.path, [])


class StdioWindowTests(WindowFixture):
    def write_layout(self, pinned=False):
        super().write_layout(pinned)
        if not hasattr(self, "pin"):
            self.old_entry, self.guarded, self.pin, self.helper = prepare(self.base)
        data = json.loads(self.hub.read_text())
        self.hub.write_text(json.dumps(dict(data, codex_stdio_executable=str(self.old_entry))))

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(guard, "home", return_value=self.base))
        self.enterContext(patch.object(hub_deploy, "_stdio_guard", return_value=guard))
        self.window = self.execute()["id"]
        self.original = self.hub.read_bytes()
        directory = self.base / "inputs"
        directory.mkdir(mode=0o700)
        self.candidate = directory / "config"
        self.write(self.guarded)

    def write(self, path, **extra):
        data = json.loads(self.original)
        self.candidate.write_text(json.dumps(dict(data, codex_stdio_executable=str(path), **extra)))
        self.candidate.chmod(0o600)

    def amend(self, **options):
        return hub_deploy.reconfigure(
            self.install,
            self.manager,
            self.window_runner,
            self.sleeps.append,
            candidate=self.candidate,
            load=lambda: 0,
            stdio_tree=self.pin,
            **options,
        )

    def test_exact_change_manifest_and_reverse(self):
        result = self.amend()
        self.assertEqual(result["outcome"], "ACCEPTED")
        self.assertEqual(result["changed_keys"], ["codex_stdio_executable"])
        self.assertEqual(self.require_status()["manifest"], result["manifest"])
        self.assertEqual(self.hub.read_bytes(), self.candidate.read_bytes())
        self.candidate.write_bytes(self.original)
        self.assertEqual(self.amend()["outcome"], "ACCEPTED")
        self.assertEqual(self.hub.read_bytes(), self.original)

    def test_no_generic_path_or_adoption_or_mixed_changes(self):
        with self.assertRaises(hub_deploy.Refused):
            hub_deploy.config_changes(self.original, self.candidate.read_bytes())
        stops = sum(c[0] == "stop" for c in self.manager.calls)
        for target, extra in (
            (self.guarded, {"topic_panel": True}),
            (self.helper, {}),
            (self.old_entry, {}),
        ):
            self.write(target, **extra)
            with self.assertRaises(hub_deploy.Refused):
                self.amend()
        self.write(self.guarded)
        self.hub.write_bytes(self.candidate.read_bytes())
        with self.assertRaises(hub_deploy.Refused):
            hub_deploy.reconfigure(
                self.install,
                self.manager,
                self.window_runner,
                self.sleeps.append,
                candidate=None,
                stdio_tree=self.pin,
            )
        self.assertEqual(stops, sum(c[0] == "stop" for c in self.manager.calls))

    def test_late_drift_reverts_config(self):
        original = guard.check_transition
        calls = []

        def change(*args):
            calls.append(1)
            if len(calls) == 3:
                self.guarded.chmod(0o700)
                self.guarded.write_text("replaced")
            return original(*args)

        with patch.object(guard, "check_transition", side_effect=change):
            self.assertEqual(self.amend()["outcome"], "REVERTED")
        self.assertEqual(self.hub.read_bytes(), self.original)

    def test_unverified_old_package_blocks_restart_until_recovery(self):
        original = guard.check_transition
        calls = []

        def change(*args):
            calls.append(1)
            if len(calls) == 2:
                self.helper.write_text("damaged")
            return original(*args)

        with patch.object(guard, "check_transition", side_effect=change):
            self.assertEqual(self.amend()["outcome"], "RECOVERY_REQUIRED")
        self.helper.write_text("verified")
        recovered = hub_deploy.recover_amendment(
            self.install, self.manager, self.window_runner, self.sleeps.append
        )
        self.assertEqual(recovered["outcome"], "REVERTED")
        self.assertEqual(self.hub.read_bytes(), self.original)

    def test_wrong_pin_is_refused_without_stopping(self):
        self.pin = "a" * 64
        calls = list(self.manager.calls)
        with self.assertRaises(hub_deploy.Refused):
            self.amend()
        self.assertEqual(calls, self.manager.calls)

    def test_pinned_amendment_cannot_skip_guard_or_enable_other_action(self):
        with self.assertRaises(SystemExit), patch("sys.stderr"):
            hub_deploy.main(
                ["status", "--installation", str(self.input), "--codex-stdio-tree", self.pin]
            )
        self.assertEqual(self.amend()["outcome"], "ACCEPTED")
        result = hub_deploy.rollback_window(
            self.install,
            self.window,
            self.manager,
            self.window_runner,
            self.sleeps.append,
            drop_amendments=True,
        )
        self.assertEqual(result["outcome"], "ROLLED_BACK")
        self.assertEqual(
            json.loads(self.hub.read_bytes())["codex_stdio_executable"], str(self.old_entry)
        )
