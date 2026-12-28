"""A confirmation must either reach the worker or explain the refusal once."""

from __future__ import annotations

import sqlite3
import unittest
from pathlib import Path

from hermes_codex_router.session_connect import ConnectCandidate, SessionConnectStore
from hermes_codex_router.state import StateError
from tests import test_delivery_control_preview as fixtures


class ConfirmationTests(unittest.TestCase):
    def setUp(self) -> None:
        fixture = fixtures.DeliveryControlPreviewTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        self.state = fixture.state
        self.db = fixture.db
        self.store = SessionConnectStore(self.state)
        sibling = self.state.get_topic(fixture.job.topic_id)
        self.topic = self.state.observe_topic(
            project_id=sibling.project_id, chat_id=sibling.chat_id, thread_id=88, title="Example"
        )
        self.root = Path("/home/example/project")
        self.reconcile("final_outbox", fixture.outbox.outbox_id)

    def reconcile(self, kind: str, target: str) -> None:
        preview = self.state.preview_delivery_control(kind, target)
        self.state.reconcile_delivery_control(
            kind, target, expected_snapshot=preview.snapshot, accept_unconfirmed_delivery=True
        )

    def select(self) -> str:
        flow = self.store.start_topic(
            owner_user_id=42,
            project_id=self.topic.project_id,
            canonical_root=self.root,
            chat_id=self.topic.chat_id,
            thread_id=self.topic.thread_id,
            model="example-model",
            effort="high",
            source=ConnectCandidate("candidate", "saved-thread", "Private label", 1),
        )
        return flow.workflow_id

    def notice(self, flow: str) -> str:
        rows = self.db.execute(
            "SELECT * FROM session_connect_outbox WHERE workflow_id=?", (flow,)
        ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "notice")
        self.assertEqual(rows[0]["chat_id"], self.topic.chat_id)
        self.assertEqual(rows[0]["thread_id"], self.topic.thread_id)
        text = rows[0]["telegram_html"]
        self.assertIn("/connect", text)
        self.assertNotIn("Private label", text)
        self.assertNotIn(str(self.root), text)
        return text

    def test_sibling_progress_requires_each_disposition_and_fresh_confirmation(self) -> None:
        first = self.fixture.progress()
        second = self.fixture.progress("example-progress-2", "example-item-2")
        for target in (first, second):
            flow = self.select()
            with self.assertRaisesRegex(StateError, "connect_confirmation_stale"):
                self.store.request_activation(99, flow)
            self.assertEqual(self.store.get(flow).stage, "confirming")
            with self.assertRaisesRegex(StateError, "pending_delivery"):
                self.store.request_activation(42, flow)
            self.assertEqual(self.store.get(flow).error_code, "pending_delivery")
            self.assertEqual(self.store.get(flow).stage, "failed")
            self.assertIsNone(self.store.lease_worker("worker"))
            self.assertIsNone(self.state.active_session(self.topic.topic_id))
            self.reconcile("progress_delivery", target)
            with self.assertRaisesRegex(StateError, "connect_confirmation_stale"):
                self.store.request_activation(42, flow)
            self.assertIn("доставк", self.notice(flow))
        new_flow = self.select()
        self.assertEqual(self.store.request_activation(42, new_flow).stage, "activation_requested")
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM provider_progress_deliveries WHERE status='unknown'"
            ).fetchone()[0],
            2,
        )

    def test_expiry_before_worker_poll_or_button_press_has_one_notice(self) -> None:
        for path in ("button", "worker", "owner"):
            with self.subTest(path=path):
                flow = self.select()
                with self.db:
                    self.db.execute(
                        "UPDATE session_connect_workflows SET expires_at=? WHERE workflow_id=?",
                        ("2000-01-01T00:00:00+00:00", flow),
                    )
                if path == "owner":
                    self.assertIsNone(self.store.active_for_owner(42))
                if path == "worker":
                    self.assertIsNone(self.store.lease_worker("worker"))
                with self.assertRaisesRegex(StateError, "connect_confirmation_stale"):
                    self.store.request_activation(42, flow)
                self.assertIsNone(self.store.lease_worker("worker"))
                self.assertEqual(self.store.get(flow).stage, "expired")
                self.assertIn("истекло", self.notice(flow))

    def test_notice_write_failure_leaves_confirmation_unmodified(self) -> None:
        self.fixture.progress()
        flow = self.select()
        self.db.execute(
            """CREATE TRIGGER reject_notice BEFORE INSERT ON session_connect_outbox
               BEGIN SELECT RAISE(ABORT, 'example write failure'); END"""
        )
        with self.assertRaisesRegex(sqlite3.IntegrityError, "example write failure"):
            self.store.request_activation(42, flow)
        self.assertEqual(self.store.get(flow).stage, "confirming")
        self.assertIsNone(self.store.get(flow).error_code)
        self.assertIsNone(self.state.active_session(self.topic.topic_id))
