import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hermes_codex_router import codex_discovery as discovery

INSTALL = Path(__file__).resolve().parents[1] / "scripts/install.sh"


class CodexDiscoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.bin = self.root / "private-marker"
        self.bin.mkdir()
        self.launch = self.bin / "codex"
        self.environment = {"PATH": str(self.bin), "HOME": str(self.root)}
        self.enterContext(patch.dict(os.environ, self.environment, clear=True))

    def native(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(sys.executable, path)
        path.chmod(0o755)

    def test_native_and_running_image_are_passive_file_observations(self):
        self.native(self.launch)
        result = discovery.discover_codex()
        self.assertEqual(result["status"], "observed")
        self.assertEqual(result["source"], "native")
        self.assertIsNone(result["version"])
        self.assertEqual(result["sha256"], hashlib.sha256(self.launch.read_bytes()).hexdigest())
        self.assertEqual(result["device"], self.launch.stat().st_dev)
        self.assertEqual(result["inode"], self.launch.stat().st_ino)
        with patch.object(Path, "resolve", side_effect=AssertionError):
            running = discovery.native_identity(Path(f"/proc/{os.getpid()}/exe"))
        self.assertEqual(running["inode"], Path(sys.executable).stat().st_ino)
        self.assertEqual(running["sha256"], result["sha256"])

    def test_retargeted_launcher_during_observation_is_inconclusive(self):
        original, replacement = self.root / "original", self.root / "replacement"
        self.native(original)
        self.native(replacement)
        self.launch.symlink_to(original)
        read_native = discovery.native_identity

        def replace_during_read(target):
            self.launch.unlink()
            self.launch.symlink_to(replacement)
            return read_native(target)

        with patch.object(discovery, "native_identity", side_effect=replace_during_read):
            result = discovery.discover_codex()
        self.assertEqual(result["status"], "unverified")
        self.assertIsNone(result["sha256"])

    def test_missing_unsafe_and_multiple_search_results(self):
        self.assertEqual(discovery.discover_codex()["status"], "missing")
        self.native(self.launch)
        os.environ["PATH"] = os.pathsep.join([str(self.bin)] * 2)
        self.assertEqual(discovery.discover_codex()["status"], "observed")
        self.native(self.root / "codex")
        os.environ["PATH"] += os.pathsep + str(self.root)
        with patch.object(discovery, "inspect_codex", side_effect=AssertionError):
            result = discovery.discover_codex()
        self.assertEqual(result["status"], "ambiguous")
        self.assertIsNone(result["sha256"])
        for path in (".", "", os.pathsep.join(["/bin"] * 1000)):
            os.environ["PATH"] = path
            self.assertEqual(discovery.discover_codex()["status"], "unverified")

    def test_path_alias_and_non_commands_do_not_hide_a_single_launcher(self):
        self.native(self.launch)
        alias = self.root / "merged-bin"
        alias.symlink_to(self.bin, target_is_directory=True)
        os.environ["PATH"] = os.pathsep.join(map(str, (self.root, alias, self.bin)))
        other = self.root / "codex"
        for kind in ("absent", "directory", "non_executable", "second_command"):
            with self.subTest(kind=kind):
                if kind == "directory":
                    other.mkdir()
                if kind == "non_executable":
                    other.rmdir()
                    other.touch(mode=0o600)
                if kind == "second_command":
                    other.unlink()
                    other.symlink_to(self.launch)
                expected = "ambiguous" if kind == "second_command" else "observed"
                self.assertEqual(discovery.discover_codex()["status"], expected)

    def test_rejects_unsafe_files_and_directories_and_bounds_reads(self):
        self.native(self.launch)
        for mode in (0o775, 0o644, 0o4755):
            self.launch.chmod(mode)
            self.assertEqual(discovery.inspect_codex(self.launch)["status"], "unverified")
        self.launch.chmod(0o755)
        self.bin.chmod(0o777)
        self.assertEqual(discovery.discover_codex()["status"], "unverified")
        self.bin.chmod(0o755)
        with self.launch.open("ab") as stream:
            stream.truncate(1024**3)
        with patch.object(os, "open", side_effect=AssertionError):
            self.assertEqual(discovery.discover_codex()["status"], "unverified")
            self.launch.unlink()
            os.mkfifo(self.launch, 0o700)
            self.assertEqual(discovery.inspect_codex(self.launch)["status"], "unverified")
            self.assertEqual(discovery.discover_codex()["status"], "missing")
        self.launch.unlink()
        self.launch.symlink_to(self.launch)
        self.assertNotEqual(discovery.discover_codex()["status"], "observed")

    def npm(self):
        arch = os.uname().machine
        package = "codex-linux-" + {"x86_64": "x64", "aarch64": "arm64"}[arch]
        root = self.root / "node_modules/@openai/codex"
        launcher = root / "bin/codex.js"
        launcher.parent.mkdir(parents=True)
        launcher.write_text("#!/bin/sh\nexit 99\n")
        launcher.chmod(0o755)
        self.launch.symlink_to(launcher)
        version = "1.2.3"
        platform_version = f"{version}-{package.removeprefix('codex-')}"
        (root / "package.json").write_text(
            json.dumps(
                {
                    "name": "@openai/codex",
                    "type": "module",
                    "version": version,
                    "bin": {"codex": "bin/codex.js"},
                    "optionalDependencies": {
                        f"@openai/{package}": f"npm:@openai/codex@{platform_version}"
                    },
                }
            )
        )
        platform = root / "node_modules/@openai" / package
        target = platform / f"vendor/{arch}-unknown-linux-musl/bin/codex"
        self.native(target)
        (platform / "package.json").write_text(
            json.dumps({"name": "@openai/codex", "version": platform_version})
        )
        return launcher, target, platform

    def test_only_recognized_launcher_and_consistent_platform_package(self):
        launcher, target, platform = self.npm()
        self.assertEqual(discovery.discover_codex()["status"], "unverified")
        digest = hashlib.sha256(launcher.read_bytes()).hexdigest()
        with patch.object(discovery, "_NPM_LAUNCHERS", {digest}):
            result = discovery.discover_codex()
            self.assertEqual(discovery.inspect_codex(launcher), result)
            self.assertEqual(result["source"], "npm")
            self.assertEqual(result["version"], "1.2.3")
            self.assertEqual(result["inode"], target.stat().st_ino)
            self.assertEqual(result["sha256"], hashlib.sha256(target.read_bytes()).hexdigest())
            shadow = launcher.parent / "node_modules"
            shadow.mkdir()
            self.assertEqual(discovery.discover_codex()["status"], "unverified")
            shadow.rmdir()
            (platform / "package.json").write_text('{"name":"private-marker"}')
            rejected = discovery.discover_codex()
            self.assertEqual(rejected["status"], "unverified")
            self.assertNotIn("private-marker", json.dumps(rejected))

    def test_replacement_with_same_package_version_changes_native_digest(self):
        launcher, target, _ = self.npm()
        digest = hashlib.sha256(launcher.read_bytes()).hexdigest()
        with patch.object(discovery, "_NPM_LAUNCHERS", {digest}):
            before = discovery.discover_codex()
            replacement = target.with_suffix(".new")
            self.native(replacement)
            with replacement.open("ab") as stream:
                stream.write(b"replacement")
            replacement.replace(target)
            after = discovery.discover_codex()
        self.assertEqual((before["version"], after["version"]), ("1.2.3", "1.2.3"))
        self.assertNotEqual(before["sha256"], after["sha256"])
        self.assertNotEqual(before["inode"], after["inode"])

    def installer(self, *args):
        return subprocess.run(
            ["/bin/bash", str(INSTALL), *args],
            env=self.environment,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )

    def test_check_only_never_bootstraps_or_runs_shims_on_installed_host(self):
        marker = self.root / "unexpected"
        self.launch.write_text(f'#!/bin/sh\necho private-marker > "{marker}"\n')
        self.launch.chmod(0o755)
        (self.bin / "python3").symlink_to(self.launch)
        unit = self.root / ".config/systemd/user/agents-projects-hub.service"
        unit.parent.mkdir(parents=True)
        unit.write_text("existing")
        before = sorted(self.root.rglob("*"))
        for _ in range(2):
            result = self.installer("--check-codex")
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["status"], "unverified")
            self.assertEqual(report["update_owner"], "unknown")
            self.assertTrue(report["remedy"])
            self.assertNotIn("private-marker", result.stdout + result.stderr)
        self.assertEqual(self.installer().returncode, 2)
        self.assertEqual(self.installer("--check-code").returncode, 2)
        self.assertEqual(sorted(self.root.rglob("*")), before)
        self.assertEqual(unit.read_text(), "existing")

    def test_failed_observer_only_stops_explicit_check(self):
        bootstrap = self.root / "scripts/install.sh"
        bootstrap.parent.mkdir()
        bootstrap.write_text(INSTALL.read_text().replace("/usr/bin/python3", "/bin/false"))
        python = self.bin / "python3"
        python.write_text('#!/bin/sh\necho "$1 $2"\nexit 17\n')
        python.chmod(0o755)
        with patch(__name__ + ".INSTALL", bootstrap):
            explicit = self.installer("--check-codex")
            self.assertNotEqual(explicit.returncode, 0)
            self.assertEqual(explicit.stdout, "")
            normal = self.installer()
            self.assertEqual(normal.returncode, 17)
            self.assertIn("unavailable", normal.stderr)
            self.assertEqual(normal.stdout.strip(), "-m venv")

    def test_bootstrap_observes_first_and_preserves_normal_venv_step(self):
        # Stop immediately at the existing first mutating command.
        python = self.bin / "python3"
        python.write_text('#!/bin/sh\necho "$1 $2"\nexit 17\n')
        python.chmod(0o755)
        result = self.installer()
        self.assertEqual(result.returncode, 17)
        observation, step = result.stdout.splitlines()
        self.assertEqual(json.loads(observation)["status"], "missing")
        self.assertEqual(step, "-m venv")
        self.assertFalse((self.root / ".local").exists())
