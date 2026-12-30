"""Real owned subprocess + worker + SQLite; no native model or network."""

from __future__ import annotations

import io
import json
import logging
import sqlite3
import unittest
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from hermes_codex_router import diagnostic_log
from hermes_codex_router.claude_correction_state import ClaudeCorrectionState
from hermes_codex_router.claude_corrections import ClaudeCorrectionInput, ClaudeInputFrame
from hermes_codex_router.claude_event_shape import claude_event_shape
from hermes_codex_router.controller_commands import ControllerCommandOrchestrator
from hermes_codex_router.external_runtime import ExternalCliAdapter
from hermes_codex_router.root_blockers import persistent_root_blocker
from tests import test_claude_native_worker as fixtures
from tests.delivery_fixture import complete_final_delivery
from tests.test_claude_stream_stability import (
    image_events,
    permission_denial,
    usage_credit_message,
    usage_credit_refusal,
)
from tests.test_external_runtime import fictional_claude_source


class ClaudeCorrectionWorkerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = fixtures.ClaudeNativeWorkerTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.fixture.config = replace(self.fixture.fixture.config, claude_stream_input=True)
        self.enterContext(
            patch.dict(
                "os.environ",
                {
                    "ANTHROPIC_BASE_URL": "http://127.0.0.1:8317",
                    "ANTHROPIC_AUTH_TOKEN": "example",
                },
                clear=True,
            )
        )

    def adapter(
        self,
        *,
        late: bool = False,
        missing: bool = False,
        extra: str = "",
        blocked: bool = False,
        accept_child: bool = True,
    ) -> ExternalCliAdapter:
        return self.script_adapter(
            "def result(text): emit(dict(type='result',subtype='success',is_error=False,session_id=native,result=text))\n"
            "if '--input-format' not in sys.argv:\n    result('Ordinary answer');sys.exit(0)\n"
            "first=json.loads(sys.stdin.readline());emit(dict(first,isReplay=True))\n"
            + (
                "result('Ordinary answer');assert sys.stdin.read()=='';sys.exit(0)\n"
                if not accept_child
                else ""
            )
            + "child=json.loads(sys.stdin.readline())\n"
            + ("result('First answer')\n" if late else "")
            + ("" if missing else "emit(dict(child,isReplay=True))\n")
            + ("import time;time.sleep(30)\n" if blocked else "")
            + ("" if missing else "result('Correction answer')\n")
            + ("sys.exit(0)\n" if missing else "assert sys.stdin.read()==''\n")
            + extra
        )

    def script_adapter(self, script: str) -> ExternalCliAdapter:
        executable = self.fixture.root / "fictional-provider"
        source = fictional_claude_source(
            "import json,os,sys,uuid\n"
            "native=next(sys.argv[sys.argv.index(flag)+1] for flag in ('--session-id','--resume') if flag in sys.argv)\n"
            "def emit(value): print(json.dumps(value),flush=True)\n" + script
        )
        # Add the streamed-input declarations to the fictional --help reply.
        source = source.replace(
            "if sys.argv[1:] == ['--help']:\n",
            "if sys.argv[1:] == ['--help']:\n    print('  --input-format <format>  Values: stream-json\\n  --replay-user-messages  Replay processed input')\n",
        )
        executable.write_text(source)
        executable.chmod(0o700)
        return ExternalCliAdapter("claude", executable=str(executable))

    def worker(self, adapter: ExternalCliAdapter):
        return self.fixture.worker(adapter)  # type: ignore[arg-type]

    def test_cancelled_typed_refusal_publishes_one_failure_notice(self) -> None:
        parent = self.fixture.enqueue(1)
        denial_json = json.dumps(permission_denial("example-input"))
        adapter = self.script_adapter(
            "frame=json.loads(sys.stdin.readline())\n"
            "def lifecycle(state):emit(dict(type='command_lifecycle',session_id=native,"
            "command_uuid=frame['uuid'],state=state,uuid=str(uuid.uuid4())))\n"
            "lifecycle('queued');lifecycle('started');emit(dict(frame,isReplay=True))\n"
            f"denial=json.loads({denial_json!r})\n"
            "emit(dict(denial,session_id=native,user_message_uuid=frame['uuid'],"
            "user_message_uuids=[frame['uuid']]))\n"
            "lifecycle('cancelled');sys.exit(1)\n"
        )
        worker = self.worker(adapter)
        self.assertTrue(worker.run_cycle())
        state = worker.state
        job = state.get_provider_job(parent)
        self.assertEqual((job.status, job.error_code), ("failed", "claude_provider_access_denied"))
        self.assertEqual(job.attempt_count, 1)
        self.fixture.assert_no_result(state, parent)
        self.assertIsNone(persistent_root_blocker(state._connection, topic_id=job.topic_id))
        self.assertFalse(worker.run_cycle())
        outbox = state.get_telegram_outbox_for_job(parent)
        assert outbox is not None
        parts = state.get_telegram_outbox_parts(outbox.outbox_id)
        self.assertEqual(len(parts), 1)
        self.assertIn("HTTP 403", parts[0].telegram_html)
        self.assertNotIn("Example organization", parts[0].telegram_html)

    def test_cancelled_model_refusal_fails_without_pause_and_names_the_choice(self) -> None:
        # Reduced from an observed CPA route: the selected model needs usage
        # credits, so the first request returns 429 before any model output.
        parent = self.fixture.enqueue(1)
        refusal_json = json.dumps(usage_credit_refusal("example-input"))
        synthetic_json = json.dumps(usage_credit_message("example-input"))
        adapter = self.script_adapter(
            "frame=json.loads(sys.stdin.readline())\n"
            "def lifecycle(state):emit(dict(type='command_lifecycle',session_id=native,"
            "command_uuid=frame['uuid'],state=state,uuid=str(uuid.uuid4())))\n"
            "lifecycle('queued');lifecycle('started');emit(dict(frame,isReplay=True))\n"
            "bound=dict(session_id=native,user_message_uuid=frame['uuid'],"
            "user_message_uuids=[frame['uuid']])\n"
            f"emit(dict(json.loads({synthetic_json!r}),**bound))\n"
            f"emit(dict(json.loads({refusal_json!r}),**bound))\n"
            "lifecycle('cancelled');sys.exit(1)\n"
        )
        worker = self.worker(adapter)
        self.assertTrue(worker.run_cycle())
        state = worker.state
        job = state.get_provider_job(parent)
        self.assertEqual((job.status, job.error_code), ("failed", "claude_model_unavailable"))
        self.fixture.assert_no_result(state, parent)
        self.assertIsNone(persistent_root_blocker(state._connection, topic_id=job.topic_id))
        outbox = state.get_telegram_outbox_for_job(parent)
        assert outbox is not None
        parts = state.get_telegram_outbox_parts(outbox.outbox_id)
        self.assertEqual(len(parts), 1)
        self.assertIn("/model", parts[0].telegram_html)
        self.assertNotIn("Итог неизвестен", parts[0].telegram_html)
        # The provider's own sentence, without the CLI's wrapper (ADR 0122, 0124).
        reason = "Usage credits are required for this model."
        self.assertIn(f"«{reason}»", parts[0].telegram_html)
        self.assertNotIn("API Error", parts[0].telegram_html)
        self.assertEqual(job.error_detail, reason)
        outcome = state.model_outcomes(job.agent_id)[job.model]
        self.assertEqual((outcome.state, outcome.reason), ("refused", reason))
        # One model refusal is a request refusal, not a provider outage.
        self.assertNotEqual(worker._provider_state, "unavailable")

    def test_cancelled_after_read_work_keeps_unknown_and_blocks_replay(self) -> None:
        parent = self.fixture.enqueue(1)
        read, _, _ = image_events()
        adapter = self.script_adapter(
            "frame=json.loads(sys.stdin.readline())\n"
            "def lifecycle(state):emit(dict(type='command_lifecycle',session_id=native,"
            "command_uuid=frame['uuid'],state=state,uuid=str(uuid.uuid4())))\n"
            "lifecycle('queued');lifecycle('started');emit(dict(frame,isReplay=True))\n"
            f"emit(dict(json.loads({json.dumps(read)!r}),session_id=native))\n"
            "lifecycle('cancelled');sys.exit(1)\n"
        )
        # The text-only worker rejects the observed tool action, and cannot
        # settle this stream as a terminal provider refusal.
        worker = self.worker(adapter)
        self.assertTrue(worker.run_cycle())
        state = worker.state
        job = state.get_provider_job(parent)
        self.assertEqual(job.status, "indeterminate")
        self.assertEqual(job.attempt_count, 1)
        self.assertIsNotNone(persistent_root_blocker(state._connection, topic_id=job.topic_id))
        self.assertFalse(worker.run_cycle())

    def test_refused_synthetic_event_keeps_full_label_only_detail_in_the_job(self) -> None:
        """The whole path: owned process, reader, worker, saved job, process log."""
        # One correction is the case shared by builds with and without serial input.
        for corrections in (0, 1):
            with self.subTest(corrections=corrections):
                self.setUp()
                self.check_refused_synthetic_event(corrections)

    def check_refused_synthetic_event(self, corrections: int) -> None:
        identity = "00000000-0000-4000-8000-000000000001"
        private = "Example private value /home/example/private ExampleSecretTool"
        tools = ["Agent", "Bash", "Read", "Skill", "Task", "ExampleSecretTool"]
        event = {
            "type": "user",
            "isSynthetic": True,
            "parent_tool_use_id": None,
            "session_id": "replaced by the fictional process",
            "uuid": identity,
            "message": {"role": "user", "content": [{"type": "text", "text": private}]},
            "example_private_key": private,
            "tools": tools,
            **dict.fromkeys(tools, private),
            # Enough known keys to reach the key limit of the event shape.
            **dict.fromkeys(
                (
                    "apiKeySource",
                    "cause",
                    "claude_code_version",
                    "compact_metadata",
                    "cwd",
                    "mcp_servers",
                    "model",
                    "output_style",
                    "permissionMode",
                    "structured_output",
                    "timestamp",
                    "tool_use_result",
                ),
                private,
            ),
        }
        stream = io.StringIO()
        handler = diagnostic_log.DiagnosticHandler(stream)
        logger = logging.getLogger(diagnostic_log.LOGGER_NAME)
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        inputs = 1 + corrections
        jobs = [self.fixture.enqueue(index) for index in range(1, inputs + 1)]
        parent = jobs[0]
        worker = self.worker(
            self.script_adapter(
                f"frames=[json.loads(sys.stdin.readline()) for _ in range({inputs})]\n"
                "for frame in frames: emit(dict(frame,isReplay=True))\n"
                "emit(dict(type='system',subtype='compact_boundary',session_id=native,"
                "uuid=str(uuid.uuid4())))\n"
                # Bookkeeping that claims our own input identity stays refused.
                f"emit(dict(json.loads({json.dumps(event)!r}),session_id=native,"
                "uuid=frames[0]['uuid']))\n"
                "sys.stdin.read()\n"
            )
        )
        self.assertTrue(worker.run_cycle())
        state = worker.state
        job = state.get_provider_job(parent)
        # Refusal, uncertainty and the ban on replay are unchanged.
        self.assertEqual((job.status, job.attempt_count), ("indeterminate", 1))
        self.fixture.assert_no_result(state, parent)
        self.assertIsNotNone(persistent_root_blocker(state._connection, topic_id=job.topic_id))
        # Complete to the closing bracket: no handler or limit cut the labels off.
        self.assertEqual(
            job.error_detail,
            f"claude synthetic user event is unverified [{claude_event_shape(event)} "
            f"input inputs={inputs} receipts={inputs} results=0]",
        )
        for saved in map(state.get_provider_job, jobs):
            self.assertEqual((saved.status, saved.attempt_count), ("indeterminate", 1))
            for value in ("private", "/home", identity, *tools):
                self.assertNotIn(value, saved.error_detail or "")
        # The process log, runtime events and Telegram notice carry no event data.
        events = "\n".join(
            row[0] for row in state._connection.execute("SELECT detail FROM runtime_events")
        )
        self.assertIn(f"{job.error_class}:{job.error_code}", events)
        outbox = state.get_telegram_outbox_for_job(parent)
        assert outbox is not None
        notice = "".join(
            part.telegram_html for part in state.get_telegram_outbox_parts(outbox.outbox_id)
        )
        for surface in (job.error_detail or "", stream.getvalue(), events, notice):
            for value in ("private", "/home", "ExampleSecretTool", identity):
                self.assertNotIn(value, surface)
        for surface in (stream.getvalue(), events, notice):
            self.assertNotIn("compact_boundary", surface)
        self.assertNotRegex(job.error_detail or "", r"[0-9a-f]{8}-[0-9a-f]{4}-")
        self.assertFalse(worker.run_cycle())

    def serial_adapter(self, *, missing=False, late=False, blocked=False):
        return self.script_adapter(
            "def result(text): emit(dict(type='result',subtype='success',is_error=False,session_id=native,result=text))\n"
            "for _ in range(2): emit(dict(json.loads(sys.stdin.readline()),isReplay=True))\n"
            "last=json.loads(sys.stdin.readline())\n"
            + ("result('First answer')\n" if late else "")
            + ("sys.exit(0)\n" if missing else "emit(dict(last,isReplay=True))\n")
            + ("import time; time.sleep(30)\n" if blocked else "")
            + "result('Correction answer')\nassert sys.stdin.read()==''\n"
        )

    def test_serial_corrections_one_result_owner_or_no_replay_on_lost_last_echo(self) -> None:
        for late in (False, True):
            for missing in (False, True):
                with self.subTest(late=late, missing=missing):
                    self.setUp()
                    jobs = [self.fixture.enqueue(i) for i in range(1, 4)]
                    worker = self.worker(self.serial_adapter(missing=missing, late=late))
                    state = worker.state
                    self.assertTrue(worker.run_cycle())
                    self.assertFalse(worker.run_cycle())
                    self.assertEqual(
                        [state.get_provider_job(j).attempt_count for j in jobs], [1] * 3
                    )
                    self.assertEqual(
                        [state.get_provider_job(j).status for j in jobs],
                        ["indeterminate"] * 3
                        if missing
                        else ["result_ready", "completed", "completed"],
                    )
                    rows = state._connection.execute(
                        "SELECT child_job_id,receipt_terminal FROM claude_input_children ORDER BY rowid"
                    ).fetchall()
                    self.assertEqual(
                        [tuple(r) for r in rows],
                        [(jobs[1], 1), (jobs[2], None if missing else 1 + late)],
                    )
                    if not missing:
                        text = state.get_provider_result(jobs[0]).visible_response
                        self.assertEqual("First answer" in text, late)
                        self.assertIn("Correction answer", text)
                        self.assertEqual(
                            state._connection.execute(
                                "SELECT count(*) FROM telegram_outbox"
                            ).fetchone()[0],
                            1,
                        )
                    assert worker.adapter
                    self.assertIsNone(worker.adapter._active_process)

    def test_current_and_late_native_results_settle_exact_child_and_one_outbox(self) -> None:
        for late in (False, True):
            with self.subTest(late=late):
                self.setUp()
                parent, child, tail = [self.fixture.enqueue(i) for i in (1, 2, 3)]
                worker = self.worker(self.adapter(late=late))
                self.assertTrue(worker.run_cycle())
                state = worker.state
                self.assertEqual(state.get_provider_job(parent).status, "result_ready")
                self.assertEqual(state.get_provider_job(child).status, "completed")
                self.assertEqual(state.get_provider_job(tail).status, "queued")
                run = state._connection.execute(
                    "SELECT * FROM claude_input_runs WHERE parent_job_id=?", (parent,)
                ).fetchone()
                self.assertEqual(run["terminal_count"], 2 if late else 1)
                saved_child = ClaudeCorrectionState(state._connection).children(parent)[0]
                assert saved_child is not None
                self.assertEqual(
                    saved_child["receipt_terminal"],
                    2 if late else 1,
                )
                self.assertIn(
                    "Correction answer", state.get_provider_result(parent).visible_response
                )
                self.assertEqual(
                    state._connection.execute("SELECT COUNT(*) FROM telegram_outbox").fetchone()[0],
                    1,
                )
                self.assertEqual(
                    state._connection.execute(
                        "SELECT COUNT(*) FROM provider_job_inputs"
                    ).fetchone()[0],
                    3,
                )
                self.assertFalse(worker.run_cycle())

    def test_status_uses_the_joint_turn_even_when_the_latest_input_is_a_correction(self) -> None:
        parent, child, last = [self.fixture.enqueue(i) for i in (1, 2, 3)]
        worker = self.worker(
            self.script_adapter("""
first=json.loads(sys.stdin.readline());emit(dict(first,isReplay=True))
for _ in range(2): emit(dict(json.loads(sys.stdin.readline()),isReplay=True))
usage=dict(input_tokens=100,cache_read_input_tokens=24000,cache_creation_input_tokens=900,output_tokens=600)
msg=dict(id='msg_a',model='example-model',content=[dict(type='text',text='Done')],usage=usage)
emit(dict(type='assistant',session_id=native,uuid=str(uuid.uuid4()),parent_tool_use_id=None,message=msg))
emit(dict(type='result',subtype='success',is_error=False,session_id=native,result='Done',
          modelUsage={'example-model':dict(contextWindow=200000)}))
assert sys.stdin.read()==''
""")
        )
        self.assertTrue(worker.run_cycle())
        state = worker.state
        self.assertEqual(state.get_provider_job(child).status, "completed")
        self.assertEqual(state.get_provider_job(last).status, "completed")
        topic = state.get_topic(state.get_provider_job(parent).topic_id)
        status = ControllerCommandOrchestrator(worker.config, state).status(topic, None).text
        self.assertIn(
            "87.2% (≈174,400 tokens)", state.get_telegram_outbox_for_job(parent).telegram_html
        )
        self.assertIn("25k (last request)", status)
        self.assertIn("87.2% (≈174,400 tokens)", status)

    def test_consecutive_corrections_keep_fifo_across_delivery_and_restart(self) -> None:
        jobs = [self.fixture.enqueue(i) for i in (1, 2, 3, 4)]
        for index in (0, 2):
            worker = self.worker(self.adapter(late=True))
            state = worker.state
            self.assertTrue(worker.run_cycle())
            parent, child = jobs[index : index + 2]
            binding = ClaudeCorrectionState(state._connection).children(parent)[0]
            assert binding is not None
            self.assertEqual(binding["child_job_id"], child)
            self.assertEqual(state.get_provider_job(child).status, "completed")
            self.assertFalse(worker.run_cycle())
            outbox = state.lease_telegram_outbox("claude", "example-sender")
            assert outbox and outbox.lease_token
            self.assertEqual(outbox.job_id, parent)
            complete_final_delivery(
                state, outbox.outbox_id, outbox.lease_token, telegram_message_id=301 + index
            )
        self.assertFalse(worker.run_cycle())
        self.assertEqual([state.get_provider_job(job).attempt_count for job in jobs], [1] * 4)
        self.assertEqual(
            state._connection.execute("SELECT count(*) FROM telegram_outbox").fetchone()[0], 2
        )

    def test_missing_processed_receipt_retains_both_inputs_without_replay(self) -> None:
        parent, child = [self.fixture.enqueue(i) for i in (1, 2)]
        worker = self.worker(self.adapter(late=True, missing=True))
        self.assertTrue(worker.run_cycle())
        self.assertEqual(worker.state.get_provider_job(parent).status, "indeterminate")
        self.assertEqual(worker.state.get_provider_job(child).status, "indeterminate")
        self.assertIsNotNone(
            persistent_root_blocker(
                worker.state._connection, topic_id=worker.state.get_provider_job(parent).topic_id
            )
        )
        self.assertFalse(worker.run_cycle())

    def test_child_receipt_persistence_fault_terminates_process_and_preserves_uncertainty(
        self,
    ) -> None:
        parent, child = [self.fixture.enqueue(i) for i in (1, 2)]
        adapter = self.adapter()
        worker = self.worker(adapter)
        original = ClaudeCorrectionState.receipt

        def fail(store, parent_id, token, identifier, boundary):
            run = store.db.execute(
                "SELECT initial_input_uuid FROM claude_input_runs WHERE parent_job_id=?",
                (parent_id,),
            ).fetchone()
            if run[0] != identifier:
                raise RuntimeError("Example persistence fault")
            return original(store, parent_id, token, identifier, boundary)

        with patch.object(ClaudeCorrectionState, "receipt", new=fail):
            self.assertTrue(worker.run_cycle())
        self.assertIsNone(adapter._active_process)
        self.assertEqual(worker.state.get_provider_job(parent).status, "indeterminate")
        self.assertEqual(worker.state.get_provider_job(child).status, "indeterminate")

    def test_claim_is_durable_before_first_correction_byte(self) -> None:
        parent, child = [self.fixture.enqueue(i) for i in (1, 2)]
        worker = self.worker(self.adapter())
        original = ClaudeInputFrame.encode
        observed = []

        def encode(frame):
            row = ClaudeCorrectionState(worker.state._connection).pending_child(parent)
            if row is not None and row["input_uuid"] == frame.uuid:
                observed.append(worker.state.get_provider_job(child).status)
            return original(frame)

        with patch.object(ClaudeInputFrame, "encode", new=encode):
            worker.run_cycle()
        self.assertEqual(observed, ["executing"])

    def test_correction_waiting_in_the_batch_window_is_admitted_after_it(self) -> None:
        parent, child = [self.fixture.enqueue(i) for i in (1, 2)]
        worker = self.worker(self.adapter())
        # Hub keeps a fresh message queued until its batching deadline; a poll
        # during that window must wait instead of closing correction admission.
        deadline = (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat()
        with worker.state._connection:
            worker.state._connection.execute(
                "UPDATE provider_jobs SET next_attempt_at=? WHERE job_id=?", (deadline, child)
            )
        worker.run_cycle()
        row = ClaudeCorrectionState(worker.state._connection).children(parent)[0]
        assert row is not None
        self.assertEqual(row["child_job_id"], child)
        self.assertEqual(worker.state.get_provider_job(parent).status, "result_ready")

    def test_default_keeps_correction_queued(self) -> None:
        self.fixture.fixture.config = replace(
            self.fixture.fixture.config, claude_stream_input=False
        )
        parent, child = [self.fixture.enqueue(i) for i in (1, 2)]
        worker = self.worker(self.adapter())
        worker.run_cycle()
        self.assertEqual(worker.state.get_provider_job(parent).status, "result_ready")
        self.assertEqual(worker.state.get_provider_job(child).status, "queued")

    def test_nonzero_exit_after_results_does_not_confirm_child(self) -> None:
        parent, child = [self.fixture.enqueue(i) for i in (1, 2)]
        worker = self.worker(self.adapter(extra="sys.exit(7)\n"))
        worker.run_cycle()
        self.assertEqual(worker.state.get_provider_job(parent).status, "indeterminate")
        self.assertEqual(worker.state.get_provider_job(child).status, "indeterminate")

    def test_unreserved_admission_fault_preserves_parent_and_fifo(self) -> None:
        for failure in ("root", "database"):
            with self.subTest(failure=failure):
                self.setUp()
                parent, child = [self.fixture.enqueue(i) for i in (1, 2)]
                worker = self.worker(self.adapter(accept_child=False))
                target = (
                    "hermes_codex_router.worker_claude_corrections.revalidate_worker_execution_root"
                    if failure == "root"
                    else "hermes_codex_router.claude_correction_state.ClaudeCorrectionState.claim"
                )
                with patch(
                    target, side_effect=sqlite3.OperationalError("Example admission failure")
                ) as failed:
                    worker.run_cycle()
                self.assertEqual(failed.call_count, 1)
                self.assertEqual(worker.state.get_provider_job(parent).status, "result_ready")
                saved = worker.state.get_provider_job(child)
                self.assertEqual((saved.status, saved.attempt_count), ("queued", 0))

    def test_mid_turn_model_selection_does_not_invalidate_original_result(self) -> None:
        parent = self.fixture.enqueue(1)
        worker = self.worker(self.adapter(accept_child=False))
        original = ClaudeCorrectionInput.observe

        def change(channel, event):
            retain = original(channel, event)
            if event.get("isReplay") is True:
                with worker.state._connection:
                    worker.state._connection.execute(
                        "UPDATE agent_sessions SET model='other-model',effort='low'"
                    )
            return retain

        with patch.object(ClaudeCorrectionInput, "observe", new=change):
            worker.run_cycle()
        self.assertEqual(worker.state.get_provider_job(parent).status, "result_ready")

    def test_admission_commit_ambiguity_cannot_fall_back_to_fifo(self) -> None:
        parent, child = [self.fixture.enqueue(i) for i in (1, 2)]
        worker = self.worker(self.adapter())
        transaction = worker.state._immediate_transaction
        injected = []

        @contextmanager
        def ambiguous_commit():
            with transaction():
                yield
            if not injected and ClaudeCorrectionState(worker.state._connection).pending_child(
                parent
            ):
                injected.append(True)
                raise RuntimeError("Example error after reservation committed")

        with patch.object(worker.state, "_immediate_transaction", new=ambiguous_commit):
            worker.run_cycle()
        self.assertEqual(injected, [True])
        self.assertEqual(worker.state.get_provider_job(parent).status, "indeterminate")
        self.assertEqual(worker.state.get_provider_job(child).status, "indeterminate")

    def test_second_reservation_failure_distinguishes_rollback_from_lost_commit_reply(self) -> None:
        for committed in (False, True):
            with self.subTest(committed=committed):
                self.setUp()
                parent, first, second = [self.fixture.enqueue(i) for i in (1, 2, 3)]
                worker = self.worker(self.adapter())
                state = worker.state
                store = ClaudeCorrectionState(state._connection)
                transaction = state._immediate_transaction
                injected = []

                @contextmanager
                def fail_second():
                    failed = False
                    with transaction():
                        yield
                        if not injected and len(store.children(parent)) == 2:
                            injected.append(True)
                            failed = True
                            if not committed:
                                raise RuntimeError("Example rollback")
                    if failed:
                        raise RuntimeError("Example lost commit reply")

                # Poll after the first receipt, before the result can close the stream.
                observe = ClaudeCorrectionInput.observe

                def poll_after_receipt(channel, event):
                    retain = observe(channel, event)
                    if len(channel.receipts) == 2 and not injected:
                        channel.poll()
                    return retain

                with (
                    patch.object(state, "_immediate_transaction", new=fail_second),
                    patch.object(ClaudeCorrectionInput, "observe", new=poll_after_receipt),
                ):
                    self.assertTrue(worker.run_cycle())
                self.assertEqual(injected, [True])
                self.assertEqual(
                    [state.get_provider_job(job).status for job in (parent, first, second)],
                    ["indeterminate"] * 3 if committed else ["result_ready", "completed", "queued"],
                )
                self.assertEqual(state.get_provider_job(second).attempt_count, int(committed))

    def test_stop_after_child_receipt_requires_established_session(self) -> None:
        for established in (False, True):
            with self.subTest(established=established):
                self.setUp()
                if established:
                    self.fixture.enqueue(1)
                    initial = self.fixture.worker(
                        fixtures.ObservingClaudeAdapter(self.fixture.path)
                    )
                    initial.config = replace(initial.config, claude_stream_input=False)
                    self.assertTrue(initial.run_cycle())
                    outbox = initial.state.lease_telegram_outbox("claude", "example-sender")
                    assert outbox and outbox.lease_token
                    complete_final_delivery(
                        initial.state, outbox.outbox_id, outbox.lease_token, telegram_message_id=201
                    )
                parent, child, last = [self.fixture.enqueue(i) for i in (2, 3, 4)]
                adapter = self.serial_adapter(blocked=True)
                worker = self.worker(adapter)
                original = ClaudeCorrectionInput.observe

                def stop(channel, event):
                    retain = original(channel, event)
                    saved = ClaudeCorrectionState(worker.state._connection).children(parent)
                    if (
                        len(saved) == 2
                        and len(channel.receipts) == 3
                        and event.get("isReplay") is True
                    ):
                        job = worker.state.get_provider_job(parent)
                        worker.state.request_emergency_stop(
                            topic_id=job.topic_id,
                            chat_id=job.chat_id,
                            message_id=99,
                            target_agent_id="claude",
                        )
                        adapter.interrupt()
                    return retain

                with patch.object(ClaudeCorrectionInput, "observe", new=stop):
                    self.assertTrue(worker.run_cycle())
                expected = "cancelled" if established else "indeterminate"
                outcome = worker.state.get_provider_job(parent)
                self.assertEqual(
                    outcome.status, expected, (outcome.error_code, outcome.error_detail)
                )
                self.assertEqual(worker.state.get_provider_job(child).status, expected)
                self.assertEqual(worker.state.get_provider_job(last).status, expected)
                self.assertIsNone(adapter._active_process)

    def test_restart_recovers_saved_aggregate_without_another_invocation(self) -> None:
        parent, child, last = [self.fixture.enqueue(i) for i in (1, 2, 3)]
        adapter = self.serial_adapter(late=True)
        worker = self.worker(adapter)
        with patch.object(
            worker.state,
            "commit_provider_result",
            side_effect=RuntimeError("Example local commit fault"),
        ):
            self.assertTrue(worker.run_cycle())
        self.assertEqual(worker.state.get_provider_job(parent).status, "executing")
        self.assertEqual(worker.state.get_provider_job(child).status, "executing")
        with worker.state._connection:
            worker.state._connection.execute(
                "UPDATE provider_jobs SET lease_expires_at=? WHERE status='executing'",
                ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),),
            )
        with patch.object(adapter, "run_turn", side_effect=AssertionError("no replay")):
            self.assertTrue(worker.run_cycle())
        self.assertEqual(worker.state.get_provider_job(parent).status, "result_ready")
        self.assertEqual(worker.state.get_provider_job(child).status, "completed")
        self.assertEqual(worker.state.get_provider_job(last).status, "completed")
        self.assertIn("First answer", worker.state.get_provider_result(parent).visible_response)
        self.assertIn(
            "Correction answer", worker.state.get_provider_result(parent).visible_response
        )


if __name__ == "__main__":
    unittest.main()
