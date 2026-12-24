"""Input absorbed into the source turn is not later input for its handoff (REQ-CTX-009).

Fictional Claude native-input fixtures: a parent turn takes one confirmed follow-up
through the stream; the follow-up is settled in the same transaction as the parent's
result. The follow-up has a higher topic sequence but is part of the parent's answer.
"""

from __future__ import annotations

import unittest
import uuid
from typing import Any

from hermes_codex_router.claude_correction_state import ClaudeCorrectionState
from hermes_codex_router.claude_corrections import ClaudeInputFrame
from hermes_codex_router.execution_journal import ExecutionJournal
from hermes_codex_router.state import StateError
from hermes_codex_router.state_handoff import HandoffAdmission, has_later_handoff_input
from tests import test_claude_native_worker as fixtures


class AbsorbedClaudeInputTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = fixtures.ClaudeNativeWorkerTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.parent_id = self.fixture.enqueue(1)
        self.worker = self.fixture.worker(None)  # type: ignore[arg-type]
        self.state = self.worker.state
        self.db = self.state._connection
        parent = self.state.lease_provider_job("claude", "example-worker")
        assert parent and parent.lease_token
        self.token = parent.lease_token
        self.state.mark_provider_job_executing(parent.job_id, self.token)
        self.journal = ExecutionJournal(self.state)
        self.binding = self.journal.prepare_claude_session(
            parent.job_id, self.token, self.fixture.root
        )
        self.store = ClaudeCorrectionState(self.db)
        self.initial = ClaudeInputFrame(
            str(uuid.uuid4()), self.binding.session_id, "Example initial"
        )
        with self.state._immediate_transaction():
            self.store.prepare(self.parent_id, self.token, self.initial, str(self.fixture.root))
            self.store.receipt(self.parent_id, self.token, self.initial.uuid, 1)
        self.child_id = self.fixture.enqueue(2)

    # Fixture: the parent finishes with its confirmed follow-up ------------------

    def finish_parent(self, *, confirm_child: bool = True) -> None:
        with self.state._immediate_transaction():
            frame = self.store.claim(self.parent_id, self.token)
        assert frame
        with self.state._immediate_transaction():
            self.store.result(self.parent_id, self.token, 1)
            if confirm_child:
                self.store.receipt(self.parent_id, self.token, frame.uuid, 2)
                self.store.result(self.parent_id, self.token, 2)
        if confirm_child:
            self.journal.record_claude_completion(
                self.parent_id,
                self.token,
                self.binding.session_id,
                "Example complete",
                cwd=self.fixture.root,
                material_notice="",
            )
            self.state.commit_provider_result(
                self.parent_id,
                self.token,
                visible_response="Example complete",
                sender_agent_id="claude",
                telegram_html="Example complete",
                provider_session_id=self.binding.session_id,
            )

    def admission(self, source_job_id: str | None) -> tuple[int, HandoffAdmission]:
        row = self.db.execute(
            "SELECT topic_id, session_id, topic_sequence FROM provider_jobs WHERE job_id = ?",
            (self.parent_id,),
        ).fetchone()
        return row["topic_id"], HandoffAdmission(
            row["session_id"], row["topic_sequence"], source_job_id
        )

    def later(self, source_job_id: str | None = "parent") -> bool:
        topic_id, handoff = self.admission(
            self.parent_id if source_job_id == "parent" else source_job_id
        )
        return has_later_handoff_input(self.db, topic_id, handoff)

    def force(self, sql: str, *params: Any) -> None:
        with self.db:
            self.db.execute(sql, params)

    # The defect and its legitimate scope ----------------------------------------

    def test_confirmed_absorbed_follow_up_is_not_later_input(self) -> None:
        self.finish_parent()
        self.assertEqual(self.state.get_provider_job(self.child_id).status, "completed")
        self.assertGreater(
            self.state.get_provider_job(self.child_id).topic_sequence,
            self.state.get_provider_job(self.parent_id).topic_sequence,
        )
        self.assertFalse(self.later())

    def test_every_serial_correction_needs_its_own_receipt_for_handoff(self) -> None:
        last = self.fixture.enqueue(3)
        with self.state._immediate_transaction():
            first = self.store.claim(self.parent_id, self.token)
            assert first
            self.store.receipt(self.parent_id, self.token, first.uuid, 1)
        self.finish_parent()
        self.assertEqual(self.state.get_provider_job(last).status, "completed")
        self.assertFalse(self.later())
        self.force("DROP TRIGGER claude_input_child_binding")
        self.force(
            "UPDATE claude_input_children SET receipt_terminal=NULL WHERE child_job_id=?",
            self.child_id,
        )
        self.assertTrue(self.later())

    def test_admission_without_the_source_job_keeps_the_strict_rule(self) -> None:
        self.finish_parent()
        self.assertTrue(self.later(None))

    def test_the_exemption_belongs_to_the_exact_source_job_only(self) -> None:
        self.finish_parent()
        self.assertTrue(self.later(self.child_id))
        self.assertTrue(self.later(str(uuid.uuid4())))

    def test_a_separate_later_turn_still_closes_the_transition(self) -> None:
        self.finish_parent()
        self.fixture.enqueue(3)
        self.assertTrue(self.later())

    def test_an_unconfirmed_follow_up_still_closes_the_transition(self) -> None:
        self.finish_parent(confirm_child=False)
        # Never settled: the follow-up is still in flight.
        self.assertTrue(self.later())

    def test_force_completed_but_unreceipted_or_unvalidated_follow_up_closes(self) -> None:
        self.finish_parent()
        # Receipt beyond the parent's terminal count: the confirmation is ambiguous.
        self.force("DROP TRIGGER claude_input_child_binding")
        self.force(
            "UPDATE claude_input_children SET receipt_terminal = 2 WHERE parent_job_id = ?",
            self.parent_id,
        )
        self.force("DROP TRIGGER claude_input_run_binding")
        self.force(
            "UPDATE claude_input_runs SET terminal_count = 1 WHERE parent_job_id = ?",
            self.parent_id,
        )
        self.assertTrue(self.later())
        self.force(
            "UPDATE claude_input_runs SET terminal_count = 2, completion_validated = 0"
            " WHERE parent_job_id = ?",
            self.parent_id,
        )
        self.assertTrue(self.later())
        self.force(
            "UPDATE claude_input_runs SET completion_validated = 1 WHERE parent_job_id = ?",
            self.parent_id,
        )
        self.force(
            "UPDATE claude_input_children SET receipt_terminal = NULL WHERE parent_job_id = ?",
            self.parent_id,
        )
        self.assertTrue(self.later())

    def test_an_ambiguous_or_cancelled_follow_up_still_closes_the_transition(self) -> None:
        self.finish_parent()
        for status in ("indeterminate", "cancelled", "failed", "queued", "executing"):
            with self.subTest(status=status):
                self.force(
                    "UPDATE provider_jobs SET status = ?, lease_owner = ?, lease_token = ?,"
                    " lease_expires_at = ? WHERE job_id = ?",
                    status,
                    "w" if status == "executing" else None,
                    "t" if status == "executing" else None,
                    "2999-01-01T00:00:00+00:00" if status == "executing" else None,
                    self.child_id,
                )
                self.assertTrue(self.later())

    def test_the_decision_does_not_depend_on_clock_stamps(self) -> None:
        self.finish_parent()
        self.assertFalse(self.later())
        for stamp in ("2999-01-01T00:00:00+00:00", "1970-01-01T00:00:00+00:00"):
            self.force(
                "UPDATE provider_jobs SET updated_at = ? WHERE job_id = ?", stamp, self.child_id
            )
            self.assertFalse(self.later())

    def test_a_follow_up_with_its_own_answer_or_another_generation_still_closes(self) -> None:
        self.finish_parent()
        self.force(
            "UPDATE provider_jobs SET session_generation = session_generation + 1 WHERE job_id = ?",
            self.child_id,
        )
        self.assertTrue(self.later())
        self.force(
            "UPDATE provider_jobs SET session_generation = session_generation - 1 WHERE job_id = ?",
            self.child_id,
        )
        self.assertFalse(self.later())
        self.force(
            "INSERT INTO provider_job_results (result_id, job_id, visible_response, created_at)"
            " VALUES ('example-result', ?, 'Own answer', '2000-01-01T00:00:00+00:00')",
            self.child_id,
        )
        self.assertTrue(self.later())

    def extra_completed_follow_up(self, message_id: int) -> str:
        job_id = self.fixture.enqueue(message_id)
        self.force("UPDATE provider_jobs SET status = 'completed' WHERE job_id = ?", job_id)
        return job_id

    def test_the_declared_sequence_must_be_the_source_jobs_own(self) -> None:
        self.finish_parent()
        topic_id, handoff = self.admission(self.parent_id)
        extra = self.extra_completed_follow_up(3)
        self.record_turn("turn-example")
        self.absorb(extra)
        self.assertFalse(has_later_handoff_input(self.db, topic_id, handoff))
        child_sequence = self.state.get_provider_job(self.child_id).topic_sequence
        wrong = HandoffAdmission(handoff.source_session_id, child_sequence, self.parent_id)
        self.assertTrue(has_later_handoff_input(self.db, topic_id, wrong))

    def test_input_absorbed_into_a_different_parent_still_closes_the_transition(self) -> None:
        self.finish_parent()
        other_parent = self.extra_completed_follow_up(3)
        # The source turn and its own follow-up move above the other parent's position.
        self.force(
            "UPDATE provider_jobs SET topic_sequence = topic_sequence + 10 WHERE job_id IN (?, ?)",
            self.parent_id,
            self.child_id,
        )
        self.assertFalse(self.later())
        self.record_turn("turn-example")
        foreign = self.extra_completed_follow_up(4)
        self.force(
            "UPDATE provider_jobs SET topic_sequence = topic_sequence + 10 WHERE job_id = ?",
            foreign,
        )
        self.force(
            "INSERT INTO provider_job_absorptions (child_job_id, parent_job_id, provider_turn_id,"
            " created_at) VALUES (?, ?, 'turn-example', '2000-01-01T00:00:00+00:00')",
            foreign,
            other_parent,
        )
        self.assertTrue(self.later())
        self.force("DELETE FROM provider_job_absorptions WHERE child_job_id = ?", foreign)
        self.assertTrue(self.later())  # An unabsorbed later job closes it.
        # The same through a native-input run that belongs to the other parent.
        self.force(
            "INSERT INTO claude_input_runs (parent_job_id, initial_input_uuid, initial_digest,"
            " native_session_id, project_root, initial_receipt_terminal, terminal_count,"
            " completion_validated) VALUES (?, 'example-uuid-1', ?, 'example-session',"
            " '/example/root', 1, 1, 1)",
            other_parent,
            "0" * 64,
        )
        self.force(
            "INSERT INTO claude_input_children (parent_job_id, child_job_id, child_lease_token,"
            " input_uuid, input_digest, receipt_terminal) VALUES (?, ?, 'example-token',"
            " 'example-uuid-2', ?, 1)",
            other_parent,
            foreign,
            "1" * 64,
        )
        self.assertTrue(self.later())

    def record_turn(self, turn_id: str | None) -> None:
        """The provider turn recorded for the source job (a Codex turn id)."""
        self.force(
            "INSERT INTO provider_execution_checkpoints (job_id, provider_thread_id, project_root,"
            " provider_turn_id, updated_at) VALUES (?, 'thread-example', '/example/root', ?,"
            " '2000-01-01T00:00:00+00:00') ON CONFLICT(job_id) DO UPDATE SET"
            " provider_turn_id = excluded.provider_turn_id",
            self.parent_id,
            turn_id,
        )

    def absorb(self, child_id: str, turn_id: str = "turn-example") -> None:
        self.force(
            "INSERT INTO provider_job_absorptions (child_job_id, parent_job_id, provider_turn_id,"
            " created_at) VALUES (?, ?, ?, '2000-01-01T00:00:00+00:00')",
            child_id,
            self.parent_id,
            turn_id,
        )

    def test_a_steer_must_name_the_turn_that_produced_the_result(self) -> None:
        self.finish_parent()
        topic_id, handoff = self.admission(self.parent_id)
        extra = self.extra_completed_follow_up(3)
        # The first follow-up already qualifies through the native-input run.
        self.absorb(extra, "turn-other")
        self.record_turn("turn-example")
        self.assertTrue(has_later_handoff_input(self.db, topic_id, handoff))  # another turn
        self.force("DELETE FROM provider_job_absorptions WHERE child_job_id = ?", extra)
        self.absorb(extra, "turn-example")
        self.assertFalse(has_later_handoff_input(self.db, topic_id, handoff))
        self.record_turn(None)  # no recorded turn proves nothing
        self.assertTrue(has_later_handoff_input(self.db, topic_id, handoff))

    def test_a_steer_cannot_be_absorbed_once_the_result_is_saved(self) -> None:
        # The writer guard the Codex rule relies on: only an executing parent absorbs.
        self.finish_parent()
        late = self.extra_completed_follow_up(3)
        self.force(
            "UPDATE provider_jobs SET status = 'executing', lease_owner = 'w', lease_token = 't',"
            " lease_expires_at = '2999-01-01T00:00:00+00:00' WHERE job_id = ?",
            late,
        )
        with self.assertRaises(StateError):
            self.state.complete_steered_job(
                late, "t", parent_job_id=self.parent_id, provider_turn_id="turn-example"
            )
        self.assertIsNone(
            self.db.execute(
                "SELECT 1 FROM provider_job_absorptions WHERE child_job_id = ?", (late,)
            ).fetchone()
        )

    def test_without_the_native_input_tables_the_codex_rule_still_works(self) -> None:
        self.finish_parent()
        topic_id, handoff = self.admission(self.parent_id)
        self.force("DROP TABLE claude_input_children")
        self.force("DROP TABLE claude_input_runs")
        # The Claude follow-up no longer proves absorption; it is plain later input.
        self.assertTrue(has_later_handoff_input(self.db, topic_id, handoff))
        self.record_turn("turn-example")
        self.absorb(self.child_id)
        self.assertFalse(has_later_handoff_input(self.db, topic_id, handoff))

    def test_a_result_must_exist_before_anything_is_absorbed_into_it(self) -> None:
        self.finish_parent()
        self.force("DROP TRIGGER IF EXISTS provider_job_results_retained")
        self.force("DELETE FROM provider_job_results WHERE job_id = ?", self.parent_id)
        self.assertTrue(self.later())


if __name__ == "__main__":
    unittest.main()
