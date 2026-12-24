from __future__ import annotations

import json
import unittest
import uuid
from unittest.mock import patch

from hermes_codex_router.claude_corrections import (
    ClaudeCorrectionCallbacks,
    ClaudeCorrectionInput,
    ClaudeInputFrame,
)
from hermes_codex_router.claude_host_profile import host_event_policy
from hermes_codex_router.claude_stream import (
    ClaudeStreamError,
    ClaudeStreamReader,
    parse_claude_stream,
)

SESSION = "00000000-0000-4000-8000-000000000001"


class ClaudeCorrectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.child = ClaudeInputFrame(str(uuid.uuid4()), SESSION, "Example correction")
        self.events: list[tuple[object, ...]] = []
        self.channel = ClaudeCorrectionInput(
            "Example initial",
            SESSION,
            ClaudeCorrectionCallbacks(
                prepare=lambda frame: self.events.append(("prepare", frame.uuid)),
                claim=lambda: self.child,
                receipt=lambda identifier, boundary: self.events.append(
                    ("receipt", identifier, boundary)
                ),
                result=lambda boundary: self.events.append(("result", boundary)),
            ),
        )
        self.reader = ClaudeStreamReader(expected_session_id=SESSION, correction_input=self.channel)

    def feed(self, event: dict[str, object]) -> None:
        self.reader.feed((json.dumps(event) + "\n").encode())

    def echo(self, frame: ClaudeInputFrame) -> dict[str, object]:
        return {**json.loads(frame.encode()), "isReplay": True}

    def result(self, text: str) -> dict[str, object]:
        return dict(
            type="result", subtype="success", is_error=False, session_id=SESSION, result=text
        )

    def test_serial_corrections_wait_for_exact_echo_and_stop_at_eight(self) -> None:
        frames = [ClaudeInputFrame(str(uuid.uuid4()), SESSION, f"Note {i}") for i in range(9)]
        pending = iter(frames)
        self.channel.callbacks.claim = lambda: next(pending)
        self.feed(self.echo(self.channel.initial))
        for frame in frames[:8]:
            self.assertEqual(self.channel.poll(), frame.encode())
            self.assertIsNone(self.channel.poll())
            self.feed(self.echo(frame))
        self.assertIsNone(self.channel.poll())
        self.assertIs(next(pending), frames[8])
        self.feed(self.result("Combined answer"))
        self.assertTrue(self.channel.complete)
        self.assertEqual(self.channel.receipts, [1] * 9)

    def test_combined_or_reused_second_echo_cannot_acknowledge_two_corrections(self) -> None:
        self.feed(self.echo(self.channel.initial))
        self.channel.poll()
        self.feed(self.echo(self.child))
        with self.assertRaises(ClaudeStreamError):
            self.channel.poll()
        later = ClaudeInputFrame(str(uuid.uuid4()), SESSION, "Later")
        self.channel.callbacks.claim = lambda: later
        self.assertEqual(self.channel.poll(), later.encode())
        combined = self.echo(later)
        combined["message"] = {"role": "user", "content": self.child.text + "\nLater"}
        with self.assertRaises(ClaudeStreamError):
            self.feed(combined)
        self.assertEqual(len(self.channel.receipts), 2)

    def test_receipt_before_result_completes_one_native_turn(self) -> None:
        self.feed(self.echo(self.channel.initial))
        self.assertEqual(self.channel.poll(), self.child.encode())
        self.feed(self.echo(self.child))
        self.feed(self.result("Combined answer"))
        self.assertTrue(self.channel.complete)
        self.assertIsNone(self.channel.poll())
        parsed = parse_claude_stream(self.reader.finish(), expected_session_id=SESSION)
        self.assertEqual(parsed.text, "Combined answer")
        self.assertIn(("receipt", self.child.uuid, 1), self.events)

    def test_late_input_waits_for_its_own_result_without_new_admission(self) -> None:
        self.feed(self.echo(self.channel.initial))
        self.channel.poll()
        self.feed(self.result("First answer"))
        self.assertFalse(self.reader.terminal_seen)
        self.assertIsNone(self.channel.poll())
        self.feed(self.echo(self.child))
        self.feed(self.result("Correction answer"))
        self.assertTrue(self.reader.terminal_seen)
        parsed = parse_claude_stream(self.reader.finish(), expected_session_id=SESSION)
        self.assertIn("First answer", parsed.text)
        self.assertIn("Correction answer", parsed.text)
        self.assertIn(("receipt", self.child.uuid, 2), self.events)

    def lifecycle(self, frame: ClaudeInputFrame, state: str) -> dict[str, object]:
        return {
            "type": "command_lifecycle",
            "session_id": SESSION,
            "command_uuid": frame.uuid,
            "uuid": str(uuid.uuid4()),
            "state": state,
            "written_at": "2026-04-01T12:00:00.123Z",
        }

    def test_timestamped_lifecycle_keeps_native_correction_boundaries(self) -> None:
        for late in (False, True):
            with self.subTest(late=late):
                self.setUp()
                self.host_reader()
                parent = self.channel.initial
                self.feed(self.lifecycle(parent, "queued"))
                self.feed(self.lifecycle(parent, "started"))
                self.assertEqual(self.channel.poll(), self.child.encode())
                self.feed(self.lifecycle(self.child, "queued"))
                self.assertEqual(self.events, [("prepare", parent.uuid)])
                self.feed(self.echo(parent))
                if late:
                    self.feed(self.result("First"))
                    self.feed(self.lifecycle(parent, "completed"))
                    self.assertFalse(self.reader.terminal_seen)
                    self.feed(self.lifecycle(self.child, "started"))
                self.feed(self.echo(self.child))
                if not late:
                    self.feed(self.lifecycle(self.child, "started"))
                    self.feed(self.lifecycle(self.child, "completed"))
                self.feed(self.result("Updated"))
                self.feed(self.lifecycle(self.child if late else parent, "completed"))
                parsed = parse_claude_stream(self.reader.finish(), expected_session_id=SESSION)
                self.assertEqual(parsed.text, "First\n\nUpdated" if late else "Updated")
                self.assertIn(("receipt", self.child.uuid, 2 if late else 1), self.events)

    def test_lifecycle_time_cannot_mask_malformed_or_foreign_events(self) -> None:
        for change in (
            {"written_at": None},
            {"written_at": 123},
            {"written_at": "Example private data"},
            {"written_at": "2026-02-30T12:00:00.000Z"},
            {"written_at": "2026-04-01T12:00:00.123+01:00"},
            {"command_uuid": str(uuid.uuid4())},
            {"extra": True},
            {"state": "started"},
        ):
            with self.subTest(change=change):
                self.setUp()
                event = self.lifecycle(self.channel.initial, "queued")
                with self.assertRaises(ClaudeStreamError) as raised:
                    self.feed({**event, **change})
                self.assertIn("written_at", str(raised.exception))
                self.assertNotIn("private", str(raised.exception))
                self.assertEqual(self.events, [("prepare", self.channel.initial.uuid)])

    def test_write_and_echo_do_not_prove_completion(self) -> None:
        self.feed(self.echo(self.channel.initial))
        self.channel.poll()
        self.feed(self.echo(self.child))
        with self.assertRaises(ClaudeStreamError):
            self.reader.finish()

    def test_missing_conflicting_duplicate_or_foreign_receipt_refuses(self) -> None:
        for mutation in ("uuid", "text", "replay", "session", "duplicate"):
            with self.subTest(mutation=mutation):
                self.setUp()
                event = self.echo(self.channel.initial)
                if mutation == "uuid":
                    event["uuid"] = str(uuid.uuid4())
                elif mutation == "text":
                    event["message"]["content"] = "changed"  # type: ignore[index]
                elif mutation == "replay":
                    event["isReplay"] = False
                elif mutation == "session":
                    event["session_id"] = str(uuid.uuid4())
                else:
                    self.feed(event)
                with self.assertRaises(ClaudeStreamError):
                    self.feed(event)

    def host_reader(self) -> ClaudeStreamReader:
        self.reader = ClaudeStreamReader(
            expected_session_id=SESSION,
            correction_input=self.channel,
            event_policy=host_event_policy,
        )
        return self.reader

    def subagent(self, content: object, **extra: object) -> dict[str, object]:
        return {
            "type": "user",
            "message": {"role": "user", "content": content},
            "parent_tool_use_id": "toolu_01ExampleAgentCall",
            "session_id": SESSION,
            "uuid": str(uuid.uuid4()),
            **extra,
        }

    def test_host_subagent_messages_are_not_input_receipts(self) -> None:
        # A host turn that delegates to a native subagent receives the child's
        # prompt as a user event owned by the Agent call. It must neither end
        # the turn as unverified nor count as the submission's receipt.
        self.host_reader()
        self.feed(self.subagent([{"type": "text", "text": "Example child prompt"}], isReplay=True))
        self.assertEqual([item for item in self.events if item[0] == "receipt"], [])
        self.feed(self.echo(self.channel.initial))
        self.feed(self.subagent("Example child prompt"))
        self.feed(self.subagent([{"type": "text", "text": "Example child prompt"}]))
        self.feed(
            self.subagent([{"type": "tool_result", "tool_use_id": "toolu_02", "content": "x"}])
        )
        self.feed(self.result("Answer after delegation"))
        self.assertTrue(self.channel.complete)
        parsed = parse_claude_stream(self.reader.finish(), expected_session_id=SESSION)
        self.assertEqual(parsed.text, "Answer after delegation")
        self.assertEqual(
            [item for item in self.events if item[0] == "receipt"],
            [("receipt", self.channel.initial.uuid, 1)],
        )

    def test_subagent_events_never_complete_or_acknowledge_the_submission(self) -> None:
        # Child-only replay followed by a result: no receipt of the submission.
        self.host_reader()
        self.feed(
            self.subagent(json.loads(self.channel.initial.encode())["message"], isReplay=True)
        )
        with self.assertRaises(ClaudeStreamError):
            self.feed(self.result("Unowned answer"))
        # A parent-owned replay of the correction cannot acknowledge it.
        self.setUp()
        self.host_reader()
        self.feed(self.echo(self.channel.initial))
        self.channel.poll()
        self.feed({**self.echo(self.child), "parent_tool_use_id": "toolu_01ExampleAgentCall"})
        self.feed(self.result("First answer"))
        with self.assertRaises(ClaudeStreamError):
            self.reader.finish()
        # A child-owned terminal result cannot complete the host turn.
        self.setUp()
        self.host_reader()
        self.feed(self.echo(self.channel.initial))
        with self.assertRaisesRegex(ClaudeStreamError, "subagent result"):
            self.feed({**self.result("Child answer"), "parent_tool_use_id": "toolu_01Example"})

    def test_restrictive_policies_reject_subagent_prompts_first(self) -> None:
        from hermes_codex_router.claude_file_policy import file_tool_event_policy

        for policy in (None, file_tool_event_policy("editor")):
            with self.subTest(policy=policy):
                self.setUp()
                self.reader = ClaudeStreamReader(
                    expected_session_id=SESSION, correction_input=self.channel, event_policy=policy
                )
                self.feed(self.echo(self.channel.initial))
                with self.assertRaisesRegex(ClaudeStreamError, "policy"):
                    self.feed(self.subagent("Example child prompt"))

    def test_unowned_or_malformed_user_text_still_refuses(self) -> None:
        for parent in (None, "", "   ", 7):
            with self.subTest(parent=parent):
                self.setUp()
                self.host_reader()
                self.feed(self.echo(self.channel.initial))
                event = self.subagent([{"type": "text", "text": "Injected"}])
                event["parent_tool_use_id"] = parent
                with self.assertRaises(ClaudeStreamError):
                    self.feed(event)

    def test_rejected_event_detail_keeps_shape_and_counts_without_values(self) -> None:
        # A session Stop hook (native /goal) feeds its verdict back as a meta
        # user message: still refused, now with a classifiable private detail.
        self.host_reader()
        self.feed(self.echo(self.channel.initial))
        hook = {
            "type": "user",
            "isMeta": True,
            "parent_tool_use_id": None,
            "session_id": SESSION,
            "uuid": str(uuid.uuid4()),
            "message": {"role": "user", "content": "Example private goal feedback"},
        }
        with self.assertRaises(ClaudeStreamError) as raised:
            self.feed(hook)
        detail = str(raised.exception)
        self.assertTrue(detail.startswith("claude text input receipt is unverified ["), detail)
        self.assertIn("event type=user content=str meta=true parent=null", detail)
        self.assertIn("input inputs=1 receipts=1 results=0]", detail)
        for value in ("private", SESSION, self.channel.initial.uuid, hook["uuid"]):
            self.assertNotIn(str(value), detail)

    def test_rejected_lifecycle_detail_names_command_role_and_history(self) -> None:
        self.feed(self.echo(self.channel.initial))
        self.channel.poll()
        lifecycle = {
            "type": "command_lifecycle",
            "session_id": SESSION,
            "command_uuid": self.child.uuid,
            "uuid": str(uuid.uuid4()),
        }
        self.feed({**lifecycle, "state": "queued"})
        with self.assertRaises(ClaudeStreamError) as raised:
            self.feed({**lifecycle, "state": "queued", "uuid": str(uuid.uuid4())})
        detail = str(raised.exception)
        self.assertIn("lifecycle is unverified [event type=command_lifecycle state=queued", detail)
        self.assertIn(
            "input inputs=2 receipts=1 results=0 command=correction history=queued]", detail
        )
        self.assertNotIn(self.child.uuid, detail)
        self.setUp()
        with self.assertRaises(ClaudeStreamError) as raised:
            self.feed({**lifecycle, "command_uuid": str(uuid.uuid4()), "state": "queued"})
        self.assertIn("command=unknown history=-]", str(raised.exception))

    def test_failed_detail_keeps_the_original_rejection(self) -> None:
        self.feed(self.echo(self.channel.initial))
        with (
            patch(
                "hermes_codex_router.claude_stream.claude_event_shape",
                side_effect=RuntimeError("example failure"),
            ),
            self.assertRaises(ClaudeStreamError) as raised,
        ):
            self.feed({"type": "user", "message": {"content": "Example"}})
        self.assertEqual(
            str(raised.exception),
            "claude text input receipt is unverified [event shape unavailable]",
        )

    def test_policy_refusal_detail_stays_generic(self) -> None:
        reader = ClaudeStreamReader(expected_session_id=SESSION, correction_input=self.channel)
        event = {"type": "system", "subtype": "hook_started", "session_id": SESSION}
        with self.assertRaises(ClaudeStreamError) as raised:
            reader.feed((json.dumps(event) + "\n").encode())
        self.assertEqual(str(raised.exception), "claude text-only runtime policy was violated")

    def test_parent_result_with_unacknowledged_child_is_not_completion(self) -> None:
        self.feed(self.echo(self.channel.initial))
        self.channel.poll()
        self.feed(self.result("First answer"))
        with self.assertRaises(ClaudeStreamError):
            self.reader.finish()

    def test_two_results_share_one_aggregate_character_bound(self) -> None:
        for size, accepted in ((99_998, True), (100_000, False)):
            with self.subTest(size=size):
                self.setUp()
                self.feed(self.echo(self.channel.initial))
                self.channel.poll()
                self.feed(self.result("a" * 100_000))
                self.feed(self.echo(self.child))
                if accepted:
                    self.feed(self.result("b" * size))
                    self.assertEqual(len(parse_claude_stream(self.reader.finish()).text), 200_000)
                else:
                    with self.assertRaisesRegex(ClaudeStreamError, "aggregate result"):
                        self.feed(self.result("b" * size))

    def test_persistence_failure_aborts_without_a_second_claim(self) -> None:
        self.channel.callbacks.claim = lambda: (_ for _ in ()).throw(RuntimeError("example fault"))
        with self.assertRaises(ClaudeStreamError):
            self.channel.poll()


if __name__ == "__main__":
    unittest.main()
