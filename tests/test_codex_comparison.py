from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from hermes_codex_router import codex_comparison as comparison
from hermes_codex_router import diagnostics
from hermes_codex_router.codex_proxy_health import CodexRuntimeProxyHealth
from hermes_codex_router.hub_config import HubConfig, TerminalSettings


def _observed(**changes):
    return {
        "status": "observed",
        "source": "npm",
        "version": "1.2.3",
        "device": 8,
        "inode": 42,
        "sha256": "a" * 64,
        **changes,
    }


class CodexComparisonTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="s")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.config = HubConfig(
            schema_version=1,
            owner_user_ids=(42,),
            registry_path=self.root / "projects.json",
            state_path=self.root / "state.db",
            codex_socket_path=self.root / "s",
            manage_codex_server=False,
            terminal=TerminalSettings("tmux-only", None, "Ubuntu"),
            projects=(),
            agents=(),
            source_path=self.root / "hub.json",
            codex_stdio_executable=self.root / "codex",
        )

    def test_compare_native_files_not_versions_paths_or_just_hashes(self):
        for changes, expected in (
            ({}, "same_native"),
            ({"inode": 123}, "mismatch"),
            ({"device": 9}, "mismatch"),
            ({"sha256": "a" * 63 + "b"}, "mismatch"),
            ({"sha256": "a" * 63}, "unknown"),
            ({"inode": None}, "unknown"),
        ):
            with (
                self.subTest(changes=changes),
                patch.object(comparison, "discover_codex", return_value=_observed()),
                patch.object(comparison, "_server", return_value=_observed(**changes)),
                patch.object(comparison, "inspect_codex", return_value=_observed()) as fallback,
            ):
                report = comparison.codex_comparison(self.config)
                self.assertEqual(report["status"], expected)
                self.assertEqual(report["comparisons"]["terminal_server"], expected)
                self.assertEqual(report["comparisons"]["terminal_stdio"], "same_native")
                self.assertEqual(report["comparisons"]["server_stdio"], expected)
                fallback.assert_called_once_with(self.config.codex_stdio_executable)
                self.assertEqual(report["update_owner"], "unknown")
                self.assertIn("remedy", report)
                self.assertNotIn("inode", json.dumps(report))

    def test_missing_listener_does_not_hide_configured_fallback_drift(self):
        with (
            patch.object(comparison, "discover_codex", return_value=_observed()),
            patch.object(comparison, "inspect_codex", return_value=_observed(inode=7)),
        ):
            report = comparison.codex_comparison(self.config)
        self.assertEqual(report["status"], "mismatch")
        self.assertEqual(report["server"]["status"], "missing")
        self.assertEqual(report["comparisons"]["terminal_stdio"], "mismatch")
        self.assertEqual(report["comparisons"]["server_stdio"], "unknown")

    def test_unknown_sources_never_match_or_leak_private_details(self):
        for status in ("ambiguous", "missing", "unverified", "unavailable"):
            with (
                self.subTest(status=status),
                patch.object(
                    comparison,
                    "discover_codex",
                    return_value=_observed(
                        status=status, source="/secret", path="/secret", version="secret"
                    ),
                ),
                patch.object(comparison, "_server", return_value=_observed()),
                patch.object(comparison, "inspect_codex") as fallback,
            ):
                config = replace(self.config, codex_stdio_executable=None)
                report = comparison.codex_comparison(config)
                fallback.assert_not_called()
                self.assertEqual(report["terminal"]["status"], status)
                self.assertEqual(report["stdio"]["status"], "not_configured")
                self.assertEqual(report["comparisons"]["terminal_stdio"], "not_configured")
                self.assertEqual(report["status"], "unknown")
                self.assertNotIn("secret", json.dumps(report))

    def test_real_listener_observation_uses_proc_exe_without_connecting(self):
        path = self.config.codex_socket_path
        exe = Path("/proc") / str(os.getpid()) / "exe"
        with (
            socket.socket(socket.AF_UNIX) as listener,
            patch.object(comparison, "_holders", return_value={os.getpid()}),
            patch.object(comparison, "native_identity", return_value=_observed()) as native,
        ):
            listener.bind(str(path))
            listener.listen()
            self.assertEqual(comparison._server(path)["status"], "observed")
            native.assert_called_once_with(exe)
            listener.setblocking(False)
            with self.assertRaises(BlockingIOError):
                listener.accept()

    def test_real_native_comparison_only_observes_files(self):
        # Give an idle fixture process the socket. CI tool-cache interpreters
        # can be group-writable and must not stand in for an admissible image.
        server = self.root / "cat"
        shutil.copyfile("/usr/bin/cat", server)
        server.chmod(0o700)
        launcher = self.root / "codex"
        shutil.copy(server, launcher)
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(self.config.codex_socket_path))
            listener.listen()
            with subprocess.Popen(
                [server], stdin=subprocess.PIPE, pass_fds=(listener.fileno(),)
            ) as child:
                listener.close()
                exe = Path("/proc") / str(child.pid) / "exe"
                with patch.object(Path, "resolve", side_effect=AssertionError):
                    running = comparison.native_identity(exe)
                self.assertEqual(running["inode"], server.stat().st_ino)
                with (
                    patch.dict(os.environ, PATH=str(self.root)),
                    patch("subprocess.Popen", side_effect=AssertionError("execution")),
                ):
                    result = comparison.codex_comparison(self.config)
        self.assertEqual(running["sha256"], result["server"]["sha256"])
        self.assertEqual(result["status"], "mismatch")
        self.assertEqual(result["comparisons"]["terminal_stdio"], "same_native")
        self.assertEqual(result["terminal"]["sha256"], result["server"]["sha256"])
        self.assertEqual(result["server"]["source"], "native")
        self.assertEqual(result["server"]["scope"], "visible_same_user_listener_holder")
        self.assertIsNone(result["server"]["version"])
        self.assertEqual(len(result["server"]["sha256"]), 64)
        self.assertNotIn(str(self.root), json.dumps(result))

    def test_changed_or_shared_listener_discards_observation(self):
        path = self.config.codex_socket_path

        @contextmanager
        def changed(*args):
            yield
            raise ValueError("secret")

        with (
            socket.socket(socket.AF_UNIX) as listener,
            patch.object(comparison, "native_identity", return_value=_observed()) as native,
        ):
            listener.bind(str(path))
            listener.listen()
            with patch.object(comparison, "_holders", return_value={11, 12}):
                self.assertEqual(comparison._server(path)["status"], "ambiguous")
                native.assert_not_called()
            with (
                patch.object(comparison, "_holders", return_value={os.getpid()}),
                patch.object(comparison, "observe_listener", changed),
            ):
                self.assertEqual(comparison._server(path), {"status": "unverified"})
                native.assert_called_once()
            with patch.object(comparison, "_holders", side_effect=[{os.getpid()}, set()]):
                self.assertEqual(comparison._server(path), {"status": "unverified"})

    def test_proc_holder_scan_uses_exact_socket_descriptor_and_is_bounded(self):
        for pid, target in [(11, "socket:[123]"), (12, "socket:[12]"), (13, "socket:[12]")]:
            directory = self.root / str(pid) / "fd"
            directory.mkdir(parents=True)
            (directory / "2").symlink_to(target)
        self.assertEqual(comparison._holders(12, self.root), {12, 13})
        with patch.object(comparison, "_SCAN_LIMIT", 1), self.assertRaises(ValueError):
            comparison._holders(12, self.root)

    def test_inaccessible_peers_do_not_obscure_visible_holder_or_imply_presence(self):
        for pid in (11, 12, 13):
            directory = self.root / str(pid) / "fd"
            directory.mkdir(parents=True)
            (directory / "0").symlink_to("socket:[12]")
        readlink, scandir = os.readlink, os.scandir

        def read(path):
            if Path(path).parent.parent.name == "11":
                raise PermissionError()
            return readlink(path)

        def scan(path):
            if Path(path).parent.name == "12":
                raise PermissionError()
            return scandir(path)

        with patch("os.readlink", read), patch("os.scandir", scan):
            self.assertEqual(comparison._holders(12, self.root), {13})
            self.assertEqual(comparison._holders(123, self.root), set())
        with (
            socket.socket(socket.AF_UNIX) as listener,
            patch.object(comparison, "_holders", return_value=set()),
            patch.object(comparison, "native_identity") as native,
        ):
            listener.bind(str(self.config.codex_socket_path))
            listener.listen()
            self.assertEqual(
                comparison._server(self.config.codex_socket_path)["status"], "unverified"
            )
            native.assert_not_called()

    def test_manifest_is_separate_digest_evidence_only_for_this_installation(self):
        manifest = self.root / "codex-server.json"
        data = {
            "version": 1,
            "state_path": str(self.config.state_path),
            "socket_path": str(self.config.codex_socket_path),
            "codex_binary": {"path": "/secret", "sha256": "b" * 64},
        }
        manifest.write_text(json.dumps(data))
        manifest.chmod(0o600)
        with (
            patch.object(comparison, "_server", return_value=_observed()),
            patch.object(comparison, "discover_codex", return_value=_observed()),
            patch.object(comparison, "inspect_codex", return_value=_observed()),
        ):
            report = comparison.codex_comparison(self.config)
            self.assertEqual(report["manifest_pin"]["server_digest"], "mismatch")
            self.assertEqual(report["status"], "mismatch")
            self.assertEqual(set(report["comparisons"].values()), {"same_native"})
            self.assertNotIn("secret", json.dumps(report))
            manifest.write_text(json.dumps(dict(data, state_path="/other")))
            pin = comparison.codex_comparison(self.config)["manifest_pin"]
            self.assertEqual(pin["status"], "unverified")
            self.assertIsNone(pin["sha256"])
            manifest.write_text(json.dumps(data))
            manifest.chmod(0o644)
            self.assertEqual(comparison.codex_comparison(self.config)["manifest_pin"], pin)

    def test_doctor_opt_in_is_informational_and_failure_is_bounded(self):
        with (
            patch.object(
                diagnostics, "codex_comparison", return_value={"status": "mismatch"}
            ) as add,
            patch.object(
                diagnostics,
                "probe_codex_config_proxy",
                return_value=CodexRuntimeProxyHealth(True, "fixture"),
            ),
            patch.object(diagnostics, "_command_and_service_checks", return_value=[]),
        ):
            original = diagnostics.run_doctor(self.config)
            add.assert_not_called()
            annotated = diagnostics.run_doctor(self.config, include_codex_comparison=True)
            self.assertEqual(annotated.pop("codex_comparison"), {"status": "mismatch"})
            self.assertEqual(annotated, original)
            add.side_effect = RuntimeError("secret")
            failed = diagnostics.run_doctor(self.config, include_codex_comparison=True)
            self.assertEqual(failed.pop("codex_comparison"), {"status": "unknown"})
            self.assertEqual(failed, original)
