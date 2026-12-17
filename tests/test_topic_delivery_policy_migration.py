"""Populated schema62 upgrade to the topic delivery policy tables (ADR 0126)."""

from __future__ import annotations

import sqlite3
import unittest
from contextlib import closing
from unittest.mock import patch

from hermes_codex_router import migrations, state_connection
from hermes_codex_router.state import HubState
from tests import test_delivery_control_preview as fixtures
from tests.schema_fixtures import project_historical_database

NEW_OBJECTS = {
    "topic_delivery_policies",
    "topic_delivery_policy_changes",
    "topic_delivery_policy_changes_immutable_update",
    "topic_delivery_policy_changes_immutable_delete",
}


def snapshot(db: sqlite3.Connection) -> dict[str, list[tuple]]:
    """Every row of every table, independent of rowid availability."""
    names = [
        row[0]
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name"
        )
    ]
    return {name: sorted(tuple(r) for r in db.execute(f'SELECT * FROM "{name}"')) for name in names}


def objects(db: sqlite3.Connection) -> list[tuple]:
    return [
        tuple(row) for row in db.execute("SELECT type,name,sql FROM sqlite_master ORDER BY name")
    ]


class TopicDeliveryPolicyMigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = fixtures.DeliveryControlPreviewTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        source = self.fixture.fixture.config.state_path
        self.fixture.state.close()
        self.path = source.with_name("example-historical.db")
        project_historical_database(source, self.path, 62)
        self.enterContext(patch.object(migrations, "LATEST_SCHEMA_VERSION", 63))
        self.enterContext(patch.object(state_connection, "LATEST_SCHEMA_VERSION", 63))

    def test_upgrade_preserves_rows_and_leaves_a_schema62_rollback_backup(self) -> None:
        with closing(sqlite3.connect(self.path)) as old:
            before = snapshot(old)
            old_objects = objects(old)
        result = migrations.migrate_database(self.path)
        self.assertEqual((result.previous_version, result.current_version), (62, 63))
        assert result.backup_path is not None
        self.assertEqual(result.backup_path.stat().st_mode & 0o777, 0o600)
        with closing(sqlite3.connect(result.backup_path)) as backup:
            self.assertEqual(snapshot(backup), before)
            self.assertEqual(objects(backup), old_objects)
            self.assertEqual(backup.execute("PRAGMA user_version").fetchone()[0], 62)
            self.assertEqual(backup.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        with closing(sqlite3.connect(self.path)) as upgraded:
            after = snapshot(upgraded)
            self.assertEqual({k: v for k, v in after.items() if k not in NEW_OBJECTS}, before)
            self.assertEqual(
                [after[name] for name in sorted(NEW_OBJECTS & set(after))],
                [[] for _ in NEW_OBJECTS & set(after)],
            )
            changed = {obj[1] for obj in objects(upgraded)} - {obj[1] for obj in old_objects}
            self.assertEqual(changed, NEW_OBJECTS)
            for obj in old_objects:
                self.assertIn(obj, objects(upgraded))
            self.assertEqual(
                upgraded.execute("SELECT COUNT(*) FROM topic_delivery_policies").fetchone()[0], 0
            )
            self.assertEqual(upgraded.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(upgraded.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertIsNone(migrations.migrate_database(self.path).backup_path)

    def test_upgraded_database_defaults_off_and_keeps_the_change_log_immutable(self) -> None:
        migrations.migrate_database(self.path)
        with closing(HubState.open_existing(self.path, codex_permission_profile=None)) as state:
            topic_id = int(state._connection.execute("SELECT topic_id FROM topics").fetchone()[0])
            self.assertIsNone(state.topic_delivery_policy(topic_id))
            enabled = state.set_topic_delivery_policy(topic_id, enabled=True)
            assert enabled is not None
            self.assertTrue(enabled.enabled)
            disabled = state.set_topic_delivery_policy(topic_id, enabled=False)
            assert disabled is not None
            self.assertFalse(disabled.enabled)
            log = state._connection.execute(
                "SELECT enabled FROM topic_delivery_policy_changes ORDER BY change_id"
            ).fetchall()
            self.assertEqual([row[0] for row in log], [1, 0])
            with self.assertRaises(sqlite3.IntegrityError), state._connection:
                state._connection.execute("UPDATE topic_delivery_policy_changes SET enabled=1")
            with self.assertRaises(sqlite3.IntegrityError), state._connection:
                state._connection.execute("DELETE FROM topic_delivery_policy_changes")

    def test_ddl_fault_preserves_every_row_object_and_version(self) -> None:
        with closing(sqlite3.connect(self.path)) as old:
            before = snapshot(old)
            old_objects = objects(old)
        with (
            patch.object(
                migrations, "MIGRATION_63", migrations.MIGRATION_63 + "\nINVALID EXAMPLE SQL;"
            ),
            self.assertRaises(sqlite3.Error),
        ):
            migrations.migrate_database(self.path, create_backup=False)
        with closing(sqlite3.connect(self.path)) as old:
            self.assertEqual(snapshot(old), before)
            self.assertEqual(objects(old), old_objects)
            self.assertEqual(old.execute("PRAGMA user_version").fetchone()[0], 62)

    def test_upgraded_and_fresh_schema_have_identical_objects(self) -> None:
        migrations.migrate_database(self.path)
        fresh = self.path.parent / "example-fresh.db"
        with closing(HubState.open(fresh, codex_permission_profile=None)) as state:
            new_objects = objects(state._connection)
        with closing(sqlite3.connect(self.path)) as upgraded:
            self.assertEqual(objects(upgraded), new_objects)

    def test_schema62_binary_refuses_a_schema63_database(self) -> None:
        migrations.migrate_database(self.path)
        with (
            patch.object(migrations, "LATEST_SCHEMA_VERSION", 62),
            self.assertRaisesRegex(Exception, "newer than supported"),
        ):
            migrations.migrate_database(self.path, create_backup=False)


if __name__ == "__main__":
    unittest.main()
