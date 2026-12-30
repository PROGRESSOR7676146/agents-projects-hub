"""The attended restart can prove admission is still closed while processes converge."""

from __future__ import annotations

import os
import tempfile
import threading
import unittest
from pathlib import Path

from hermes_codex_router.maintenance_ingress import wait_before_polling


class MaintenanceIngressTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "state.db"
        self.hold = self.db.with_name("state.db.hold-ingress")
        self.stop = threading.Event()

    def test_default_and_stopped_service(self):
        self.assertTrue(wait_before_polling(self.db, self.stop, self.fail))
        self.stop.set()
        self.assertFalse(wait_before_polling(self.db, self.stop, self.fail))

    def test_proof_uses_exact_open_inode_and_release_requires_removal(self):
        self.hold.touch(mode=0o600)
        records = []

        def heartbeat():
            records.append(
                any(p.samefile(self.hold) for p in Path("/proc/self/fd").iterdir() if p.exists())
            )
            self.hold.unlink()

        self.assertTrue(wait_before_polling(self.db, self.stop, heartbeat))
        self.assertEqual(records, [True])

    def test_rearm_must_commit_before_descriptor_is_visible_to_supervisor(self):
        self.hold.touch(mode=0o600)

        def fail_write():
            self.assertFalse(
                any(p.samefile(self.hold) for p in Path("/proc/self/fd").iterdir() if p.exists())
            )
            raise RuntimeError("checkpoint refused")

        with self.assertRaisesRegex(RuntimeError, "checkpoint refused"):
            wait_before_polling(self.db, self.stop, self.fail, on_hold=fail_write)
        self.assertTrue(self.hold.exists())

    def test_changed_marker_during_rearm_cannot_release_ingress(self):
        self.hold.touch(mode=0o600)
        replacement = self.db.with_name("other")
        replacement.touch(mode=0o600)
        with self.assertRaisesRegex(RuntimeError, "hold changed"):
            wait_before_polling(
                self.db, self.stop, self.fail, on_hold=lambda: os.replace(replacement, self.hold)
            )
        with self.assertRaises(FileNotFoundError):
            wait_before_polling(self.db, self.stop, self.fail, on_hold=self.hold.unlink)

    def test_stop_leaves_marker_in_place_and_no_polling(self):
        self.hold.touch(mode=0o600)
        self.assertFalse(wait_before_polling(self.db, self.stop, self.stop.set))
        self.assertTrue(self.hold.exists())

    def test_invalid_or_replaced_hold_cannot_open_gate(self):
        self.hold.symlink_to(self.db)
        with self.assertRaises(OSError):
            wait_before_polling(self.db, self.stop, self.fail)
        self.hold.unlink()
        self.hold.touch(mode=0o600)
        self.hold.chmod(0o644)
        with self.assertRaises(RuntimeError):
            wait_before_polling(self.db, self.stop, self.fail)
        self.hold.chmod(0o600)

        def replace():
            other = self.db.with_name("replacement")
            other.touch(mode=0o600)
            os.replace(other, self.hold)

        with self.assertRaises(RuntimeError):
            wait_before_polling(self.db, self.stop, replace)

    def test_controller_and_direct_keep_health_without_entering_poll_loop(self):
        from types import SimpleNamespace
        from typing import Any, cast
        from unittest.mock import Mock

        from hermes_codex_router.external_service import ExternalAgentService
        from hermes_codex_router.service import ProjectHubService

        self.hold.touch(mode=0o600)
        for cls, publish in (
            (ProjectHubService, "_publish_runtime_health"),
            (ExternalAgentService, "_publish_health"),
        ):
            service = cast(Any, cls.__new__(cls))
            service._stop = threading.Event()
            service.state = SimpleNamespace(_state_path=self.db)
            service.telegram = Mock()
            service.close = Mock()
            service.adapter = None
            heartbeat = Mock(side_effect=lambda **kwargs: service._stop.set())
            setattr(service, publish, heartbeat)
            service.run_forever()
            heartbeat.assert_any_call()
            service.telegram.updates.assert_not_called()
            self.assertTrue(self.hold.exists())
