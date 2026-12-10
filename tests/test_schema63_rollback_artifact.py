"""The schema-63 rollback artifact opens delivery-policy state without the policy."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from hermes_codex_router import artifact_capabilities, migrations
from hermes_codex_router.schema_compatibility import TARGET_SCHEMA_VERSION
from hermes_codex_router.state import HubState


def _rows(path: Path) -> tuple[list[tuple], list[tuple]]:
    with closing(sqlite3.connect(path)) as connection:
        policies = connection.execute(
            "SELECT * FROM topic_delivery_policies ORDER BY topic_id"
        ).fetchall()
        changes = connection.execute(
            "SELECT * FROM topic_delivery_policy_changes ORDER BY change_id"
        ).fetchall()
    return policies, changes


class Schema63RollbackArtifactTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "state.db"

    def test_target_is_63_and_new_declarations_and_cleanup_are_off(self) -> None:
        self.assertEqual(TARGET_SCHEMA_VERSION, 63)
        self.assertIs(artifact_capabilities.EXPLICIT_ARTIFACT_LOSS_DECLARATION, False)
        self.assertIs(artifact_capabilities.RECEIPT_BOUND_ARTIFACT_CLEANUP, False)
        self.assertIs(artifact_capabilities.AGENT_MAIL, True)

    def test_migration_from_62_adds_empty_policy_tables_and_backs_up_62(self) -> None:
        with patch.object(migrations, "LATEST_SCHEMA_VERSION", 62):
            migrations.migrate_database(self.path)
        result = migrations.migrate_database(self.path)
        self.assertEqual((result.previous_version, result.current_version), (62, 63))
        assert result.backup_path is not None
        with closing(sqlite3.connect(result.backup_path)) as backup:
            self.assertEqual(backup.execute("PRAGMA user_version").fetchone()[0], 62)
            self.assertFalse(
                backup.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='topic_delivery_policies'"
                ).fetchall()
            )
        self.assertEqual(_rows(self.path), ([], []))

    def test_existing_policy_state_survives_open_and_restart_unchanged(self) -> None:
        migrations.migrate_database(self.path)
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute(
                "INSERT INTO topics(topic_id,project_id,chat_id,thread_id,title,created_at,"
                "updated_at) VALUES (1,'example-a',-1001234567890,2,'t','t','t')"
            )
            connection.execute(
                "INSERT INTO topic_delivery_policies VALUES (1,1,"
                "'continue_past_unknown_final','local_owner_cli','2026-12-10T00:00:00Z')"
            )
            connection.execute(
                "INSERT INTO topic_delivery_policy_changes(topic_id,enabled,authority,changed_at)"
                " VALUES (1,1,'local_owner_cli','2026-12-10T00:00:00Z')"
            )
        before = _rows(self.path)
        self.assertEqual(len(before[0]), 1)
        for _ in range(2):
            state = HubState.open(self.path, codex_permission_profile=None)
            self.assertEqual(state.schema_version, 63)
            state.close()
        self.assertEqual(_rows(self.path), before)
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
            with self.assertRaises(sqlite3.IntegrityError), connection:
                connection.execute("DELETE FROM topic_delivery_policy_changes")


if __name__ == "__main__":
    unittest.main()
