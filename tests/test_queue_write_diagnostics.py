from __future__ import annotations

import sqlite3
import unittest
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any, cast
from unittest.mock import patch

from hermes_codex_router import diagnostic_log
from hermes_codex_router.state import HubState
from tests import test_provider_job_queue as queue_fixtures


class QueueWriteDiagnosticsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = queue_fixtures.ProviderJobQueueTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.worker = HubState.open_existing(
            self.fixture.path, codex_permission_profile=None, contention_timeout_seconds=0.01
        )
        self.addCleanup(self.worker.close)
        diagnostic_log.reset_repeat_state()
        self.addCleanup(diagnostic_log.reset_repeat_state)
        self.now = datetime.now(timezone.utc)

    def poll(self):
        return self.worker.lease_provider_job(
            "codex", "codex-worker", scheduler_agents=("codex",), now=self.now
        )

    def test_busy_writer_distinguishes_refresh_lease_and_recovery_without_retry(self) -> None:
        blocker = self.fixture.state._connection

        def blocked(operation: str, call: Callable[[], object]) -> None:
            with blocker:
                blocker.execute("BEGIN IMMEDIATE")
                statements: list[str] = []
                self.worker._connection.set_trace_callback(statements.append)
                try:
                    with self.assertLogs(diagnostic_log.LOGGER_NAME) as logs:
                        with self.assertRaises(sqlite3.OperationalError) as caught:
                            call()
                finally:
                    self.worker._connection.set_trace_callback(None)
                self.assertEqual(statements.count("BEGIN IMMEDIATE"), 1)
                self.assertEqual(caught.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
                self.assertFalse(self.worker._connection.in_transaction)
                self.assertEqual(len(logs.records), 1)
                self.assertRegex(
                    logs.records[0].getMessage(),
                    rf"^queue_write_error operation={operation} phase=begin "
                    r"code=SQLITE_BUSY sqlite_code=5 elapsed_ms=[0-9]+$",
                )

        blocked("scheduler_refresh", self.poll)
        self.assertIsNone(self.poll())
        with blocker, self.assertNoLogs(diagnostic_log.LOGGER_NAME):
            blocker.execute("BEGIN IMMEDIATE")
            self.assertIsNone(self.poll())  # A fresh declaration still takes no write lock.
        job, _ = self.fixture.enqueue(501)
        blocked("job_lease", self.poll)
        self.assertEqual(self.worker.get_provider_job(job.job_id).status, "queued")
        leased = self.poll()
        assert leased is not None
        self.assertEqual(leased.job_id, job.job_id)
        self.now += timedelta(minutes=3)
        blocked("stale_recovery", lambda: self.worker.recover_stale_provider_jobs(now=self.now))
        self.assertEqual(self.worker.get_provider_job(job.job_id).status, "leased")
        self.worker.recover_stale_provider_jobs(now=self.now)
        self.assertEqual(self.worker.get_provider_job(job.job_id).status, "queued")

    def test_transaction_error_preserves_rollback_and_never_logs_sql_or_text(self) -> None:
        self.fixture.state._connection.execute(
            """CREATE TRIGGER refuse_write AFTER INSERT ON execution_scheduler_workers
               BEGIN SELECT RAISE(ABORT, 'private request /private/example'); END"""
        )
        with self.assertLogs(diagnostic_log.LOGGER_NAME) as logs:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "private request"):
                self.poll()
        self.assertFalse(self.worker._connection.in_transaction)
        self.assertIsNone(
            self.worker._connection.execute("SELECT 1 FROM execution_scheduler_workers").fetchone()
        )
        self.assertRegex(
            logs.records[0].getMessage(),
            r"^queue_write_error operation=scheduler_refresh phase=transaction "
            r"code=OTHER sqlite_code=1811 elapsed_ms=[0-9]+$",
        )

    def test_labels_codes_timing_and_repeat_keys_are_bounded(self) -> None:
        failure = sqlite3.OperationalError("private SQLITE_BUSY")
        with self.assertLogs(diagnostic_log.LOGGER_NAME) as logs:
            for code in (sqlite3.SQLITE_LOCKED_SHAREDCACHE, sqlite3.SQLITE_LOCKED, None):
                setattr(failure, "sqlite_errorcode", code)
                diagnostic_log.queue_write_error("job_lease", failure, began=False, elapsed=1e8)
            diagnostic_log.queue_write_error(cast(Any, "private"), failure, began=False, elapsed=0)
        self.assertEqual(
            [r.getMessage() for r in logs.records],
            [
                "queue_write_error operation=job_lease phase=begin "
                "code=SQLITE_LOCKED sqlite_code=262 elapsed_ms=60000",
                "queue_write_error operation=job_lease phase=begin "
                "code=UNKNOWN sqlite_code=unknown elapsed_ms=60000",
            ],
        )

    def test_diagnostic_failure_does_not_replace_sqlite_error(self) -> None:
        with (
            self.fixture.state._connection,
            patch.object(diagnostic_log, "_record_message", side_effect=RuntimeError("broken log")),
        ):
            self.fixture.state._connection.execute("BEGIN IMMEDIATE")
            with self.assertRaises(sqlite3.OperationalError) as caught:
                self.poll()
            self.assertEqual(caught.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
            self.assertEqual(diagnostic_log.dropped_records(), 1)
