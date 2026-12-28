"""Recovered cards share the original delivery identity, even across migration."""

import sqlite3
import threading
import unittest
from contextlib import closing
from unittest.mock import patch

from hermes_codex_router import migrations
from hermes_codex_router.decision_cards import deliver_card
from hermes_codex_router.state import HubState, StateError
from tests import test_uncertain_decision as fixtures
from tests.schema_fixtures import project_historical_database
from tests.test_topic_delivery_policy_migration import objects, snapshot


class CardUpgradeTests(unittest.TestCase):
    def setUp(self):
        self.f = f = fixtures.CallbackHandlerTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.enterContext(fixtures.enabled())
        self.job = f.uncertain(90, follower=91)
        self.binding = f.deliver_prompt(self.job.job_id)
        f.state.materialize_held_provider_jobs()
        notice = f.state.lease_root_blocker_notice("fictional")
        assert notice
        f.state.complete_root_blocker_notice(notice, 901)

    def test_discover_prior_cards_no_inferred_press_or_repeat(self):
        self.f.state.resolve_indeterminate_job(self.job.job_id, "acknowledged")
        path = self.f.state_path.with_name("previous.db")
        project_historical_database(self.f.state_path, path, 68)
        with closing(sqlite3.connect(path)) as old:
            before, schema = snapshot(old), objects(old)
        with patch.object(migrations, "MIGRATION_69", migrations.MIGRATION_69 + "\nINVALID;"):
            with self.assertRaises(sqlite3.Error):
                migrations.migrate_database(path, create_backup=False)
        with closing(sqlite3.connect(path)) as old:
            self.assertEqual(objects(old), schema)
            self.assertEqual(snapshot(old), before)
        result = migrations.migrate_database(path)
        assert result.backup_path
        self.assertEqual(result.backup_path.stat().st_mode & 0o777, 0o600)
        with closing(sqlite3.connect(result.backup_path)) as backup:
            self.assertEqual(snapshot(backup), before)
            self.assertEqual(objects(backup), schema)
        with closing(sqlite3.connect(path)) as migrated:
            after = snapshot(migrated)
            self.assertEqual(len(after.pop("decision_card_edits")), 2)
            self.assertEqual(after, before)
            self.assertEqual(migrated.execute("PRAGMA foreign_key_check").fetchall(), [])
        state = HubState.open(path, codex_permission_profile=None)
        self.addCleanup(state.close)
        bot = fixtures.FakeTelegram()
        for _ in range(2):
            self.assertTrue(deliver_card(state, bot))
        self.assertFalse(deliver_card(state, bot))
        views = {args["message_id"]: args["text"] for _, args in bot.calls}
        self.assertIn("локально", views[900])
        self.assertIn("подтвердить", views[901])
        self.assertEqual(
            state._connection.execute(
                "SELECT COUNT(*) FROM provider_job_owner_decisions"
            ).fetchone()[0],
            0,
        )
        self.assertIsNone(state.lease_provider_job("claude", "example"))

    def test_local_and_button_race_converges_to_one_decision(self):
        ready = threading.Barrier(2, timeout=5)
        errors = []

        def close_local():
            try:
                with closing(
                    HubState.open(self.f.state_path, codex_permission_profile=None)
                ) as peer:
                    ready.wait()
                    peer.resolve_indeterminate_job(self.job.job_id, "acknowledged")
            except Exception as exc:
                errors.append(exc)

        local = threading.Thread(target=close_local)
        local.start()
        ready.wait()
        try:
            self.f.decide("continue", self.binding)
        except StateError as error:
            self.assertIn("другим способом", str(error))
        local.join(timeout=10)
        self.assertFalse(local.is_alive())
        self.assertEqual(errors, [])
        service = self.f.service()
        self.f.press(service, "ud:c:" + self.binding)
        self.f.press(service, "ud:x:" + self.binding)
        db = self.f.state._connection
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM provider_job_resolutions").fetchone()[0], 1
        )
        decisions = db.execute("SELECT COUNT(*) FROM provider_job_owner_decisions").fetchone()[0]
        self.assertIn(decisions, (0, 1))
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM provider_job_continuations").fetchone()[0], decisions
        )
        self.assertEqual(len(service.telegram.calls), 1)
        self.assertIn("очереди" if decisions else "локально", service.telegram.calls[0][1]["text"])
