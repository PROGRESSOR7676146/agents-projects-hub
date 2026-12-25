"""Accepted stream messages must outlive a transient writer, never a lost lease."""

from __future__ import annotations

import sqlite3
import unittest
from contextlib import closing
from typing import Any
from unittest.mock import Mock, patch

from hermes_codex_router import codex_execution_control as control
from hermes_codex_router.codex_appserver import CodexAppServerClient, TurnResult
from hermes_codex_router.execution_journal import ExecutionJournal
from hermes_codex_router.state import StateError
from tests import test_codex_worker as fixtures
from tests.test_codex_appserver import FakeTransport


def _item(phase: str, text: str) -> dict[str, Any]:
    return {
        "method": "item/completed",
        "params": {
            "threadId": "thread-1",
            "turnId": "turn-1",
            "item": {"type": "agentMessage", "id": phase, "phase": phase, "text": text},
        },
    }


class _Stream(fixtures.WorkerClient):
    on_visible_item: Any = None
    on_completed: Any = None
    waits = 0

    def wait_for_turn(self, turn_id: str) -> TurnResult:
        self.waits += 1
        self.stream = FakeTransport(
            [
                _item("commentary", "Example progress"),
                _item("final_answer", "Example final"),
                {
                    "method": "turn/completed",
                    "params": {
                        "threadId": "thread-1",
                        "turn": {"id": turn_id, "status": "completed"},
                    },
                },
            ]
        )
        native = CodexAppServerClient(self.stream, initialized=True)
        native.on_visible_item = self.on_visible_item
        native.on_completed = self.on_completed
        return native.wait_for_turn(turn_id)


