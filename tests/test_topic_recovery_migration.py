"""Populated upgrade and rollback boundaries for topic recovery."""

import sqlite3
import unittest
from contextlib import closing
from unittest.mock import patch

from hermes_codex_router import migrations
from tests import test_topic_recovery as recovery
from tests.schema_fixtures import project_historical_database
from tests.test_topic_delivery_policy_migration import objects, snapshot


class TopicRecoveryMigrationTests(unittest.TestCase):
    def setUp(self):
        fixture = recovery.TopicRecoveryTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.park()
        fixture.release()
        self.enterContext(patch.object(migrations, "LATEST_SCHEMA_VERSION", 64))
        self.path = fixture.config.state_path.with_name("historical.db")
        project_historical_database(fixture.config.state_path, self.path, 63)
        with closing(sqlite3.connect(self.path)) as db:
            self.before = snapshot(db)
            self.objects = objects(db)

    def test_upgrade_preserves_parked_delivery_evidence_and_creates_no_permission(self):
        result = migrations.migrate_database(self.path)
        self.assertEqual((result.previous_version, result.current_version), (63, 64))
        assert result.backup_path is not None
        self.assertEqual(result.backup_path.stat().st_mode & 0o777, 0o600)
        with closing(sqlite3.connect(result.backup_path)) as backup:
            self.assertEqual(snapshot(backup), self.before)
            self.assertEqual(objects(backup), self.objects)
        fresh = self.path.with_name("fresh.db")
        migrations.migrate_database(fresh)
        with closing(sqlite3.connect(self.path)) as db, closing(sqlite3.connect(fresh)) as new:
            after = snapshot(db)
            for name in (
                "telegram_topic_recoveries",
                "telegram_recovery_attempts",
                "telegram_recovery_outcomes",
            ):
                self.assertEqual(after.pop(name), [])
            self.assertEqual(after, self.before)
            self.assertEqual(objects(db), objects(new))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        with (
            patch.object(migrations, "LATEST_SCHEMA_VERSION", 63),
            self.assertRaisesRegex(Exception, "newer than supported"),
        ):
            migrations.migrate_database(self.path, create_backup=False)

    def test_migration_failure_rolls_back_all_tables_and_guards(self):
        with (
            patch.object(
                migrations, "MIGRATION_64", migrations.MIGRATION_64 + "\nINVALID EXAMPLE;"
            ),
            self.assertRaises(sqlite3.Error),
        ):
            migrations.migrate_database(self.path, create_backup=False)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(snapshot(db), self.before)
            self.assertEqual(objects(db), self.objects)
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 63)
