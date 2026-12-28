from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from hermes_codex_router import codex_restart_context as context
from hermes_codex_router import unix_listener_observation as observation
from tests.fd_fixture import assert_descriptor_cleanup


@contextmanager
def _listening(path: Path):
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(path))
        listener.listen(1)
        yield


class CodexListenerObservationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.path = self.root / "d" / "s"
        self.path.parent.mkdir()
        self.enterContext(_listening(self.path))
        self.alias = self.root / "alias"
        self.alias.symlink_to(self.path)

    def test_temporary_socket_directory_or_alias_exchange_invalidates_result(self):
        for target in (self.path, self.path.parent, self.alias):
            with self.subTest(name=target.name):
                original = target.lstat()

                def exchange(_proc, _pid):
                    saved = self.root / "saved"
                    target.rename(saved)
                    if target == self.path.parent:
                        target.mkdir()
                    other = self.path if target != self.alias else self.alias
                    with _listening(other):
                        other.unlink()
                    if target == self.path.parent:
                        target.rmdir()
                    saved.rename(target)
                    return False

                with patch.object(context, "_ancestry_contains", side_effect=exchange) as body:
                    verdict = context.inspect(self.alias, os.getpid())
                body.assert_called_once()
                self.assertTrue(os.path.samestat(target.lstat(), original))
                self.assertEqual(verdict, "unknown")
                self.assertEqual(context.inspect(self.alias, os.getpid()), "dependent")

    def test_same_process_rebind_is_not_accepted_as_same_listener(self):
        def rebind(_proc, _pid):
            self.path.unlink()
            self.enterContext(_listening(self.path))
            return False

        with patch.object(context, "_ancestry_contains", side_effect=rebind) as body:
            self.assertEqual(context.inspect(self.path, os.getpid()), "unknown")
        body.assert_called_once()

    def test_unrelated_sibling_activity_does_not_invalidate(self):
        def unrelated(_proc, _pid):
            sibling = self.path.with_name("other")
            sibling.touch()
            sibling.chmod(0o600)
            sibling.unlink()
            return True

        with patch.object(context, "_ancestry_contains", side_effect=unrelated):
            self.assertEqual(context.inspect(self.alias, os.getpid()), "dependent")

    def test_pidfd_catches_exit_even_if_a_second_holder_keeps_the_socket(self):
        path = self.root / "shared"
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(path))
            listener.listen(1)
            with subprocess.Popen(
                [sys.executable, "-c", "import sys; sys.stdin.buffer.read(1)"],
                pass_fds=(listener.fileno(),),
                stdin=subprocess.PIPE,
            ) as child:
                try:
                    with self.assertRaisesRegex(ValueError, "changed during observation"):
                        with observation.observe_listener(path, child.pid):
                            child.communicate(b"x", timeout=5)
                            # Isolate the process guard from the normal final ownership check.
                            stale = observation.verify_listener(
                                path, context.process_identity(os.getpid())
                            )
                            self.enterContext(
                                patch.object(observation, "verify_listener", return_value=stale)
                            )
                finally:
                    if child.poll() is None:
                        child.kill()
                        child.wait(timeout=5)

    def test_loss_of_a_watch_or_exception_closes_every_handle(self):
        # Other tests' SQLite connections can be collected during shared discovery.
        # Still reject new untracked pidfds/inotify handles and explicit foreign closes.
        def check_handles():
            return assert_descriptor_cleanup(
                self, forbid_preexisting_close=True, forbid_unattributed=True
            )

        for stage in ("_pidfd", "_events", "_watch", "verify_listener"):
            with (
                self.subTest(stage=stage),
                patch.object(observation, stage, side_effect=OSError),
                check_handles(),
            ):
                self.assertEqual(context.inspect(self.path, os.getpid()), "unknown")
        with check_handles(), self.assertRaisesRegex(RuntimeError, "abort"):
            with observation.observe_listener(self.alias, os.getpid()):
                raise RuntimeError("abort")

    def test_missing_pidfd_apis_or_denied_native_call_never_downgrade(self):
        with (
            patch.object(os, "pidfd_open", None, create=True),
            patch.object(observation.ctypes, "CDLL", return_value=object()),
        ):
            self.assertEqual(context.inspect(self.path, os.getpid()), "unknown")
        with (
            patch.object(os, "pidfd_open", side_effect=PermissionError, create=True),
            patch.object(observation.ctypes, "CDLL") as libc,
        ):
            self.assertEqual(context.inspect(self.path, os.getpid()), "unknown")
            libc.assert_not_called()

    def test_nested_aliases_and_linked_directories_are_not_partially_watched(self):
        chain = self.root / "chain"
        chain.symlink_to(self.alias)
        directory = self.root / "linked"
        directory.symlink_to(self.path.parent)
        for path in (chain, directory / self.path.name):
            with self.subTest(path=path), patch.object(context, "_ancestry_contains") as body:
                self.assertEqual(context.inspect(path, os.getpid()), "unknown")
                body.assert_not_called()