class CodexCheckpointContention(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = fixtures.CodexQueueWorkerTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.job = self.fixture.enqueue()
        self.client = _Stream()
        self.worker = self.fixture.worker(self.client)
        self.addCleanup(self.worker.close)

    def contend(self, point: str) -> None:
        method = "record_completion" if point == "completion" else "record_item"
        original = getattr(ExecutionJournal, method)
        errors = []

        def write(journal: ExecutionJournal, *args: Any) -> None:
            if errors or (method == "record_item" and args[-1] != point):
                return original(journal, *args)
            # Release only after SQLite itself refuses this journal transaction.
            with closing(sqlite3.connect(self.fixture.config.state_path)) as other:
                other.execute("BEGIN IMMEDIATE")
                journal.connection.execute("PRAGMA busy_timeout=1")
                try:
                    original(journal, *args)
                except sqlite3.OperationalError as exc:
                    errors.append((exc.sqlite_errorcode, journal.connection.in_transaction))
                    raise
                finally:
                    other.rollback()
                    journal.connection.execute("PRAGMA busy_timeout=5000")

        with patch.object(ExecutionJournal, method, write):
            self.assertTrue(self.worker.run_cycle())
        self.assertEqual(errors, [(sqlite3.SQLITE_BUSY, False)])
        state = self.worker.state
        job = state.get_provider_job(self.job)
        self.assertEqual((self.client.turns, self.client.waits, job.attempt_count), (1, 1, 1))
        self.assertEqual(job.status, "result_ready")
        self.assertFalse(self.client.stream.incoming)
        outbox = state.get_telegram_outbox_for_job(self.job)
        self.assertEqual(outbox.status, "pending")
        self.assertIn("Example final", outbox.telegram_html)
        self.assertNotIn("Example progress", outbox.telegram_html)
        self.assertIsNone(self.client.on_visible_item)
        self.assertIsNone(self.client.on_completed)
        self.assertEqual(state.get_provider_result(self.job).visible_response, "Example final")
        checkpoint = ExecutionJournal(state).read(self.job)
        assert checkpoint is not None
        self.assertEqual(checkpoint["completed_text"], "Example final")
        rows = state._connection.execute(
            "SELECT phase,visible_text FROM provider_visible_items WHERE job_id=? ORDER BY rowid",
            (self.job,),
        )
        self.assertEqual(
            [tuple(row) for row in rows],
            [("commentary", "Example progress"), ("final_answer", "Example final")],
        )

    def test_commentary_contention_keeps_reading_the_same_turn(self) -> None:
        self.contend("commentary")

    def test_final_item_contention_preserves_the_final_and_completion(self) -> None:
        self.contend("final_answer")

    def test_completion_contention_does_not_discard_terminal_proof(self) -> None:
        self.contend("completion")

    def test_expired_budget_keeps_uncertainty_without_a_second_wait(self) -> None:
        error = _busy()
        with (
            patch.object(ExecutionJournal, "record_item", side_effect=error) as write,
            patch.object(control, "monotonic", side_effect=[0.0, 5.0, 30.0]),
            patch.object(control, "sleep") as sleep,
        ):
            self.assertTrue(self.worker.run_cycle())
        self.assertEqual(write.call_count, 1)
        sleep.assert_called_once()
        self.assertEqual((self.client.turns, self.client.waits), (1, 1))
        self.assertEqual(self.worker.state.get_provider_job(self.job).status, "indeterminate")
        self.assertEqual(len(self.client.stream.incoming), 2)
        with self.assertRaises(StateError):
            self.worker.state.get_provider_result(self.job)

    def test_rechecks_lease_after_writer_releases(self) -> None:
        state = self.worker.state

        def revoke(_delay: float) -> None:
            with state._connection:
                state._connection.execute(
                    "UPDATE provider_jobs SET lease_token='replacement' WHERE job_id=?", (self.job,)
                )

        journal = ExecutionJournal(state)

        lease = state.lease_provider_job("codex", "example-worker")
        assert lease and lease.lease_token
        token = lease.lease_token
        state.mark_provider_job_executing(self.job, token)
        journal.record_thread(self.job, token, "thread-1", self.fixture.registry.projects[0].root)
        journal.record_turn(self.job, token, "turn-1")
        checkpoint = journal.read(self.job)
        first = True

        def attempt() -> None:
            nonlocal first
            if first:
                first = False
                raise _busy()
            journal.record_completion(self.job, token, "Example final")

        with (
            patch.object(control, "sleep", side_effect=revoke),
            self.assertRaisesRegex(StateError, "current invocation lease"),
        ):
            control._save_checkpoint(journal, attempt)
        self.assertEqual(journal.read(self.job), checkpoint)


def _busy() -> sqlite3.OperationalError:
    exc = sqlite3.OperationalError("example contention")
    setattr(exc, "sqlite_errorcode", sqlite3.SQLITE_BUSY)
    return exc


class CheckpointRetryBoundary(unittest.TestCase):
    def test_text_alone_other_codes_and_unclosed_transactions_are_not_retryable(self) -> None:
        io_error = sqlite3.OperationalError("database is locked")
        setattr(io_error, "sqlite_errorcode", sqlite3.SQLITE_IOERR)
        for error, active in (
            (sqlite3.OperationalError("database is locked"), False),
            (io_error, False),
            (StateError("changed checkpoint"), False),
            (_busy(), True),
        ):
            journal = Mock()
            journal.connection.in_transaction = active
            write = Mock(side_effect=error)
            with patch.object(control, "sleep") as sleep, self.assertRaises(type(error)) as raised:
                control._save_checkpoint(journal, write)
            self.assertIs(raised.exception, error)
            write.assert_called_once()
            sleep.assert_not_called()

    def test_multiple_extended_contentions_retry_only_the_same_write(self) -> None:
        journal = Mock()
        journal.connection.in_transaction = False
        locked = sqlite3.OperationalError("example")
        setattr(locked, "sqlite_errorcode", sqlite3.SQLITE_LOCKED_SHAREDCACHE)
        write = Mock(side_effect=[_busy(), locked, None])
        with patch.object(control, "sleep") as sleep, patch.object(control, "survived") as report:
            control._save_checkpoint(journal, write)
        self.assertEqual(write.call_count, 3)
        self.assertEqual(sleep.call_count, 2)
        report.assert_called_once()
