from __future__ import annotations

import sqlite3
import unittest
from unittest.mock import patch

from hermes_codex_router import migrations
from tests import test_preacceptance_migration as fixtures


class ClaudeCorrectionMigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        fixture = fixtures.PreacceptanceMigrationTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.path = fixture.path
        self.snapshot = fixture.snapshot
        with patch.object(migrations, "LATEST_SCHEMA_VERSION", 54):
            migrations.migrate_database(self.path, create_backup=False)

    def test_additive_upgrade_and_consistent_private_backup(self) -> None:
        with sqlite3.connect(self.path) as old:
            before = self.snapshot(old)
        with patch.object(migrations, "LATEST_SCHEMA_VERSION", 55):
            result = migrations.migrate_database(self.path)
        self.assertEqual((result.previous_version, result.current_version), (54, 55))
        assert result.backup_path
        self.assertEqual(result.backup_path.stat().st_mode & 0o777, 0o600)
        with sqlite3.connect(result.backup_path) as backup:
            self.assertEqual(self.snapshot(backup), before)
            self.assertEqual(backup.execute("PRAGMA user_version").fetchone()[0], 54)
        with sqlite3.connect(self.path) as current:
            after = self.snapshot(current)
            self.assertEqual(
                set(after) - set(before), {"claude_input_runs", "claude_input_children"}
            )
            for table, rows in before.items():
                self.assertEqual(after[table], rows, table)
            self.assertEqual(current.execute("PRAGMA foreign_key_check").fetchall(), [])
        with patch.object(migrations, "LATEST_SCHEMA_VERSION", 55):
            self.assertIsNone(migrations.migrate_database(self.path).backup_path)

    def test_failure_keeps_old_rows_and_schema(self) -> None:
        with sqlite3.connect(self.path) as old:
            before = self.snapshot(old)
        with patch.object(
            migrations, "MIGRATION_55", migrations.MIGRATION_55 + "\nINVALID EXAMPLE SQL;"
        ):
            with self.assertRaises(sqlite3.Error):
                migrations.migrate_database(self.path, create_backup=False)
        with sqlite3.connect(self.path) as current:
            self.assertEqual(self.snapshot(current), before)
            self.assertEqual(current.execute("PRAGMA user_version").fetchone()[0], 54)


class SerialCorrectionMigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        from tests import test_claude_correction_state as state_fixtures
        from tests.schema_fixtures import project_historical_database
        from tests.test_topic_delivery_policy_migration import objects, snapshot

        fixture = state_fixtures.ClaudeCorrectionStateTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        frame = fixture.claim()
        assert frame
        with fixture.state._immediate_transaction():
            fixture.store.receipt(fixture.parent_id, fixture.token, fixture.initial.uuid, 1)
            fixture.store.receipt(fixture.parent_id, fixture.token, frame.uuid, 1)
        self.path = fixture.fixture.path.with_name("previous.db")
        project_historical_database(fixture.fixture.path, self.path, 67)
        self.snapshot, self.objects = snapshot, objects
        with sqlite3.connect(self.path) as db:
            self.before = snapshot(db)
            self.schema = objects(db)

    @patch.object(migrations, "LATEST_SCHEMA_VERSION", 68)
    def test_preserve_existing_receipt_and_verified_backup(self) -> None:
        migration = migrations.migrate_database(self.path)
        self.assertEqual((migration.previous_version, migration.current_version), (67, 68))
        assert migration.backup_path
        self.assertEqual(migration.backup_path.stat().st_mode & 0o777, 0o600)
        with sqlite3.connect(migration.backup_path) as backup:
            self.assertEqual(self.snapshot(backup), self.before)
            self.assertEqual(self.objects(backup), self.schema)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(self.snapshot(db), self.before)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE claude_input_children SET receipt_terminal=2")
        self.assertIsNone(migrations.migrate_database(self.path).backup_path)
        with (
            patch.object(migrations, "LATEST_SCHEMA_VERSION", 67),
            self.assertRaisesRegex(Exception, "newer than supported"),
        ):
            migrations.migrate_database(self.path, create_backup=False)

    def test_failed_rebuild_preserves_single_child_ledger_and_guards(self) -> None:
        with (
            patch.object(migrations, "MIGRATION_68", migrations.MIGRATION_68 + "\nINVALID;"),
            self.assertRaises(sqlite3.Error),
        ):
            migrations.migrate_database(self.path, create_backup=False)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(self.snapshot(db), self.before)
            self.assertEqual(self.objects(db), self.schema)
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 67)


if __name__ == "__main__":
    unittest.main()
