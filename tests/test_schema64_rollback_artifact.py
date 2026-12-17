"""A rollback reads the recovery journal without becoming a second sender."""

import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

from hermes_codex_router import migrations
from hermes_codex_router.delivery_control_predicates import final_control_reconciled
from hermes_codex_router.delivery_hold_predicates import outbox_delivery_hold_released
from hermes_codex_router.state import HubState
from tests import test_outbox_sender as fixtures
from tests.schema_fixtures import project_historical_database
from tests.test_topic_delivery_policy_migration import snapshot

TABLES = {"telegram_topic_recoveries", "telegram_recovery_attempts", "telegram_recovery_outcomes"}


class Schema64RollbackTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.TelegramOutboxSenderTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.path = self.fixture.config.state_path
        self.job = self.fixture.ready_outbox("opencode", 111, telegram_html="x" * 5500)
        self.now = datetime.now(timezone.utc) + timedelta(seconds=5)
        bot = Mock()
        bot.send_html.side_effect = TimeoutError()
        sender = self.fixture.sender(opencode=bot, antigravity=Mock())
        try:
            self.assertTrue(sender._deliver_one("opencode", now=self.now))
            self.assertEqual(bot.send_html.call_count, 1)
        finally:
            sender.close()
        self.reopen()
        self.outbox = self.state.get_telegram_outbox_for_job(self.job)
        self.assertEqual(self.outbox.status, "unknown")
        self.source = self.db.execute("SELECT attempt_id FROM telegram_send_attempts").fetchone()[0]

    def reopen(self):
        self.state = HubState.open(self.path, codex_permission_profile=None)
        self.addCleanup(self.state.close)
        self.db = self.state._connection

    def prepare(self):
        return self.state.delivery.prepare_delivery_wait_notices(
            self.state.task_notices, sender_agent_ids=("opencode",), now=self.now
        )

    def seed(self, complete):
        self.assertEqual(self.prepare(), 1)
        with self.db:
            self.db.execute(
                "UPDATE task_lifecycle_notices SET event_key=?,status='delivered',"
                "telegram_message_id=901 WHERE kind='delivery_wait' AND job_id=?",
                ("delivery-repair:" + self.outbox.outbox_id, self.job),
            )
            self.db.execute(
                """INSERT INTO telegram_topic_recoveries
                (source,outbox_id,job_id,result_id,project_id,scope,topic_id,session_id,
                 generation,agent,chat_id,thread_id,notice_id,bot,owners,token,expires,
                 snapshot,first_part,last_part,next_part,due,state,edit_due,actor,authorized_at)
                SELECT ?,o.outbox_id,j.job_id,r.result_id,t.project_id,t.execution_scope,
                 t.topic_id,j.session_id,j.session_generation,j.agent_id,o.chat_id,o.thread_id,
                 n.notice_id,700,'[]','example','later',?,1,2,?,'now',?,'now',123,'now'
                FROM telegram_outbox o JOIN provider_jobs j USING(job_id)
                JOIN topics t ON t.topic_id=j.topic_id JOIN provider_job_results r USING(job_id)
                JOIN task_lifecycle_notices n ON n.job_id=j.job_id AND n.kind='delivery_wait'
                WHERE j.job_id=?""",
                (
                    self.source,
                    "a" * 64,
                    3 if complete else 1,
                    "complete" if complete else "unknown",
                    self.job,
                ),
            )
            for part in range(1, 3 if complete else 2):
                self.db.execute(
                    "INSERT INTO telegram_recovery_attempts VALUES(?,?,?,'opencode',?,?,'now')",
                    (str(part), self.source, part, "copy" if part == 1 else "tail", "b" * 64),
                )
                if complete:
                    self.db.execute(
                        "INSERT INTO telegram_recovery_outcomes VALUES(?,'delivered',?,'now')",
                        (str(part), 800 + part),
                    )

    def test_backup_precedes_migration_and_no_authority_is_created(self):
        old = self.path.with_name("historical.db")
        project_historical_database(self.path, old, 63)
        with closing(sqlite3.connect(old)) as db:
            before = snapshot(db)
        result = migrations.migrate_database(old)
        self.assertEqual((result.previous_version, result.current_version), (63, 64))
        assert result.backup_path is not None
        with closing(sqlite3.connect(result.backup_path)) as backup:
            self.assertEqual(snapshot(backup), before)
        with closing(sqlite3.connect(old)) as db:
            self.assertEqual(snapshot(db), before | {table: [] for table in TABLES})
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def check_fence(self, complete):
        self.seed(complete)
        original = snapshot(self.db)
        self.state.close()
        self.reopen()
        self.assertFalse(hasattr(self.state.delivery, "recovery"))
        self.state.delivery.mark_outbox_delivered(
            self.outbox.outbox_id, self.source, part_index=1, telegram_message_id=777, now=self.now
        )
        self.assertEqual(self.state.get_telegram_outbox_for_job(self.job).status, "unknown")
        self.assertIsNone(self.state.lease_telegram_outbox("opencode", "restart", now=self.now))
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM telegram_send_receipts").fetchone()[0], 1
        )
        releases = self.db.execute(
            f"SELECT {final_control_reconciled('o')},{outbox_delivery_hold_released('o')} "
            "FROM telegram_outbox o WHERE o.outbox_id=?",
            (self.outbox.outbox_id,),
        ).fetchone()
        self.assertEqual(tuple(releases), (complete, complete))
        self.state.set_topic_delivery_policy(
            self.state.get_provider_job(self.job).topic_id, enabled=True
        )
        self.assertEqual(self.prepare(), 0)
        after = snapshot(self.db)
        for table in TABLES:
            self.assertEqual(original[table], after[table])
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute("DELETE FROM telegram_recovery_attempts")

    def test_ambiguous_copy_remains_blocking(self):
        self.check_fence(False)

    def test_completed_recovery_ignores_late_original_without_reblocking(self):
        self.check_fence(True)
