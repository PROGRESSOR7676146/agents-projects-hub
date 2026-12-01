"""The schema-62 rollback artifact opens widget state without the widget."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from hermes_codex_router import artifact_capabilities, migrations
from hermes_codex_router.schema_compatibility import TARGET_SCHEMA_VERSION
from hermes_codex_router.state import HubState

WIDGET_ROW = (1, 10, "example-a", -1001234567890, 2, 77, 1, '{"status":"active"}', "d", None, "t")
OPERATION_ROW = ("tok", 1, 10, 2, "example-a", -1001234567890, "pin", 77, "x", "s", "e", "sending")


def _rows(path: Path) -> tuple[list[tuple], list[tuple]]:
    with closing(sqlite3.connect(path)) as connection:
        widgets = connection.execute("SELECT * FROM private_turn_widgets").fetchall()
        operations = connection.execute(
            "SELECT * FROM private_widget_operations ORDER BY token"
        ).fetchall()
    return widgets, operations


class Schema62RollbackArtifactTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "state.db"

    def test_target_is_62_and_new_declarations_and_cleanup_are_off(self) -> None:
        self.assertEqual(TARGET_SCHEMA_VERSION, 62)
        self.assertIs(artifact_capabilities.EXPLICIT_ARTIFACT_LOSS_DECLARATION, False)
        self.assertIs(artifact_capabilities.RECEIPT_BOUND_ARTIFACT_CLEANUP, False)
        self.assertIs(artifact_capabilities.AGENT_MAIL, True)

    def test_migration_from_61_adds_empty_widget_tables_and_backs_up_61(self) -> None:
        with patch.object(migrations, "LATEST_SCHEMA_VERSION", 61):
            migrations.migrate_database(self.path)
        result = migrations.migrate_database(self.path)
        self.assertEqual((result.previous_version, result.current_version), (61, 62))
        assert result.backup_path is not None
        with closing(sqlite3.connect(result.backup_path)) as backup:
            self.assertEqual(backup.execute("PRAGMA user_version").fetchone()[0], 61)
            self.assertFalse(
                backup.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='private_turn_widgets'"
                ).fetchall()
            )
        self.assertEqual(_rows(self.path), ([], []))

    def test_existing_widget_state_survives_open_and_restart_unchanged(self) -> None:
        migrations.migrate_database(self.path)
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute(
                "INSERT INTO private_turn_widgets VALUES (?,?,?,?,?,?,?,?,?,?,?)", WIDGET_ROW
            )
            connection.execute(
                "INSERT INTO private_widget_operations"
                "(token,owner_id,bot_id,generation,project_id,chat_id,kind,target,digest,"
                "started_at,expires_at,state) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                OPERATION_ROW,
            )
        before = _rows(self.path)
        for _ in range(2):
            state = HubState.open(self.path, codex_permission_profile=None)
            self.assertEqual(state.schema_version, 62)
            state.close()
        self.assertEqual(_rows(self.path), before)
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])


if __name__ == "__main__":
    unittest.main()
