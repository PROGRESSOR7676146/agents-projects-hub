"""Populated schema-66 upgrade preserves old decisions without extending authority."""

import sqlite3
import unittest
from contextlib import closing
from unittest.mock import patch

from hermes_codex_router import migrations
from tests import test_topic_recovery as fixtures
from tests.schema_fixtures import project_historical_database
from tests.test_topic_delivery_policy_migration import objects, snapshot


class RecoveryCardsUpgradeTests(unittest.TestCase):
    def setUp(self):
        fixture = fixtures.TopicRecoveryTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.park()
        fixture.release()
        self.path = fixture.config.state_path.with_name("before.db")
        project_historical_database(fixture.config.state_path, self.path, 66)
        with closing(sqlite3.connect(self.path)) as db:
            self.before = snapshot(db)
            self.schema = objects(db)

    def test_preserve_every_record_no_inferred_authority_and_verified_backup(self):
        result = migrations.migrate_database(self.path)
        self.assertEqual(
            (result.previous_version, result.current_version),
            (66, migrations.LATEST_SCHEMA_VERSION),
        )
        assert result.backup_path
        self.assertEqual(result.backup_path.stat().st_mode & 0o777, 0o600)
        with closing(sqlite3.connect(result.backup_path)) as backup:
            self.assertEqual(snapshot(backup), self.before)
            self.assertEqual(objects(backup), self.schema)
        with closing(sqlite3.connect(self.path)) as db:
            after = snapshot(db)
            for table in ("telegram_recovery_cards", "decision_card_edits"):
                self.assertEqual(after.pop(table), [])
            self.assertEqual(after, self.before)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertIsNone(migrations.migrate_database(self.path).backup_path)

        with (
            patch.object(migrations, "LATEST_SCHEMA_VERSION", 66),
            self.assertRaisesRegex(Exception, "newer than supported"),
        ):
            migrations.migrate_database(self.path, create_backup=False)

    def test_failed_ddl_rolls_back(self):
        with (
            patch.object(migrations, "MIGRATION_67", migrations.MIGRATION_67 + "\nINVALID;"),
            self.assertRaises(sqlite3.Error),
        ):
            migrations.migrate_database(self.path, create_backup=False)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(snapshot(db), self.before)
            self.assertEqual(objects(db), self.schema)
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 66)
