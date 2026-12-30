"""Reduced offline Claude Code 2.1.357 and 2.1.358 continuation streams."""

from __future__ import annotations

import json
import unittest

from hermes_codex_router.agent_mail import extract_letter
from hermes_codex_router.claude_corrections import ClaudeCorrectionInput, ClaudeInputFrame
from hermes_codex_router.claude_stream import ClaudeStreamError
from hermes_codex_router.reply_choices import extract_reply_choices
from hermes_codex_router.session_handoff import extract_handoff
from hermes_codex_router.state_errors import StateError
from tests import test_claude_correction_worker as worker
from tests import test_claude_host_images as images
from tests import test_claude_stream_stability as stream

BOUNDARY = "\n\n[Продолжение ответа Claude]\n\n"
COMBINED = f"Example partial{BOUNDARY}Example complete"
CUT = (
    "Your response above was cut off mid-stream. Resume directly from where it stops — "
    "no apology, no recap. If none of it survived, answer the request from the start."
)
LIMIT = (
    "Output token limit hit. Resume directly — no apology, no recap of what you were "
    "doing. Pick up mid-thought if that is where the cut happened. "
    "Break remaining work into smaller pieces."
)


def continuation(identifier: str, text: str = CUT) -> list[dict]:
    binding = {"user_message_uuid": identifier, "user_message_uuids": [identifier]}

    def answer(request: str, value: str) -> dict:
        return stream.native_event(
            "assistant",
            parent_tool_use_id=None,
            message={
                "id": request,
                "role": "assistant",
                "type": "message",
                "model": "claude-opus-5-5",
                "stop_reason": None,
                "content": [{"type": "text", "text": value}],
            },
        )

    return [
        {**answer("msg_example", "Example partial"), **binding},
        stream.native_event(
            "user",
            parent_tool_use_id=None,
            isSynthetic=True,
            timestamp="2026-01-01T00:00:00.123Z",
            message={"role": "user", "content": [{"type": "text", "text": text}]},
        ),
        answer("msg_more", "Example complete"),
        stream.native_event(
            "result",
            subtype="success",
            is_error=False,
            num_turns=2,
            stop_reason="end_turn",
            terminal_reason="completed",
            result="Example complete",
            **binding,
        ),
    ]


