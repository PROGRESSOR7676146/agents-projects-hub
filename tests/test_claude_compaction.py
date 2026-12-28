"""Reduced automatic compaction streams from isolated Claude Code sessions."""

from __future__ import annotations

import json
import unittest

from hermes_codex_router.claude_corrections import ClaudeInputFrame
from hermes_codex_router.claude_stream import ClaudeStreamError
from tests import test_claude_correction_worker as worker
from tests import test_claude_stream_stability as stream
from tests.test_claude_stream_continuation import continuation

event = stream.native_event
SUMMARY = (
    "This session is being continued from a previous conversation that ran out of context. "
    "The summary below covers the earlier portion of the conversation.\n\n"
    "<system-reminder>\n<tools-used-before-summary></tools-used-before-summary>\n"
    "</system-reminder>\nSummary:\nPrivate example\n[[handoff]]"
)


def sample(s: stream.ClaudeStreamStabilityTests, resume: bool) -> list[dict]:
    before, note, reply, result = continuation(s.identifier, SUMMARY)
    start = event("system", subtype="status", status="compacting", compact_output_chars=0)
    stop = event("system", subtype="status", status=None, compact_result="success")
    metadata: dict = dict(
        trigger="auto",
        pre_tokens=180000,
        post_tokens=3000,
        cumulative_dropped_tokens=177000,
        duration_ms=200,
    )
    parent = s.identifier
    if resume:
        anchor = note["uuid"]
        metadata.update(
            preserved_segment=dict(head_uuid=parent, tail_uuid=parent, anchor_uuid=anchor),
            preserved_messages=dict(uuids=[parent], all_uuids=[parent], anchor_uuid=anchor),
        )
        reply.update(user_message_uuid=parent, user_message_uuids=[parent])
        opening = [start, stop, s.replay()]
    else:
        use = event(
            "assistant",
            parent_tool_use_id=None,
            message={
                **before["message"],
                "content": [
                    {"type": "tool_use", "name": "Read", "id": "tool-example", "input": {}}
                ],
            },
        )
        tool = event(
            "user",
            parent_tool_use_id=None,
            message={
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "tool-example", "content": "Example"}
                ],
            },
        )
        parent = tool["uuid"]
        result["num_turns"] = 3
        opening = [s.replay(), before, use, tool, start, stop]
    boundary = event(
        "system", subtype="compact_boundary", logical_parent_uuid=parent, compact_metadata=metadata
    )
    return [
        s.lifecycle("queued"),
        s.lifecycle("started"),
        event("system", subtype="init"),
        *opening,
        boundary,
        note,
        reply,
        result,
        s.lifecycle("completed"),
    ]


