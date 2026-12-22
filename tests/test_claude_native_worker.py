from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import unittest
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from hermes_codex_router.claude_stream import ClaudeStreamError, ClaudeTerminalFailure
from hermes_codex_router.claude_usage import usage_from_metadata
from hermes_codex_router.controller_commands import ControllerCommandOrchestrator
from hermes_codex_router.execution_journal import ExecutionJournal
from hermes_codex_router.external_runtime import (
    ExternalCliAdapter,
    ExternalTurnResult,
    ProviderUnavailableError,
)
from hermes_codex_router.external_worker import ExternalQueueWorker
from hermes_codex_router.root_blockers import persistent_root_blocker
from hermes_codex_router.state import HubState
from tests import test_external_worker as worker_fixtures
from tests.test_claude_cli_capabilities import HELP

NATIVE_UUID = "00000000-0000-4000-8000-000000000001"
OTHER_UUID = "019abcde-1234-7fff-8fff-0123456789ab"


class ObservingClaudeAdapter:
    runtime = "claude"

    def __init__(self, state_path: Path, *, outcome: str = "success", stop: bool = False):
        self.state_path = state_path
        self.outcome = outcome
        self.stop = stop
        self.calls: list[dict[str, Any]] = []
        self.observed: list[tuple[Any, ...]] = []
        self.usage: dict[str, object] | None = None

    def run_turn(
        self, *, session_id: str | None = None, new_session_id: str | None = None, **kwargs: Any
    ) -> ExternalTurnResult:
        self.calls.append(dict(session_id=session_id, new_session_id=new_session_id, **kwargs))
        # This connection is opened inside the invocation, before any provider result.
        with sqlite3.connect(self.state_path) as observer:
            observer.row_factory = sqlite3.Row
            job = observer.execute(
                "SELECT * FROM provider_jobs WHERE agent_id='claude' AND status='executing'"
            ).fetchone()
            assert job is not None
            current = observer.execute(
                "SELECT provider_session_id FROM agent_sessions WHERE session_id=?",
                (job["session_id"],),
            ).fetchone()[0]
            checkpoint = observer.execute(
                "SELECT provider_thread_id,project_root,provider_turn_id "
                "FROM provider_execution_checkpoints WHERE job_id=?",
                (job["job_id"],),
            ).fetchone()
            self.observed.append((current, tuple(checkpoint) if checkpoint is not None else None))
        expected = session_id or new_session_id or NATIVE_UUID
        if self.stop:
            state = HubState.open(self.state_path, codex_permission_profile=None)
            try:
                state.request_emergency_stop(
                    topic_id=job["topic_id"],
                    chat_id=job["chat_id"],
                    message_id=10,
                    target_agent_id="claude",
                )
            finally:
                state.close()
        if self.outcome == "quota":
            raise ClaudeTerminalFailure(
                "claude_quota_exhausted", "Terminal quota rejection; reset is unknown.", expected
            )
        if self.outcome == "mismatched_failure":
            wrong = OTHER_UUID if expected != OTHER_UUID else NATIVE_UUID
            raise ClaudeTerminalFailure(
                "claude_provider_failure", "Terminal provider failure.", wrong
            )
        if self.outcome == "contradictory":
            raise ClaudeStreamError("claude returned a conflicting terminal outcome")
        if self.outcome in {"claude_permission_host_unverified", "claude_cli_unavailable"}:
            raise ProviderUnavailableError(self.outcome, "Fictional refusal before start.")
        if self.outcome.startswith("terminal:"):
            raise ClaudeTerminalFailure(
                self.outcome.removeprefix("terminal:"), "Fictional terminal refusal.", expected
            )
        returned = (
            (OTHER_UUID if expected != OTHER_UUID else NATIVE_UUID)
            if self.outcome == "wrong_result"
            else expected
        )
        return ExternalTurnResult(
            "claude", "Fictional visible answer", returned, "example-model", self.usage
        )


class ClaudeNativeWorkerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = worker_fixtures.ExternalQueueWorkerTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        claude = replace(
            self.fixture.config.agents[0],
            agent_id="claude",
            display_name="Claude",
            telegram_username="example_claude_bot",
            runtime="claude",
            executable="example-claude",
        )
        self.fixture.config = replace(
            self.fixture.config,
            agents=(claude,),
            external_worker_agent_ids=("claude",),
            outbox_runtime="external",
        )
        self.path = self.fixture.config.state_path
        self.root = self.fixture.registry.projects[0].root.resolve()

    def enqueue(self, message_id: int) -> str:
        return self.fixture.enqueue("claude", message_id, thread_id=77)

    def worker(self, adapter: ObservingClaudeAdapter) -> ExternalQueueWorker:
        worker = ExternalQueueWorker(
            self.fixture.config,
            "claude",
            registry=self.fixture.registry,
            adapter=cast(Any, adapter),
            worker_id="example-claude-worker",
        )
        self.addCleanup(worker.close)
        return worker

    def assert_binding_visible_before_invocation(
        self, adapter: ObservingClaudeAdapter, index: int = 0
    ) -> str:
        call = adapter.calls[index]
        expected = call["session_id"] or call["new_session_id"]
        self.assertIsInstance(expected, str)
        self.assertEqual(str(uuid.UUID(expected)), expected)
        self.assertEqual(adapter.observed[index], (expected, (expected, str(self.root), None)))
        return expected

    def assert_no_result(self, state: HubState, job_id: str) -> None:
        self.assertIsNone(
            state._connection.execute(
                "SELECT result_id FROM provider_job_results WHERE job_id=?", (job_id,)
            ).fetchone()
        )

    def assert_uncertain_and_not_replayed(
        self, worker: ExternalQueueWorker, adapter: ObservingClaudeAdapter, job_id: str
    ) -> None:
        job = worker.state.get_provider_job(job_id)
        self.assertEqual(job.status, "indeterminate")
        self.assertIsNotNone(
            persistent_root_blocker(worker.state._connection, topic_id=job.topic_id)
        )
        self.assert_no_result(worker.state, job_id)
        self.assertFalse(worker.run_cycle())
        self.assertEqual(len(adapter.calls), 1)

    def test_worker_moves_subscription_tokens_out_of_its_own_environment(self) -> None:
        tokens = {
            "CLAUDE_CODE_OAUTH_TOKEN": "first",
            "CLAUDE_CODE_OAUTH_TOKEN_SECOND": "second",
        }
        with patch.dict("os.environ", tokens):
            worker = ExternalQueueWorker(
                self.fixture.config,
                "claude",
                registry=self.fixture.registry,
                worker_id="example-claude-worker",
            )
            self.addCleanup(worker.close)
            # Helper subprocesses inherit nothing; only Claude launches get one.
            self.assertEqual(
                [key for key in os.environ if key.startswith("CLAUDE_CODE_OAUTH_TOKEN")], []
            )
        self.assertEqual(
            cast(ExternalCliAdapter, worker.adapter).claude_subscription_tokens, tokens
        )

    def test_first_invocation_receives_new_uuid_already_committed_with_root(self) -> None:
        job_id = self.enqueue(1)
        adapter = ObservingClaudeAdapter(self.path)
        worker = self.worker(adapter)

        self.assertTrue(worker.run_cycle())

        self.assertEqual(len(adapter.calls), 1)
        self.assertIsNone(adapter.calls[0]["session_id"])
        native = self.assert_binding_visible_before_invocation(adapter)
        self.assertEqual(adapter.calls[0]["new_session_id"], native)
        # The project selects its fixed subscription account (ADR 0082).
        self.assertEqual(
            adapter.calls[0]["project_id"], self.fixture.registry.projects[0].project_id
        )
        self.assertEqual(worker.state.get_provider_job(job_id).status, "result_ready")
        self.assertEqual(worker.state.get_provider_result(job_id).provider_session_id, native)
        checkpoint = ExecutionJournal(worker.state).read(job_id)
        assert checkpoint is not None
        self.assertIsNone(checkpoint["provider_turn_id"])

    def test_runtime_policy_drift_retains_partial_and_root_without_completion_or_replay(
        self,
    ) -> None:
        job_id = self.enqueue(1)
        calls: list[tuple[str, ...]] = []

        def fake_run(argv: tuple[str, ...], **_: object) -> subprocess.CompletedProcess[str]:
            calls.append(argv)
            native = argv[argv.index("--session-id") + 1]
            events = (
                {
                    "type": "assistant",
                    "session_id": native,
                    "uuid": OTHER_UUID,
                    "parent_tool_use_id": None,
                    "message": {"content": [{"type": "text", "text": "Saved incomplete answer"}]},
                },
                {
                    "type": "control_request",
                    "request": {"subtype": "can_use_tool", "input": "private payload"},
                },
                {
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "session_id": native,
                    "result": "Must not be committed",
                },
            )
            return subprocess.CompletedProcess(argv, 0, "\n".join(map(json.dumps, events)), "")

        adapter = ExternalCliAdapter("claude", run=fake_run)
        worker = self.worker(cast(Any, adapter))
        with patch.dict(
            "os.environ",
            {"ANTHROPIC_BASE_URL": "http://127.0.0.1:8317", "ANTHROPIC_AUTH_TOKEN": "example"},
            clear=True,
        ):
            self.assertTrue(worker.run_cycle())
            self.assertFalse(worker.run_cycle())
        job = worker.state.get_provider_job(job_id)
        self.assertEqual(job.status, "indeterminate")
        self.assertIsNotNone(
            persistent_root_blocker(worker.state._connection, topic_id=job.topic_id)
        )
        self.assert_no_result(worker.state, job_id)
        checkpoint = ExecutionJournal(worker.state).read(job_id)
        assert checkpoint is not None
        self.assertIsNone(checkpoint["completed_text"])
        self.assertEqual(
            ExecutionJournal(worker.state).partial_text(job_id), "Saved incomplete answer"
        )
        self.assertEqual(len(calls), 1)
        self.assertNotIn("private payload", job.error_detail or "")

    def test_failed_cli_preflight_never_invokes_and_next_request_keeps_allocated_uuid(self) -> None:
        child = self.root / "fictional-claude"
        marker = self.root / "productive-invocations"

        def install(help_text: str) -> None:
            child.write_text(
                f"#!{sys.executable}\nimport sys,json,pathlib\n"
                f"if sys.argv[1:] == ['--help']:\n    print({help_text!r})\n    sys.exit(0)\n"
                "native=sys.argv[sys.argv.index('--session-id')+1]\n"
                f"pathlib.Path({str(marker)!r}).write_text(native)\n"
                "print(json.dumps({'type':'result','subtype':'success','is_error':False,'session_id':native,'result':'Visible answer'}))\n",
                encoding="utf-8",
            )
            child.chmod(0o700)

        install("Usage: fictional-claude\nOptions:\n")
        first = self.enqueue(1)
        adapter = ExternalCliAdapter("claude", executable=str(child))
        worker = self.worker(cast(Any, adapter))
        with patch.dict(
            "os.environ",
            {"ANTHROPIC_BASE_URL": "http://127.0.0.1:8317", "ANTHROPIC_AUTH_TOKEN": "example"},
            clear=True,
        ):
            worker.run_cycle()
            failed = worker.state.get_provider_job(first)
            self.assertEqual(failed.status, "failed")
            self.assertEqual(failed.error_class, "pre_execution")
            self.assertEqual(failed.error_code, "claude_cli_capabilities_unverified")
            self.assertFalse(marker.exists())
            initial = ExecutionJournal(worker.state).read(first)
            assert initial is not None
            native = initial["provider_thread_id"]
            self.assert_no_result(worker.state, first)
            install(HELP)
            second = self.enqueue(2)
            self.assertTrue(worker.run_cycle())
            self.assertEqual(marker.read_text(), native)
            self.assertEqual(worker.state.get_provider_job(first).status, "failed")
            self.assertEqual(worker.state.get_provider_job(second).status, "result_ready")

    def test_status_and_footer_use_the_same_observed_window_and_output(self) -> None:
        job_id = self.enqueue(1)
        adapter = ObservingClaudeAdapter(self.path)
        adapter.usage = {"last_context": 25_000, "context_window": 200_000, "last_output": 600}
        worker = self.worker(adapter)
        self.assertTrue(worker.run_cycle())
        state = worker.state
        topic = state.get_topic(state.get_provider_job(job_id).topic_id)
        status = ControllerCommandOrchestrator(worker.config, state).status(topic, None).text
        footer = state.get_telegram_outbox_for_job(job_id).telegram_html
        for text in (status, footer):
            self.assertIn("25k (last request)", text)
            self.assertIn("87.2% (≈174,400 tokens)", text)

    def test_success_saves_usage_summary_and_shows_it_in_the_footer(self) -> None:
        job_id = self.enqueue(1)
        adapter = ObservingClaudeAdapter(self.path)
        adapter.usage = {"requests": 3, "last_context": 162_300, "large_cache_writes": 1}
        worker = self.worker(adapter)

        self.assertTrue(worker.run_cycle())

        result = worker.state.get_provider_result(job_id)
        self.assertEqual(usage_from_metadata(result.safe_metadata_json), adapter.usage)
        html = worker.state.get_telegram_outbox_for_job(job_id).telegram_html
        self.assertIn("Context: 162k (last request)", html)
        self.assertIn("Large cache writes: 1", html)
        self.assertIn("Consider /new for the next task", html)

        adapter.usage = None
        second = self.fixture.enqueue("claude", 2, thread_id=78)
        self.assertTrue(worker.run_cycle())
        self.assertIsNone(worker.state.get_provider_result(second).safe_metadata_json)
        self.assertNotIn("Context:", worker.state.get_telegram_outbox_for_job(second).telegram_html)

    def test_interim_claude_text_is_queued_as_progress_but_the_final_is_not(self) -> None:
        job_id = self.enqueue(1)

        def fake_run(argv: tuple[str, ...], **_: object) -> subprocess.CompletedProcess[str]:
            native = argv[argv.index("--session-id") + 1]

            def text(suffix: int, request: str, body: str) -> dict[str, object]:
                return {
                    "type": "assistant",
                    "session_id": native,
                    "uuid": f"00000000-0000-4000-8000-{suffix:012d}",
                    "parent_tool_use_id": None,
                    "message": {"id": request, "content": [{"type": "text", "text": body}]},
                }

            events = (
                text(1, "msg_a", "Understood: fictional goal, scope and plan."),
                text(2, "msg_b", "Fictional final answer."),
                {
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "session_id": native,
                    "result": "Fictional final answer.",
                },
            )
            return subprocess.CompletedProcess(argv, 0, "\n".join(map(json.dumps, events)), "")

        adapter = cast(Any, ExternalCliAdapter("claude", run=fake_run))
        worker = self.worker(adapter)
        with patch.dict(
            "os.environ",
            {"ANTHROPIC_BASE_URL": "http://127.0.0.1:8317", "ANTHROPIC_AUTH_TOKEN": "example"},
            clear=True,
        ):
            self.assertTrue(worker.run_cycle())

        progress = worker.state._connection.execute(
            "SELECT telegram_html FROM provider_progress_deliveries WHERE job_id = ?", (job_id,)
        ).fetchall()
        self.assertEqual(len(progress), 1)
        self.assertIn("Understood: fictional goal", progress[0][0])
        phases = worker.state._connection.execute(
            "SELECT phase FROM provider_visible_items WHERE job_id = ? ORDER BY sequence",
            (job_id,),
        ).fetchall()
        self.assertEqual([row[0] for row in phases], ["commentary", "unknown"])
        self.assertEqual(
            worker.state.get_provider_result(job_id).visible_response, "Fictional final answer."
        )

    def test_already_queued_none_snapshot_resumes_previous_native_uuid(self) -> None:
        first = self.enqueue(1)
        second = self.enqueue(2)
        adapter = ObservingClaudeAdapter(self.path)
        worker = self.worker(adapter)
        self.assertIsNone(worker.state.get_provider_job(second).provider_session_id)
        worker.run_cycle()
        # Simulate an acknowledged result delivery; provider session and provenance remain.
        with worker.state._connection:
            worker.state._connection.execute(
                "UPDATE provider_jobs SET status='completed' WHERE job_id=?", (first,)
            )
            worker.state._connection.execute(
                "UPDATE telegram_outbox SET status='delivered' WHERE job_id=?", (first,)
            )

        self.assertTrue(worker.run_cycle())

        self.assertEqual(len(adapter.calls), 2)
        native = self.assert_binding_visible_before_invocation(adapter, 0)
        self.assertEqual(adapter.calls[1]["session_id"], native)
        self.assertIsNone(adapter.calls[1]["new_session_id"])
        self.assert_binding_visible_before_invocation(adapter, 1)
        self.assertEqual(worker.state.get_provider_job(second).status, "result_ready")

    def test_changed_model_and_effort_resume_exact_completed_native_session(self) -> None:
        first = self.enqueue(1)
        adapter = ObservingClaudeAdapter(self.path)
        worker = self.worker(adapter)
        self.assertTrue(worker.run_cycle())
        first_job = worker.state.get_provider_job(first)
        native = self.assert_binding_visible_before_invocation(adapter)
        with worker.state._connection:
            worker.state._connection.execute(
                "UPDATE provider_jobs SET status='completed' WHERE job_id=?", (first,)
            )
            worker.state._connection.execute(
                "UPDATE telegram_outbox SET status='delivered' WHERE job_id=?", (first,)
            )
        prior_checkpoint = ExecutionJournal(worker.state).read(first)
        selected = worker.state.replace_active_session(
            first_job.topic_id,
            model="example-next",
            effort="medium",
            runtime="claude",
            expected_session_id=first_job.session_id,
        )
        self.assertEqual(len(adapter.calls), 1)  # Selection itself invokes no provider.
        second, created = worker.state.enqueue_provider_job(
            idempotency_key="example-second-selection",
            chat_id=first_job.chat_id,
            message_id=2,
            topic_id=first_job.topic_id,
            agent_id=selected.agent_id,
            session_id=selected.session_id,
            session_generation=selected.generation,
            provider_session_id=selected.provider_session_id,
            model=selected.model,
            effort=selected.effort,
            payload_text="Fictional next request",
        )
        self.assertTrue(created)
        self.assertTrue(worker.run_cycle())
        self.assertEqual(len(adapter.calls), 2)
        self.assertEqual(adapter.calls[1]["session_id"], native)
        self.assertIsNone(adapter.calls[1]["new_session_id"])
        self.assertEqual(
            (adapter.calls[1]["model"], adapter.calls[1]["effort"]), ("example-next", "medium")
        )
        self.assertEqual(selected.session_id, first_job.session_id)
        self.assertEqual(selected.generation, first_job.session_generation)
        self.assertEqual(ExecutionJournal(worker.state).read(first), prior_checkpoint)
        self.assertEqual(
            worker.state.get_provider_job(first), replace(first_job, status="completed")
        )
        self.assertEqual(worker.state.get_provider_job(second.job_id).status, "result_ready")

    def test_missing_native_root_provenance_refuses_before_adapter_invocation(self) -> None:
        job_id = self.enqueue(1)
        state = HubState.open(self.path, codex_permission_profile=None)
        job = state.get_provider_job(job_id)
        with state._connection:
            state._connection.execute(
                "UPDATE topics SET execution_scope=? WHERE topic_id=?",
                (f"root:{self.root}", job.topic_id),
            )
        state.bind_provider_session(job.session_id, NATIVE_UUID, None)
        state.close()
        adapter = ObservingClaudeAdapter(self.path)
        worker = self.worker(adapter)

        worker.run_cycle()

        self.assertEqual(adapter.calls, [])
        self.assert_no_result(worker.state, job_id)
        self.assertIsNone(ExecutionJournal(worker.state).read(job_id))
        refused = worker.state.get_provider_job(job_id)
        self.assertEqual(
            (refused.status, refused.error_class, refused.error_code),
            ("failed", "pre_execution", "claude_session_preparation_failed"),
        )
        notice = worker.state.get_telegram_outbox_for_job(job_id)
        self.assertIn("not started", notice.telegram_html.casefold())
        self.assertEqual(worker.state.get_session(job.session_id).provider_session_id, NATIVE_UUID)

    def test_conflicting_native_root_provenance_refuses_before_adapter_invocation(self) -> None:
        prior_id = self.enqueue(1)
        state = HubState.open(self.path, codex_permission_profile=None)
        prior = state.lease_provider_job("claude", "fictional-prior-worker")
        assert prior is not None and prior.lease_token is not None
        state.mark_provider_job_executing(prior_id, prior.lease_token)
        with state._connection:
            state._connection.execute(
                "UPDATE topics SET execution_scope=? WHERE topic_id=?",
                (f"root:{self.root}", prior.topic_id),
            )
        other_root = self.root.parent / "historical-root"
        other_root.mkdir()
        ExecutionJournal(state).record_thread(prior_id, prior.lease_token, NATIVE_UUID, other_root)
        with state._connection:
            state._connection.execute(
                "UPDATE provider_jobs SET status='completed',lease_owner=NULL,"
                "lease_token=NULL,lease_expires_at=NULL WHERE job_id=?",
                (prior_id,),
            )
        state.close()
        job_id = self.enqueue(2)
        adapter = ObservingClaudeAdapter(self.path)
        worker = self.worker(adapter)

        worker.run_cycle()

        self.assertEqual(adapter.calls, [])
        self.assert_no_result(worker.state, job_id)
        self.assertIsNone(ExecutionJournal(worker.state).read(job_id))
        refused = worker.state.get_provider_job(job_id)
        self.assertEqual(
            (refused.status, refused.error_class, refused.error_code),
            ("failed", "pre_execution", "claude_session_preparation_failed"),
        )
        notice = worker.state.get_telegram_outbox_for_job(job_id)
        self.assertIn("not started", notice.telegram_html.casefold())
        checkpoint = ExecutionJournal(worker.state).read(prior_id)
        assert checkpoint is not None
        self.assertEqual(checkpoint["project_root"], str(other_root))

    def run_outcomes(self, *outcomes: str) -> tuple[str | None, str | None, str]:
        """Run one job per outcome on the same worker; return its final health."""
        adapter = ObservingClaudeAdapter(self.path)
        worker = self.worker(adapter)
        for index, outcome in enumerate(outcomes, start=1):
            adapter.outcome = outcome
            # A separate topic per job: a saved result blocks its own topic until delivery.
            job_id = self.fixture.enqueue("claude", index, thread_id=100 + index)
            worker.run_cycle()
            self.assertIn(worker.state.get_provider_job(job_id).status, {"result_ready", "failed"})
        health = worker.state.get_runtime_health("provider_worker", "example-claude-worker")
        assert health is not None
        status = worker.state.runtime_health_status("provider_worker", "example-claude-worker")
        return health.provider_state, health.error_code, status.status

    def test_one_request_refusal_is_recorded_without_degrading_the_worker(self) -> None:
        refusal = "claude_permission_host_unverified"
        # A fresh worker has no success yet, so its availability stays unknown.
        self.assertEqual(self.run_outcomes(refusal), ("unknown", refusal, "healthy"))

    def test_refusals_after_a_success_keep_the_provider_ready(self) -> None:
        refusal = "claude_permission_host_unverified"
        self.assertEqual(
            self.run_outcomes("success", refusal, refusal), ("ready", refusal, "healthy")
        )

    def test_both_failure_paths_treat_request_refusals_alike(self) -> None:
        self.assertEqual(
            self.run_outcomes("success", "terminal:claude_resume_invalid"),
            ("ready", "claude_resume_invalid", "healthy"),
        )

    def test_third_refusal_in_a_row_makes_the_provider_unavailable(self) -> None:
        refusal = "claude_permission_host_unverified"
        self.assertEqual(
            self.run_outcomes("success", refusal, refusal, refusal),
            ("unavailable", refusal, "degraded"),
        )

    def test_a_success_resets_the_refusal_count(self) -> None:
        refusal = "claude_permission_host_unverified"
        self.assertEqual(
            self.run_outcomes(refusal, refusal, "success", refusal, refusal),
            ("ready", refusal, "healthy"),
        )

    def test_component_failure_is_kept_through_a_later_refusal(self) -> None:
        self.assertEqual(
            self.run_outcomes(
                "success", "claude_cli_unavailable", "claude_permission_host_unverified"
            ),
            ("unavailable", "claude_permission_host_unverified", "degraded"),
        )

    def test_quota_still_limits_the_provider(self) -> None:
        self.assertEqual(self.run_outcomes("success", "quota")[0], "limited")

    def test_exact_terminal_quota_failure_is_failed_without_invented_quota_telemetry(self) -> None:
        job_id = self.enqueue(1)
        adapter = ObservingClaudeAdapter(self.path, outcome="quota")
        worker = self.worker(adapter)

        worker.run_cycle()

        job = worker.state.get_provider_job(job_id)
        self.assertEqual((job.status, job.error_code), ("failed", "claude_quota_exhausted"))
        self.assert_binding_visible_before_invocation(adapter)
        self.assert_no_result(worker.state, job_id)
        self.assertIsNone(persistent_root_blocker(worker.state._connection, topic_id=job.topic_id))
        health = worker.state.get_runtime_health("provider_worker", "example-claude-worker")
        assert health is not None
        self.assertEqual(health.provider_state, "limited")
        self.assertIsNone(health.quota_remaining_percent)
        self.assertIsNone(health.quota_reset_at)
        self.assertFalse(worker.run_cycle())
        self.assertEqual(len(adapter.calls), 1)

    def test_quota_stream_evidence_is_recorded_without_private_payload(self) -> None:
        job_id = self.enqueue(1)

        def fake_run(argv: tuple[str, ...], **_: object) -> subprocess.CompletedProcess[str]:
            native = argv[argv.index("--session-id") + 1]
            events = (
                {
                    "type": "rate_limit_event",
                    "session_id": native,
                    "rate_limit_info": {
                        "status": "rejected",
                        "rateLimitType": "five_hour",
                        "resetsAt": 1893456000,
                        "account": "private sentinel",
                    },
                    "message": "private sentinel",
                },
                {
                    "type": "result",
                    "subtype": "error_during_execution",
                    "is_error": True,
                    "session_id": native,
                    "api_error_status": 429,
                    "resetsAt": "2030-01-01T00:00:00Z",
                    "errors": ["private sentinel"],
                },
            )
            return subprocess.CompletedProcess(argv, 1, "\n".join(map(json.dumps, events)), "")

        worker = self.worker(cast(Any, ExternalCliAdapter("claude", run=fake_run)))
        with patch.dict(
            "os.environ",
            {"ANTHROPIC_BASE_URL": "http://127.0.0.1:8317", "ANTHROPIC_AUTH_TOKEN": "example"},
            clear=True,
        ):
            self.assertTrue(worker.run_cycle())
            self.assertFalse(worker.run_cycle())
        rows = worker.state._connection.execute(
            "SELECT detail FROM runtime_events WHERE code=? ORDER BY event_id",
            ("claude_quota_observation",),
        ).fetchall()
        self.assertEqual(
            [json.loads(row[0]) for row in rows],
            [
                {
                    "event_type": "rate_limit_event",
                    "status": "rejected",
                    "rateLimitType": "five_hour",
                    "reset_present": True,
                    "reset_at": "2030-01-01T00:00:00Z",
                    "stream_validated": True,
                },
                {
                    "event_type": "result",
                    "status": 429,
                    "rateLimitType": None,
                    "reset_present": True,
                    "reset_at": "2030-01-01T00:00:00Z",
                    "stream_validated": True,
                },
            ],
        )
        self.assertNotIn("private", repr(rows))
        self.assertEqual(worker.state.get_provider_job(job_id).error_code, "claude_quota_exhausted")
        self.assertIn(
            "время сброса неизвестно",
            worker.state.get_telegram_outbox_for_job(job_id).telegram_html,
        )
        health = worker.state.get_runtime_health("provider_worker", "example-claude-worker")
        assert health is not None
        self.assertIsNone(health.quota_reset_at)

    def test_owned_fictional_claude_process_records_terminal_quota_evidence(self) -> None:
        job_id = self.enqueue(1)
        provider = self.root / "example-claude"
        provider.write_text(
            f"#!{sys.executable}\n"
            "import json, sys\n"
            f"if sys.argv[1:] == ['--help']:\n    print({HELP!r})\n    sys.exit(0)\n"
            "session = sys.argv[sys.argv.index('--session-id') + 1]\n"
            "print(json.dumps({'type': 'rate_limit_event', 'rate_limit_info': {"
            "'status': 'rejected', 'rateLimitType': 'five_hour', 'resetsAt': 1893456000}}))\n"
            "print(json.dumps({'type': 'result', 'subtype': 'error_during_execution', "
            "'is_error': True, 'session_id': session, 'api_error_status': 429}))\n"
            "sys.exit(1)\n",
            encoding="utf-8",
        )
        provider.chmod(0o700)
        worker = self.worker(cast(Any, ExternalCliAdapter("claude", executable=str(provider))))
        with patch.dict(
            "os.environ",
            {"ANTHROPIC_BASE_URL": "http://127.0.0.1:8317", "ANTHROPIC_AUTH_TOKEN": "example"},
            clear=True,
        ):
            self.assertTrue(worker.run_cycle())
            self.assertFalse(worker.run_cycle())
        rows = worker.state._connection.execute(
            "SELECT detail FROM runtime_events WHERE code=? ORDER BY event_id",
            ("claude_quota_observation",),
        ).fetchall()
        observations = [json.loads(row[0]) for row in rows]
        self.assertEqual(
            [item["event_type"] for item in observations], ["rate_limit_event", "result"]
        )
        self.assertEqual(observations[0]["reset_at"], "2030-01-01T00:00:00Z")
        self.assertTrue(all(item["stream_validated"] is True for item in observations))
        self.assertEqual(worker.state.get_provider_job(job_id).error_code, "claude_quota_exhausted")

    def test_allowed_event_flood_persists_one_warning_and_only_changes(self) -> None:
        job_id = self.enqueue(1)

        def fake_run(argv: tuple[str, ...], **_: object) -> subprocess.CompletedProcess[str]:
            native = argv[argv.index("--session-id") + 1]
            allowed = {"type": "rate_limit_event", "status": "allowed"}
            warning = {"type": "rate_limit_event", "status": "allowed_warning"}
            terminal = {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "session_id": native,
                "result": "Visible answer",
            }
            events = [*([allowed] * 25), warning, *([allowed] * 25), terminal]
            return subprocess.CompletedProcess(argv, 0, "\n".join(map(json.dumps, events)), "")

        worker = self.worker(cast(Any, ExternalCliAdapter("claude", run=fake_run)))
        with patch.dict(
            "os.environ",
            {"ANTHROPIC_BASE_URL": "http://127.0.0.1:8317", "ANTHROPIC_AUTH_TOKEN": "example"},
            clear=True,
        ):
            self.assertTrue(worker.run_cycle())
        rows = worker.state._connection.execute(
            "SELECT detail FROM runtime_events WHERE code=? ORDER BY event_id",
            ("claude_quota_observation",),
        ).fetchall()
        observations = [json.loads(row[0]) for row in rows]
        self.assertEqual(
            [item["status"] for item in observations], ["allowed", "allowed_warning", "allowed"]
        )
        self.assertTrue(all(item["stream_validated"] is True for item in observations))
        self.assertEqual(worker.state.get_provider_job(job_id).status, "result_ready")

    def test_native_http_error_envelope_is_failed_without_result_replay_or_raw_diagnosis(
        self,
    ) -> None:
        self.assert_native_http_failure_not_replayed(returncode=1)

    def test_exit_zero_does_not_make_native_http_failure_success_or_replayable(self) -> None:
        self.assert_native_http_failure_not_replayed(returncode=0)

    def test_native_terminal_guidance_is_saved_once_without_replay_or_raw_diagnostics(self) -> None:
        cases = (
            (
                "authentication_failed",
                "error_during_execution",
                "claude_authentication_failed",
                "маршрута",
            ),
            ("billing_error", "error_during_execution", "claude_billing_error", "маршрута"),
            (
                "model_not_found",
                "error_during_execution",
                "claude_model_not_found",
                "другую модель",
            ),
            ("overloaded", "error_during_execution", "claude_provider_overloaded", "перегружен"),
            (
                "rate_limit",
                "error_during_execution",
                "claude_rate_limited",
                "какой лимит — неизвестно",
            ),
            (None, "error_max_turns", "claude_turn_limit", "настроенные лимиты"),
            (None, "error_max_budget_usd", "claude_budget_exhausted", "настроенные лимиты"),
            (
                None,
                "error_max_structured_output_retries",
                "claude_structured_output_failed",
                "формат вывода",
            ),
        )
        for index, (error, subtype, code, guidance) in enumerate(cases, start=1):
            with self.subTest(code=code):
                job_id = self.fixture.enqueue("claude", index, thread_id=77 + index)
                calls: list[tuple[str, ...]] = []

                def fake_run(
                    argv: tuple[str, ...], **_: object
                ) -> subprocess.CompletedProcess[str]:
                    calls.append(argv)
                    native = argv[argv.index("--session-id") + 1]
                    events = (
                        {"type": "assistant", "session_id": native, "error": error},
                        {
                            "type": "result",
                            "subtype": subtype,
                            "is_error": True,
                            "session_id": native,
                            "errors": ["private terminal diagnostic"],
                        },
                    )
                    return subprocess.CompletedProcess(
                        argv, 1, "\n".join(map(json.dumps, events)), "private stderr"
                    )

                adapter = cast(Any, ExternalCliAdapter("claude", run=fake_run))
                worker = self.worker(adapter)
                with patch.dict(
                    "os.environ",
                    {
                        "ANTHROPIC_BASE_URL": "http://127.0.0.1:8317",
                        "ANTHROPIC_AUTH_TOKEN": "example",
                    },
                    clear=True,
                ):
                    self.assertTrue(worker.run_cycle())
                    self.assertFalse(worker.run_cycle())
                    restarted = self.worker(adapter)
                    self.assertFalse(restarted.run_cycle())
                job = worker.state.get_provider_job(job_id)
                self.assertEqual((job.status, job.error_code), ("failed", code))
                self.assert_no_result(worker.state, job_id)
                self.assertIsNone(
                    persistent_root_blocker(worker.state._connection, topic_id=job.topic_id)
                )
                notice = worker.state.get_telegram_outbox_for_job(job_id)
                self.assertIn(guidance, notice.telegram_html)
                self.assertIn("Итогового ответа нет", notice.telegram_html)
                self.assertNotIn("private", notice.telegram_html)
                self.assertNotIn("private", job.error_detail or "")
                self.assertEqual(len(calls), 1)
                self.assertEqual(
                    worker.state._connection.execute(
                        "SELECT COUNT(*) FROM telegram_outbox WHERE job_id=?", (job_id,)
                    ).fetchone()[0],
                    1,
                )

    def assert_native_http_failure_not_replayed(self, *, returncode: int) -> None:
        job_id = self.enqueue(1)
        calls: list[tuple[str, ...]] = []

        def fake_run(argv: tuple[str, ...], **_: object) -> subprocess.CompletedProcess[str]:
            calls.append(argv)
            native = argv[argv.index("--session-id") + 1]
            events = (
                {"type": "assistant", "session_id": native, "error": "example_unrecognized"},
                {
                    "type": "result",
                    "subtype": "success",
                    "is_error": True,
                    "session_id": native,
                    "api_error_status": 529,
                    "result": "private native error detail",
                },
            )
            return subprocess.CompletedProcess(
                argv, returncode, "\n".join(map(json.dumps, events)), "private stderr"
            )

        worker = self.worker(cast(Any, ExternalCliAdapter("claude", run=fake_run)))
        with patch.dict(
            "os.environ",
            {"ANTHROPIC_BASE_URL": "http://127.0.0.1:8317", "ANTHROPIC_AUTH_TOKEN": "example"},
            clear=True,
        ):
            self.assertTrue(worker.run_cycle())
            self.assertFalse(worker.run_cycle())
        job = worker.state.get_provider_job(job_id)
        self.assertEqual((job.status, job.error_code), ("failed", "claude_provider_overloaded"))
        self.assert_no_result(worker.state, job_id)
        self.assertEqual(len(calls), 1)
        self.assertIsNone(persistent_root_blocker(worker.state._connection, topic_id=job.topic_id))
        notice = worker.state.get_telegram_outbox_for_job(job_id)
        self.assertNotIn("private native error detail", notice.telegram_html)
        self.assertNotIn("private stderr", notice.telegram_html)
        self.assertNotIn("private", job.error_detail or "")

    def test_non_error_success_with_malformed_status_retains_blocker_without_replay(self) -> None:
        job_id = self.enqueue(1)
        calls: list[tuple[str, ...]] = []

        def fake_run(argv: tuple[str, ...], **_: object) -> subprocess.CompletedProcess[str]:
            calls.append(argv)
            terminal = {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "session_id": argv[argv.index("--session-id") + 1],
                "api_error_status": "529",
                "result": "unproven answer",
            }
            return subprocess.CompletedProcess(argv, 0, json.dumps(terminal), "")

        worker = self.worker(cast(Any, ExternalCliAdapter("claude", run=fake_run)))
        with patch.dict(
            "os.environ",
            {"ANTHROPIC_BASE_URL": "http://127.0.0.1:8317", "ANTHROPIC_AUTH_TOKEN": "example"},
            clear=True,
        ):
            self.assertTrue(worker.run_cycle())
            self.assertFalse(worker.run_cycle())
        job = worker.state.get_provider_job(job_id)
        self.assertEqual(job.status, "indeterminate")
        self.assert_no_result(worker.state, job_id)
        self.assertEqual(len(calls), 1)
        self.assertIsNotNone(
            persistent_root_blocker(worker.state._connection, topic_id=job.topic_id)
        )

    def test_terminal_failure_with_wrong_uuid_retains_uncertainty(self) -> None:
        job_id = self.enqueue(1)
        adapter = ObservingClaudeAdapter(self.path, outcome="mismatched_failure")
        worker = self.worker(adapter)
        worker.run_cycle()
        self.assert_uncertain_and_not_replayed(worker, adapter, job_id)
        self.assert_binding_visible_before_invocation(adapter)

    def test_contradictory_structured_stream_retains_uncertainty(self) -> None:
        job_id = self.enqueue(1)
        adapter = ObservingClaudeAdapter(self.path, outcome="contradictory")
        worker = self.worker(adapter)
        worker.run_cycle()
        self.assert_uncertain_and_not_replayed(worker, adapter, job_id)
        self.assert_binding_visible_before_invocation(adapter)

    def test_covering_stop_wins_exact_proven_terminal_failure(self) -> None:
        job_id = self.enqueue(1)
        adapter = ObservingClaudeAdapter(self.path, outcome="quota", stop=True)
        worker = self.worker(adapter)
        worker.run_cycle()

        job = worker.state.get_provider_job(job_id)
        self.assertEqual((job.status, job.error_code), ("cancelled", "emergency_stop"))
        health = worker.state.get_runtime_health("provider_worker", "example-claude-worker")
        assert health is not None
        self.assertEqual((health.provider_state, health.error_code), ("ready", None))
        self.assert_binding_visible_before_invocation(adapter)
        self.assertEqual(
            worker.state._connection.execute(
                "SELECT status FROM provider_stop_requests WHERE topic_id=?", (job.topic_id,)
            ).fetchone()[0],
            "completed",
        )
        self.assertIsNone(persistent_root_blocker(worker.state._connection, topic_id=job.topic_id))
        self.assert_no_result(worker.state, job_id)
        self.assertFalse(worker.run_cycle())
        self.assertEqual(len(adapter.calls), 1)

    def test_success_returning_wrong_uuid_cannot_commit_result_or_replace_binding(self) -> None:
        job_id = self.enqueue(1)
        adapter = ObservingClaudeAdapter(self.path, outcome="wrong_result")
        worker = self.worker(adapter)
        worker.run_cycle()

        self.assert_uncertain_and_not_replayed(worker, adapter, job_id)
        native = self.assert_binding_visible_before_invocation(adapter)
        job = worker.state.get_provider_job(job_id)
        self.assertEqual(worker.state.get_session(job.session_id).provider_session_id, native)


if __name__ == "__main__":
    unittest.main()