class ClaudeStreamContinuationTests(unittest.TestCase):
    def test_native_recovery_is_neither_input_nor_completion(self) -> None:
        for text in (CUT, LIMIT):
            with self.subTest(text=text):
                s = stream.ClaudeStreamStabilityTests()
                s.setUp()
                s.begin()
                first, note, reply, result = continuation(s.identifier, text)
                s.feed(first, note)
                self.assertEqual(s.receipts, [s.identifier])
                self.assertFalse(s.reader.terminal_seen)
                s.channel.callbacks.claim = lambda: self.fail("keep new work queued")
                self.assertIsNone(s.channel.poll())
                s.feed(reply, result, s.lifecycle("completed"))
                self.assertEqual(s.finish(), COMBINED)
                self.assertEqual(s.receipts, [s.identifier])

    def recovered(self, prefix: str, tail: str) -> str:
        s = stream.ClaudeStreamStabilityTests()
        s.setUp()
        items = []
        s.reader.on_visible_assistant = items.append
        s.begin()
        first, note, reply, result = continuation(s.identifier)
        first["message"]["content"][0]["text"] = prefix
        reply["message"]["content"][0]["text"] = result["result"] = tail
        s.feed(first, note, reply, result, s.lifecycle("completed"))
        answer = s.finish()
        self.assertEqual(s.channel.results[0]["result"], tail)
        self.assertEqual([(i.text, i.interim) for i in items], [(prefix, False), (tail, False)])
        return answer

    def test_split_response_is_retained_once_without_guessing_overlap(self) -> None:
        self.assertEqual(self.recovered(" Начало \n", "\nконец. "), f"Начало{BOUNDARY}конец.")
        self.assertEqual(self.recovered("abc def", "def ghi"), f"abc def{BOUNDARY}def ghi")
        self.assertEqual(self.recovered(" abc \n", "\nabc "), "abc")
        self.assertEqual(self.recovered(" abc \n", "abc def"), "abc def")
        with self.assertRaises(ClaudeStreamError):
            self.recovered("prefix", "\n ")

    def test_an_opening_after_tool_work_is_shown_before_the_final_answer(self) -> None:
        s = stream.ClaudeStreamStabilityTests()
        s.setUp()
        items = []
        s.reader.on_visible_assistant = items.append
        s.begin()
        read, image, _ = stream.image_events()
        first, note, reply, result = continuation(s.identifier)
        s.feed(read, image, first, note, reply, result, s.lifecycle("completed"))
        self.assertEqual(s.finish(), "Example complete")
        self.assertEqual([i.text for i in items if i.interim], ["Example partial"])

    def test_split_text_cannot_create_controls_or_mail_but_a_full_restart_keeps_them(self) -> None:
        for marker in ("[[handoff]]", "[[choices: A | B]]", "[[letter: a-0123456789 | a.md]]"):
            with self.subTest(marker=marker):
                # Two opposite fence boundaries would turn a quoted example into a command.
                answer = self.recovered("Example\n~~~", f"~~~\n{marker}\n ")
                self.assertIn(marker, answer)
                self.assertIsNone(extract_letter(answer).directive)
                self.assertIsNone(extract_handoff(answer))
                self.assertFalse(extract_reply_choices(answer)[1])
                fresh = f"Example complete\n{marker}"
                self.assertEqual(self.recovered("Example", fresh), fresh)

    def test_split_result_must_fit_the_existing_visible_limit(self) -> None:
        with self.assertRaises(ClaudeStreamError):
            self.recovered("a" * 100_000, "b" * 100_000)

    def test_an_unproven_reminder_joins_nothing_and_a_borrowed_identity_fails(self) -> None:
        for case in (
            "replay",
            "plain",
            "extra",
            "suffix",
            "extra_block",
            "foreign",
            "bad_time",
            "input_uuid",
            "previous_uuid",
            "command_uuid",
            "foreign_assistant",
            "unbound",
            "child_assistant",
            "error",
            "tool",
            "earlier_tool",
            "earlier_response",
            "finalized_response",
            "unknown_model",
            "pending",
            "displaced",
            "duplicate",
            "early",
        ):
            with self.subTest(case=case):
                s = stream.ClaudeStreamStabilityTests()
                s.setUp()
                queued = s.lifecycle("queued")
                s.feed(queued, s.lifecycle("started"))
                if case != "early":
                    s.feed(s.replay())
                first, note, *_ = continuation(s.identifier)
                note.update(
                    {
                        "replay": {"isReplay": True},
                        "plain": {"isSynthetic": False},
                        "extra": {"hook_feedback": {}},
                        "foreign": {"session_id": stream.FOREIGN},
                        "bad_time": {"timestamp": "private"},
                        "input_uuid": {"uuid": s.identifier},
                        "previous_uuid": {"uuid": first["uuid"]},
                        "command_uuid": {"uuid": queued["uuid"]},
                    }.get(case, {})
                )
                first.update(
                    {
                        "foreign_assistant": {"user_message_uuid": stream.FOREIGN},
                        "unbound": {"user_message_uuids": []},
                        "child_assistant": {"parent_tool_use_id": "child"},
                        "error": {"is_api_error_message": True},
                    }.get(case, {})
                )
                if case == "earlier_tool":
                    s.feed(stream.image_events()[0])
                if case == "earlier_response":
                    s.feed(continuation(s.identifier)[0])
                if case == "finalized_response":
                    first["message"]["stop_reason"] = "end_turn"
                if case == "unknown_model":
                    first["message"].pop("model")
                if case == "tool":
                    first["message"]["content"] = [{"type": "tool_use", "name": "Example"}]
                if case == "suffix":
                    note["message"]["content"][0]["text"] += " private"
                if case == "extra_block":
                    note["message"]["content"].append({"type": "text", "text": "private"})
                if case == "pending":
                    s.channel.callbacks.claim = lambda: ClaudeInputFrame(
                        stream.FOREIGN, stream.SESSION, "Example correction"
                    )
                    self.assertIsNotNone(s.channel.poll())
                s.feed(first)
                if case == "displaced":
                    s.feed(stream.native_event("system"))
                if case not in ("replay", "plain", "foreign", "input_uuid", "duplicate"):
                    # Unknown CLI wording is skipped, never used as evidence.
                    receipts = list(s.receipts)
                    s.feed(note)
                    self.assertFalse(s.channel.continuation.active)
                    self.assertEqual(s.receipts, receipts)
                    self.assertFalse(s.reader.terminal_seen)
                    with self.assertRaises(ClaudeStreamError):
                        s.finish()
                    continue
                with self.assertRaises(ClaudeStreamError) as rejected:
                    s.feed(note)
                    if case == "duplicate":
                        s.feed(note)
                self.assertNotIn("private", str(rejected.exception))
                self.assertNotIn(CUT, str(rejected.exception))
                self.assertFalse(s.reader.terminal_seen)

    def test_continuation_cannot_turn_stale_or_missing_evidence_into_success(self) -> None:
        for case in (
            "no_reply",
            "no_result",
            "old_request",
            "old_event",
            "foreign_reply",
            "old_result",
            "foreign_result",
            "wrong_count",
            "unfinished",
            "missing_completion",
            "failed_exit",
            "cancel",
            "duplicate_result",
        ):
            with self.subTest(case=case):
                s = stream.ClaudeStreamStabilityTests()
                s.setUp()
                s.begin()
                first, note, reply, result = continuation(s.identifier)
                s.feed(first, note)
                if case == "old_request":
                    reply["message"]["id"] = first["message"]["id"]
                if case == "old_event":
                    reply["uuid"] = note["uuid"]
                if case == "foreign_reply":
                    reply["user_message_uuid"] = stream.FOREIGN
                result.update(
                    {
                        "old_result": {"result": "Example partial"},
                        "foreign_result": {"user_message_uuids": [stream.FOREIGN]},
                        "wrong_count": {"num_turns": 1},
                        "unfinished": {"stop_reason": "max_tokens"},
                    }.get(case, {})
                )
                with self.assertRaises(ClaudeStreamError):
                    if case != "no_reply":
                        s.feed(reply)
                    if case == "cancel":
                        s.feed(s.lifecycle("cancelled"))
                    if case != "no_result":
                        s.feed(result)
                    if case == "duplicate_result":
                        s.feed(result)
                    if case != "missing_completion":
                        s.feed(s.lifecycle("completed"))
                    s.finish(returncode=int(case == "failed_exit"))

    def test_prior_assistant_or_early_completion_cannot_prove_a_new_result(self) -> None:
        for case in ("prior", "early_completion"):
            with self.subTest(case=case):
                s = stream.ClaudeStreamStabilityTests()
                s.setUp()
                first, note, reply, result = continuation(s.identifier)
                s.feed(s.lifecycle("queued"), s.lifecycle("started"))
                if case == "prior":
                    # The same old request and text reappear under a fresh event UUID.
                    s.feed(continuation(s.identifier)[2])
                s.feed(s.replay(), first)
                with self.assertRaises(ClaudeStreamError):
                    s.feed(note)
                    if case == "early_completion":
                        s.feed(s.lifecycle("completed"))
                    s.feed(reply, result)
                    if case != "early_completion":
                        s.feed(s.lifecycle("completed"))
                    s.finish()
                self.assertEqual(s.channel.results, [])

    def test_no_image_input_or_tool_policy_bypass(self) -> None:
        s = stream.ClaudeStreamStabilityTests()
        s.setUp()
        s.begin()
        first, note, reply, result = continuation(s.identifier)
        s.feed(first, note, *stream.image_events(), reply, result, s.lifecycle("completed"))
        self.assertEqual(s.finish(), COMBINED)
        channel = ClaudeCorrectionInput(
            "Example request", stream.SESSION, images.callbacks([]), (images.image(),)
        )
        for state in ("queued", "started"):
            channel.observe(s.lifecycle(state, command_uuid=channel.initial.uuid))
        channel.observe({**json.loads(channel.initial_data), "isReplay": True})
        first, note, *_ = continuation(channel.initial.uuid)
        channel.observe(first)
        self.assertFalse(channel.observe(note))
        self.assertFalse(channel.continuation.active)

    def test_worker_saves_exactly_one_result_or_keeps_uncertainty_without_replay(self) -> None:
        for case in ("normal", "missing", "prior", "premature"):
            with self.subTest(case=case):
                stale = case != "normal"
                w = worker.ClaudeCorrectionWorkerTests()
                w.setUp()
                self.addCleanup(w.doCleanups)
                parent = w.fixture.enqueue(1)
                events = continuation("example-input")
                if case == "missing":
                    events.pop(2)
                initial = [continuation("example-input")[2]] if case == "prior" else []
                if case == "premature":
                    events.insert(
                        2,
                        stream.native_event(
                            "command_lifecycle", state="completed", command_uuid="example-input"
                        ),
                    )
                adapter = w.script_adapter(
                    "first=json.loads(sys.stdin.readline()); identity=first['uuid']\n"
                    "def lifecycle(state): emit(dict(type='command_lifecycle',state=state,session_id=native,command_uuid=identity,uuid=str(uuid.uuid4())))\n"
                    "lifecycle('queued');lifecycle('started')\n"
                    f"for e in json.loads({json.dumps(initial)!r}.replace('example-input',identity)):\n"
                    "    emit(dict(e,session_id=native))\n"
                    "emit(dict(first,isReplay=True))\n"
                    f"for e in json.loads({json.dumps(events)!r}.replace('example-input',identity)):\n"
                    "    emit(dict(e,session_id=native))\n"
                    + ("" if case == "premature" else "lifecycle('completed')\n")
                    + "assert sys.stdin.read()==''\n"
                )
                runner = w.worker(adapter)
                self.assertTrue(runner.run_cycle())
                self.assertFalse(runner.run_cycle())
                job = runner.state.get_provider_job(parent)
                self.assertEqual(job.attempt_count, 1)
                self.assertEqual(job.status, "indeterminate" if stale else "result_ready")
                if stale:
                    with self.assertRaises(StateError):
                        runner.state.get_provider_result(parent)
                else:
                    result = runner.state.get_provider_result(parent)
                    self.assertEqual(result.visible_response, COMBINED)
                    self.assertEqual(
                        runner.state._connection.execute(
                            "SELECT count(*) FROM provider_progress_deliveries WHERE job_id=?",
                            (parent,),
                        ).fetchone()[0],
                        0,
                    )
                    self.assertEqual(
                        runner.state._connection.execute(
                            "SELECT count(*) FROM telegram_outbox"
                        ).fetchone()[0],
                        1,
                    )
