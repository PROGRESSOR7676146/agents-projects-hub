import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from hermes_codex_router import migrations
from hermes_codex_router.private_turn_widget_state import PrivateWidgetStore
from hermes_codex_router.state import HubState


class PrivateTurnWidgetStateTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "state.db"
        self.state = HubState.open(self.path, codex_permission_profile=None)
        self.addCleanup(self.state.close)
        self.store = PrivateWidgetStore(self.state)
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def select(self, project="example-a", bot=10):
        self.store.select(1, project, -1001234567890, bot_id=bot, now=self.now)

    def data(self, status, stamp=""):
        return json.dumps({"project": "example", "status": status, "detail": "", "time": stamp})

    def claim(self, kind, status="active", stamp=""):
        data = self.data(status, stamp)
        (candidate,) = self.store.due(self.now)
        operation = self.store.begin(candidate, data, self.now)
        assert operation is not None
        self.assertEqual(operation.kind, kind)
        return operation

    def test_create_pin_edit_caption_and_unchanged(self):
        self.select()
        create = self.claim("create")
        self.assertEqual(self.store.due(self.now), ())
        self.assertTrue(self.store.confirm(create, 40, self.now))
        pin = self.claim("pin")
        self.assertEqual(pin.message_id, 40)
        self.store.confirm(pin, 40, self.now)
        self.now += timedelta(seconds=20)
        edit = self.claim("edit", "updated")
        self.store.confirm(edit, 40, self.now)
        caption = self.claim("caption", "updated")
        self.store.confirm(caption, 40, self.now)
        self.now += timedelta(seconds=20)
        (unchanged,) = self.store.due(self.now)
        self.assertIsNone(self.store.begin(unchanged, self.data("updated"), self.now))
        self.assertEqual(unchanged.unchanged_data, self.data("updated"))

    def test_frequently_changing_activity_cannot_starve_pin_or_caption(self):
        self.select()
        self.store.confirm(self.claim("create", "event 1"), 40, self.now)
        self.store.confirm(self.claim("pin", "event 2"), 40, self.now)
        self.store.confirm(self.claim("edit", "event 3"), 40, self.now)
        caption = self.claim("caption", "event 4")
        self.assertEqual(caption.data, self.data("event 3"))
        self.store.confirm(caption, 40, self.now)
        self.assertEqual(self.claim("edit", "event 5").data, self.data("event 5"))

    def test_confirmation_requires_valid_exact_id(self):
        self.select()
        op = self.claim("create")
        for invalid in (False, True, 0, -2):
            with self.assertRaises(ValueError):
                self.store.confirm(op, invalid, self.now)
        self.store.confirm(op, 40, self.now)
        pin = self.claim("pin")
        with self.assertRaises(ValueError):
            self.store.confirm(pin, 41, self.now)

    def test_switch_during_create_reuses_returned_message_edits_before_pin(self):
        self.select()
        create = self.claim("create", "first")
        self.select("example-b")
        self.assertEqual(self.store.due(self.now), ())
        self.store.confirm(create, 44, self.now)
        edit = self.claim("edit", "second")
        self.assertEqual((edit.project_id, edit.message_id), ("example-b", 44))
        self.store.confirm(edit, 44, self.now)
        caption = self.claim("caption", "second")
        self.store.confirm(caption, 44, self.now)
        self.claim("pin", "second")

    def test_disable_during_create_and_changed_bot_fences_old_receipt(self):
        self.select()
        op = self.claim("create")
        self.store.disable(1)
        self.store.confirm(op, 44, self.now)
        self.assertEqual(self.store.due(self.now), ())
        self.select(bot=11)
        replacement = self.claim("create")
        self.assertEqual(replacement.bot_id, 11)
        self.assertIsNone(replacement.message_id)
        self.select(bot=12)
        self.store.confirm(replacement, 42, self.now)
        self.assertIsNone(self.claim("create").message_id)

    def test_rejection_reports_a_stop_only_for_the_card_it_targeted(self):
        self.select()
        stale = self.claim("create")
        self.select(bot=11)
        # The stale operation settles, but the replacement card keeps going.
        self.assertFalse(self.store.fail(stale, "api_400", self.now))
        current = self.claim("create")
        self.assertEqual(current.bot_id, 11)
        self.assertTrue(self.store.fail(current, "api_400", self.now))
        self.assertEqual(self.store.due(self.now), ())

    def test_stale_selection_cannot_send_or_stop_new_selection(self):
        self.select()
        (old,) = self.store.due(self.now)
        self.select("example-b")
        self.store.stop(old, "revoked", self.now)
        self.assertIsNone(self.store.begin(old, "old", self.now))
        self.assertEqual(self.claim("create").project_id, "example-b")

    def test_expired_claim_is_not_replayed_after_restart(self):
        self.select()
        old = self.claim("create")
        self.now += timedelta(minutes=5)
        with closing(HubState.open(self.path, codex_permission_profile=None)) as restarted:
            store = PrivateWidgetStore(restarted)
            self.assertEqual(store.due(self.now), ())
            self.assertFalse(store.confirm(old, 40, self.now))
            self.assertEqual(store.due(self.now), ())
        self.select()
        self.claim("create")

    def test_disabled_card_with_failed_inflight_pin_is_never_reused(self):
        for owner, reason in enumerate(("send_unknown", "expired", "api_400"), 1):
            with self.subTest(reason=reason):
                self.store.select(owner, "example-a", -1001234567890, bot_id=10, now=self.now)
                (candidate,) = self.store.due(self.now)
                data = self.data("active")
                create = self.store.begin(candidate, data, self.now)
                assert create is not None
                self.store.confirm(create, 40, self.now)
                (candidate,) = self.store.due(self.now)
                pin = self.store.begin(candidate, data, self.now)
                assert pin is not None
                self.assertEqual(pin.kind, "pin")
                self.store.disable(owner)
                if reason == "expired":
                    self.now += timedelta(minutes=5)
                else:
                    self.store.fail(pin, reason, self.now)
                self.assertEqual(self.store.due(self.now), ())
                self.store.select(owner, "example-a", -1001234567890, bot_id=10, now=self.now)
                (candidate,) = self.store.due(self.now)
                replacement = self.store.begin(candidate, data, self.now)
                assert replacement is not None
                self.assertEqual((replacement.kind, replacement.message_id), ("create", None))
                self.store.fail(replacement, "send_unknown", self.now)

    def test_time_only_edit_does_not_schedule_caption(self):
        self.select()
        self.store.confirm(self.claim("create"), 40, self.now)
        self.store.confirm(self.claim("pin"), 40, self.now)
        self.store.confirm(self.claim("edit", stamp="18:01"), 40, self.now)
        (candidate,) = self.store.due(self.now)
        self.assertIsNone(self.store.begin(candidate, self.data("active", "18:01"), self.now))

    def test_429_survives_switch_and_blocks_other_ui(self):
        self.select()
        op = self.claim("create")
        self.select("example-b")
        self.store.fail(op, "api_429", self.now, retry_after=30)
        self.assertEqual(self.store.due(self.now), ())
        self.now += timedelta(seconds=31)
        self.claim("create")

    def test_migration_from_61_makes_backup_with_no_widget_state(self):
        path = self.path.with_name("old.db")
        with patch.object(migrations, "LATEST_SCHEMA_VERSION", 61):
            migrations.migrate_database(path)
        result = migrations.migrate_database(path)
        self.assertEqual(result.previous_version, 61)
        assert result.backup_path is not None
        connection = sqlite3.connect(result.backup_path)
        self.addCleanup(connection.close)
        self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 61)
        self.assertFalse(
            connection.execute(
                "SELECT 1 FROM sqlite_master WHERE name='private_turn_widgets'"
            ).fetchall()
        )
