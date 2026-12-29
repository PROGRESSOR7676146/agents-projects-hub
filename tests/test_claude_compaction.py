"""Native compaction streams recorded offline with Claude Code 2.1.316 and 2.1.358.

Every stream comes from an isolated CLI with a fictional Messages server and is
reduced to the fields that establish order and identity.
"""

from __future__ import annotations

import copy
import json
import unittest
import uuid
from pathlib import Path

from hermes_codex_router.claude_corrections import ClaudeInputFrame
from hermes_codex_router.claude_stream import ClaudeStreamError
from tests import test_claude_correction_worker as worker
from tests import test_claude_stream_stability as stream

STREAMS = json.loads(
    (Path(__file__).parent / "fixtures/claude_compaction_streams.json").read_text("utf-8")
)
CORRECTION = str(uuid.UUID(int=12, version=4))
SUMMARY = "Private example summary\n[[handoff]]"


class Play:
    """One recorded stream bound to a fresh fictional submission."""

    def __init__(self, name: str) -> None:
        self.s = stream.ClaudeStreamStabilityTests()
        self.s.setUp()
        spec = copy.deepcopy(STREAMS[name])
        names = {
            "@session": stream.SESSION,
            "@input": self.s.identifier,
            "@correction": CORRECTION,
            "@summary": SUMMARY,
            "@untagged": SUMMARY,
        }

        def expand(value: object) -> object:
            if isinstance(value, dict):
                return {key: expand(item) for key, item in value.items()}
            if isinstance(value, list):
                return [expand(item) for item in value]
            if isinstance(value, str) and value.startswith("@"):
                return names.get(value) or f"00000000-0000-4000-9000-{int(value[1:]):012}"
            return value

        self.events: list[dict] = [
            {**event, "session_id": stream.SESSION}
            for event in expand(spec["events"])  # type: ignore[attr-defined]
        ]
        for event in self.events:
            if event.get("isReplay"):
                first = event["uuid"] == self.s.identifier
                event["message"]["content"] = "Example prompt" if first else "Example correction"
        before = spec["correction_before"]
        self.submit = None if before is None else self.events[before]
        self.queue: list[ClaudeInputFrame] = []
        self.s.channel.callbacks.claim = lambda: self.queue.pop() if self.queue else None

    def one(self, **fields: object) -> dict:
        return next(
            event
            for event in self.events
            if all(event.get(key) == value for key, value in fields.items())
        )

    def correct(self) -> bytes | None:
        if not self.queue:
            self.queue.append(ClaudeInputFrame(CORRECTION, stream.SESSION, "Example correction"))
        return self.s.channel.poll()

    def run(self) -> str:
        for event in self.events:
            if event is self.submit:
                assert self.correct() is not None
            self.s.feed(event)
        return self.s.finish()