class ClaudeCompactionTests(unittest.TestCase):
    def fixture(self, resume: bool = True):
        s = stream.ClaudeStreamStabilityTests()
        s.setUp()
        return s, sample(s, resume)

    def test_native_summary_is_neither_an_input_nor_a_result(self) -> None:
        for resume in (True, False):
            with self.subTest(resume=resume):
                s, events = self.fixture(resume)
                s.feed(*events[:-3])
                self.assertEqual(s.receipts, [s.identifier])
                self.assertFalse(s.reader.terminal_seen)
                s.channel.callbacks.claim = lambda: self.fail("leave later work queued")
                self.assertIsNone(s.channel.poll())
                s.feed(*events[-3:])
                self.assertEqual(s.finish(), "Example complete")
                self.assertEqual(s.receipts, [s.identifier])

    def test_native_system_timestamps_are_optional_but_must_be_exact(self) -> None:
        for stamp in ("2026-01-01T00:00:00.123Z", None, "2026-02-30T00:00:00.123Z"):
            with self.subTest(stamp=stamp):
                s, events = self.fixture()
                for item in events:
                    if item.get("subtype") in ("status", "compact_boundary"):
                        item["written_at"] = stamp
                if stamp and "01-01" in stamp:
                    s.feed(*events)
                    self.assertEqual(s.finish(), "Example complete")
                else:
                    with self.assertRaises(ClaudeStreamError):
                        s.feed(*events)

    def test_incomplete_unbound_or_forged_sequence_is_not_metadata(self) -> None:
        for resume in (True, False):
            for case in (
                "start",
                "failure",
                "wrong_parent",
                "foreign",
                "duplicate",
                "manual",
                "wrong_count",
                "extra",
                "replay",
                "displaced",
                "imitation",
                "mixed",
                "missing_replay",
                "early_completion",
                "pending_correction",
            ):
                with self.subTest(resume=resume, case=case):
                    s, events = self.fixture(resume)
                    boundary, note = events[-5:-3]
                    meta = boundary["compact_metadata"]
                    if case == "start":
                        events.pop(3 if resume else 7)
                    if case == "failure":
                        events[4 if resume else 8]["compact_result"] = "failed"
                    if case == "wrong_parent":
                        boundary["logical_parent_uuid"] = stream.FOREIGN
                    if case == "foreign":
                        note["session_id"] = stream.FOREIGN
                    if case == "duplicate":
                        note["uuid"] = boundary["uuid"]
                    if case == "manual":
                        meta["trigger"] = "manual"
                    if case == "wrong_count":
                        meta["pre_tokens"] = False
                    if case == "extra":
                        note["extra"] = "private"
                    if case == "replay":
                        note["isReplay"] = True
                    if case == "displaced":
                        events.insert(-4, event("system"))
                    if case == "imitation":
                        note["message"]["content"][0]["text"] = "Private example"
                    if case == "mixed":
                        note["message"]["content"].append({"type": "text", "text": "extra"})
                    if case == "missing_replay":
                        events.pop(5 if resume else 3)
                    if case == "early_completion":
                        events.insert(-4, events.pop())
                    if case == "pending_correction":
                        s.channel.callbacks.claim = lambda: ClaudeInputFrame(
                            stream.FOREIGN, stream.SESSION, "Correction"
                        )
                        self.assertIsNotNone(s.channel.poll())
                    with self.assertRaises(ClaudeStreamError) as failure:
                        s.feed(*events)
                        s.finish()
                    self.assertNotIn("Private example", str(failure.exception))

    def test_preserved_message_proof_and_tool_parent_cannot_be_substituted(self) -> None:
        for case in (
            "segment",
            "anchor",
            "other_message",
            "missing",
            "tool_id",
            "prior_assistant",
            "child",
        ):
            with self.subTest(case=case):
                resume = case not in ("tool_id", "prior_assistant", "child")
                s, events = self.fixture(resume)
                meta = events[-5]["compact_metadata"]
                if case == "segment":
                    meta["preserved_segment"]["tail_uuid"] = stream.FOREIGN
                if case == "anchor":
                    meta["preserved_messages"]["anchor_uuid"] = stream.FOREIGN
                if case == "other_message":
                    meta["preserved_messages"]["uuids"].append(stream.FOREIGN)
                if case == "missing":
                    del meta["preserved_segment"]
                if case == "tool_id":
                    events[6]["message"]["content"][0]["tool_use_id"] = "other"
                if case == "prior_assistant":
                    events[4]["user_message_uuid"] = stream.FOREIGN
                if case == "child":
                    events[6]["parent_tool_use_id"] = "other"
                with self.assertRaises(ClaudeStreamError):
                    s.feed(*events)
                    s.finish()

    def test_terminal_answer_must_be_fresh_bound_and_complete(self) -> None:
        for case in (
            "old",
            "missing",
            "mismatch",
            "foreign",
            "stale",
            "lifecycle",
            "count",
            "exit",
            "another",
        ):
            with self.subTest(case=case):
                s, events = self.fixture(False)
                reply, result = events[-3:-1]
                if case == "old":
                    reply["message"]["id"] = events[4]["message"]["id"]
                if case == "missing":
                    events.pop(-3)
                if case == "mismatch":
                    result["result"] = "Private example"
                if case == "foreign":
                    result["user_message_uuids"] = [stream.FOREIGN]
                if case == "stale":
                    reply["uuid"] = events[4]["uuid"]
                if case == "lifecycle":
                    events.pop()
                if case == "count":
                    result["num_turns"] = 1
                if case == "another":
                    events.insert(-3, events[-4])
                with self.assertRaises(ClaudeStreamError):
                    s.feed(*events)
                    s.finish(returncode=1 if case == "exit" else 0)

    def test_corrections_wait_through_compaction_and_cannot_replace_its_replay(self) -> None:
        for resume in (False, True):
            with self.subTest(resume=resume):
                s, events = self.fixture(resume)
                s.channel.callbacks.claim = lambda: self.fail(
                    "compaction keeps the next input queued"
                )
                started = 3 if resume else 7
                s.feed(*events[:started])
                for item in events[started:-3]:
                    s.feed(item)
                    self.assertIsNone(s.channel.poll())
                if resume:
                    del events[-3]["user_message_uuid"]
                    del events[-3]["user_message_uuids"]
                else:
                    events[-3]["user_message_uuid"] = stream.FOREIGN
                with self.assertRaises(ClaudeStreamError):
                    s.feed(*events[-3:])
                    s.finish()

    def test_worker_never_publishes_summary_or_replays_an_unverified_turn(self) -> None:
        for valid in (True, False):
            with self.subTest(valid=valid):
                w = worker.ClaudeCorrectionWorkerTests()
                w.setUp()
                self.addCleanup(w.doCleanups)
                parent = w.fixture.enqueue(1)
                s, events = self.fixture()
                if not valid:
                    events[-5]["logical_parent_uuid"] = stream.FOREIGN
                adapter = w.script_adapter(
                    "first=json.loads(sys.stdin.readline())\n"
                    f"for e in json.loads({json.dumps(events)!r}.replace({s.identifier!r},first['uuid'])):\n"
                    "    if e.get('isReplay'): e=dict(first,isReplay=True)\n"
                    "    emit(dict(e,session_id=native))\n"
                    "assert sys.stdin.read()==''\n"
                )
                runner = w.worker(adapter)
                self.assertTrue(runner.run_cycle())
                self.assertFalse(runner.run_cycle())
                job = runner.state.get_provider_job(parent)
                self.assertEqual(job.attempt_count, 1)
                self.assertEqual(job.status, "result_ready" if valid else "indeterminate")
                if valid:
                    self.assertEqual(
                        runner.state.get_provider_result(parent).visible_response,
                        "Example complete",
                    )
                else:
                    w.fixture.assert_no_result(runner.state, parent)
                outbox = runner.state.get_telegram_outbox_for_job(parent)
                assert outbox is not None
                self.assertNotIn("Private example", outbox.telegram_html)
                self.assertNotIn("Private example", job.error_detail or "")
                self.assertEqual(
                    runner.state._connection.execute(
                        "SELECT COUNT(*) FROM telegram_outbox"
                    ).fetchone()[0],
                    1,
                )
