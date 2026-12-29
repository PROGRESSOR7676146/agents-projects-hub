"""Qualification for the restricted return runtime, including records written by its peer."""

from __future__ import annotations

import unittest
from datetime import timedelta
from unittest.mock import patch

from hermes_codex_router import artifact_capabilities as flags
from hermes_codex_router.personal_chats import PERSONAL_BASE
from tests import test_claude_correction_state as corrections
from tests import test_topic_panel_lifecycle as panels
from tests import test_topic_recovery as recovery


class RollbackReaderTests(unittest.TestCase):
    def test_preserve_personal_panels_without_claiming_group_capacity(self):
        t = panels.TopicPanelLifecycleTests()
        t.setUp()
        self.addCleanup(t.doCleanups)
        for i in range(22):
            topic = t.state.observe_topic(
                project_id="example-project",
                chat_id=PERSONAL_BASE + 3,
                thread_id=i + 40,
                title="Example",
                execution_root=t.topic_root,
            )
            t.store.open(topic, now=t.now - timedelta(seconds=30))
        t.store.open(t.topic, now=t.now)
        before = t.db.total_changes
        self.assertEqual([p.topic_id for p in t.store.due(now=t.now, limit=1)], [t.topic.topic_id])
        self.assertEqual(t.db.total_changes, before)

    def test_do_not_create_new_multi_action_cards_or_authorize_cleanup(self):
        self.assertFalse(flags.EXPLICIT_ARTIFACT_LOSS_DECLARATION)
        self.assertFalse(flags.RECEIPT_BOUND_ARTIFACT_CLEANUP)
        t = recovery.TopicRecoveryTests()
        t.setUp()
        self.addCleanup(t.doCleanups)
        t.park()
        self.assertEqual(
            t.db.execute("SELECT COUNT(*) FROM telegram_recovery_cards").fetchone()[0], 0
        )
        self.assertEqual(t.db.execute("SELECT COUNT(*) FROM decision_card_edits").fetchone()[0], 0)

    def test_read_all_previously_accepted_corrections_but_admit_only_one(self):
        t = corrections.ClaudeCorrectionStateTests()
        t.setUp()
        self.addCleanup(t.doCleanups)
        tail = t.fixture.enqueue(3)
        frame = t.claim()
        assert frame
        with t.state._immediate_transaction():
            t.store.receipt(t.parent_id, t.token, t.initial.uuid, 1)
            t.store.receipt(t.parent_id, t.token, frame.uuid, 1)
        self.assertIsNone(t.claim())
        self.assertEqual(t.state.get_provider_job(tail).attempt_count, 0)
        with patch("hermes_codex_router.claude_correction_state.MAX_CORRECTIONS", 8):
            saved = t.claim()
            assert saved
        self.assertEqual(len(t.store.children(t.parent_id)), 2)
        t.state.cancel_active_provider_job(t.parent_id, t.token, complete_stops=True)
        for job in (t.parent_id, t.child_id, tail):
            self.assertEqual(t.state.get_provider_job(job).status, "cancelled")
            self.assertEqual(t.state.get_provider_job(job).attempt_count, 1)