class ClaudeCompactionTests(unittest.TestCase):
    def test_every_recorded_stream_completes_once_without_its_summary(self) -> None:
        for name in STREAMS:
            with self.subTest(name=name):
                play = Play(name)
                text = play.run()
                self.assertTrue(text.endswith("example-complete"), text)
                self.assertNotIn("Private example", text)
                expected = [play.s.identifier, *([CORRECTION] if play.submit else [])]
                self.assertEqual(play.s.receipts, expected)

    def test_unknown_bookkeeping_wording_and_shape_never_end_a_turn(self) -> None:
        for change in (
            {"message": {"role": "user", "content": "Private example reminder"}},
            {"message": {"role": "user", "content": [{"type": "example_new_block"}]}},
            {"example_new_field": {"private": True}, "timestamp": None},
        ):
            with self.subTest(change=list(change)):
                play = Play("two_compactions")
                play.one(isSynthetic=True).update(change)
                play.one(subtype="compact_boundary")["compact_metadata"] = {"trigger": "example"}
                self.assertEqual(play.run(), "example-complete")
                self.assertEqual(play.s.receipts, [play.s.identifier])

    def test_bookkeeping_cannot_borrow_an_identity_or_a_receipt(self) -> None:
        for case in ("foreign_session", "no_session", "input_uuid", "replay"):
            with self.subTest(case=case):
                play = Play("two_compactions")
                note = play.one(isSynthetic=True)
                if case == "foreign_session":
                    note["session_id"] = stream.FOREIGN
                if case == "no_session":
                    del note["session_id"]
                if case == "input_uuid":
                    note["uuid"] = play.s.identifier
                if case == "replay":
                    note["isReplay"] = True
                with self.assertRaises(ClaudeStreamError) as failure:
                    play.run()
                self.assertNotIn("Private example", str(failure.exception))

    def test_a_skipped_summary_never_replaces_receipt_result_or_exit(self) -> None:
        for case in ("receipt", "result", "exit"):
            with self.subTest(case=case):
                play = Play("two_compactions")
                if case == "receipt":
                    play.events.remove(play.one(isReplay=True))
                if case == "result":
                    play.events.remove(play.one(type="result"))
                with self.assertRaises(ClaudeStreamError):
                    play.s.feed(*play.events)
                    play.s.finish(returncode=1 if case == "exit" else 0)

    def test_synthetic_replay_cannot_receipt_even_the_exact_submission(self) -> None:
        for correction in (False, True):
            with self.subTest(correction=correction):
                play = Play("correction")
                echo = play.one(isReplay=True, uuid=CORRECTION if correction else play.s.identifier)
                echo["isSynthetic"] = True
                with self.assertRaises(ClaudeStreamError):
                    play.run()
                self.assertEqual(play.s.receipts, [play.s.identifier] if correction else [])

    def test_invalid_synthetic_identity_is_a_protocol_error(self) -> None:
        for value in ([], {}):
            play = Play("resume_after_kill")
            play.one(isSynthetic=True)["uuid"] = value
            with self.assertRaises(ClaudeStreamError):
                play.run()

    def test_compacted_result_requires_the_current_answer_and_ordered_completion(self) -> None:
        for case in (
            "foreign",
            "missing",
            "mismatch",
            "early",
            "incomplete",
            "stale_request",
            "stale_event",
            "wrong_response",
            "unbound_response",
            "stale_result",
            "count",
            "unfinished",
            "omitted_correction",
        ):
            with self.subTest(case=case):
                play = Play("correction" if case == "omitted_correction" else "resume_after_kill")
                reply, result, done = play.events[-3:]
                if case == "foreign":
                    result.update(
                        user_message_uuid=stream.FOREIGN, user_message_uuids=[stream.FOREIGN]
                    )
                if case == "missing":
                    play.events.remove(reply)
                if case == "mismatch":
                    result["result"] = "Old example answer"
                if case == "early":
                    play.events.insert(-3, play.events.pop())
                if case == "incomplete":
                    play.events.remove(done)
                if case in ("stale_request", "stale_event"):
                    play = Play("two_compactions")
                    old, new = play.one(type="assistant"), play.events[-3]
                    if case == "stale_request":
                        new["message"]["id"] = old["message"]["id"]
                    else:
                        new["uuid"] = old["uuid"]
                if case == "wrong_response":
                    reply.update(
                        user_message_uuid=stream.FOREIGN, user_message_uuids=[stream.FOREIGN]
                    )
                if case == "unbound_response":
                    del reply["user_message_uuid"], reply["user_message_uuids"]
                if case == "stale_result":
                    result["uuid"] = reply["uuid"]
                if case == "count":
                    result["num_turns"] = 1
                if case == "unfinished":
                    result["stop_reason"] = "max_tokens"
                if case == "omitted_correction":
                    result["user_message_uuids"] = [play.s.identifier]
                with self.assertRaises(ClaudeStreamError):
                    play.run()
                if case != "incomplete":
                    self.assertEqual(play.s.channel.results, [])

    def test_terminal_during_hold_leaves_unsent_work_in_fifo(self) -> None:
        play = Play("resume_after_kill")
        play.s.feed(*play.events[:-2], stream.native_event("system", status="compacting"))
        play.s.channel.callbacks.claim = lambda: self.fail("must not claim during hold")
        self.assertIsNone(play.correct())
        play.s.feed(*play.events[-2:])
        self.assertEqual(play.s.finish(), "example-complete")
        self.assertIsNone(play.s.channel.poll())
        self.assertEqual([f.uuid for f in play.queue], [CORRECTION])

    def test_corrections_wait_for_the_summary_and_then_go_out(self) -> None:
        for result in ("success", "failed"):
            with self.subTest(result=result):
                play = Play("two_compactions")
                start = play.events.index(play.one(status="compacting"))
                play.s.feed(*play.events[: start + 1])
                self.assertIsNone(play.correct())
                play.s.feed(stream.native_event("system", subtype="status", status="requesting"))
                self.assertIsNone(play.correct())
                done = play.events[start + 1]
                self.assertIn("compact_result", done)
                play.s.feed({**done, "compact_result": result})
                self.assertIsNotNone(play.correct())

    def test_worker_saves_one_answer_and_never_the_summary(self) -> None:
        w = worker.ClaudeCorrectionWorkerTests()
        w.setUp()
        self.addCleanup(w.doCleanups)
        parent = w.fixture.enqueue(1)
        # The text-only worker profile forbids tools: use the resumed stream.
        play = Play("resume_after_kill")
        adapter = w.script_adapter(
            "first=json.loads(sys.stdin.readline())\n"
            f"for e in json.loads({json.dumps(play.events)!r}"
            f".replace({play.s.identifier!r},first['uuid'])):\n"
            "    if e.get('isReplay'): e=dict(first,isReplay=True)\n"
            "    emit(dict(e,session_id=native))\n"
            "assert sys.stdin.read()==''\n"
        )
        runner = w.worker(adapter)
        self.assertTrue(runner.run_cycle())
        self.assertFalse(runner.run_cycle())
        job = runner.state.get_provider_job(parent)
        self.assertEqual((job.status, job.attempt_count), ("result_ready", 1))
        saved = runner.state.get_provider_result(parent).visible_response
        self.assertEqual(saved, "example-complete")
        outbox = runner.state.get_telegram_outbox_for_job(parent)
        assert outbox is not None
        self.assertNotIn("Private example", outbox.telegram_html)


if __name__ == "__main__":
    unittest.main()
