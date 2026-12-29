"""Offline protocol transcripts, no agy installation or network required."""

import unittest

from hermes_codex_router.acp_dialogue import Dialogue, ProtocolError, Target

FLASH = Target("gemini-3.8-flash", "low", "gemini-3.8-flash")


def reply(number, reason="end_turn"):
    return {"jsonrpc": "2.0", "id": number, "result": {"stopReason": reason}}


def update(kind, **fields):
    return {
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {"sessionId": "example", "update": {"sessionUpdate": kind, **fields}},
    }


def chunk(text, message="a"):
    return update("agent_message_chunk", messageId=message, content={"type": "text", "text": text})


def question():
    return {
        "jsonrpc": "2.0",
        "id": "q",
        "method": "elicitation/create",
        "params": {
            "sessionId": "example",
            "mode": "form",
            "requestedSchema": {
                "type": "object",
                "properties": {
                    "q1": {
                        "type": "string",
                        "title": "Pick",
                        "oneOf": [{"const": "1", "title": "A"}],
                    },
                    "q1_other": {"type": "string"},
                },
            },
        },
    }


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.turn = Dialogue("example", FLASH)
        self.turn.start("first")

    def test_serial_steering_and_last_reply(self):
        turn = self.turn
        first = turn.steer("next")
        assert first is not None
        self.assertEqual(first["id"], 11)
        self.assertIsNone(turn.steer("last"))
        turn.receive(reply(10))
        self.assertIsNone(turn.final)
        last = turn.steer("last")
        assert last is not None
        self.assertEqual(last["id"], 12)
        turn.receive(reply(12))
        turn.receive(chunk("draft"))
        turn.receive(chunk("answer", "b"))
        self.assertIsNone(turn.final)
        turn.receive(reply(11))
        self.assertEqual(turn.final, "answer")
        self.assertIsNone(turn.steer("too late"))
        with self.assertRaises(ProtocolError):
            turn.receive(reply(11))

    def test_two_questions_keep_both_public_answers(self):
        turn = self.turn
        turn.receive(chunk("Answer A"))
        turn.steer("Independent question B")
        turn.receive(reply(10))
        turn.receive(update("agent_thought_chunk", content={"text": "private"}))
        turn.receive(chunk("Answer B", "b"))
        turn.receive(reply(11))
        self.assertEqual(turn.final, "Answer B")
        self.assertIn("Answer A", turn.visible_result())
        self.assertTrue(turn.visible_result().endswith("Answer B"))
        self.assertNotIn("private", turn.visible_result())
        self.assertFalse(turn.progress)

    def test_tool_first_followup_preserves_answer_even_at_progress_cap(self):
        for count in (0, 32):
            with self.subTest(progress=count):
                turn = Dialogue("example", FLASH)
                turn.start("Question A")
                for n in range(count):
                    turn.receive(chunk(f"Step {n}", str(n)))
                    turn.receive(update("tool_call", rawInput="private"))
                turn.receive(chunk("Answer A", "a"))
                turn.steer("Read the example file")
                turn.receive(reply(10))
                turn.receive(update("tool_call", rawInput="private"))
                turn.receive(chunk("Answer B", "b"))
                turn.receive(reply(11))
                self.assertEqual(turn.visible_result().count("Answer A"), 1)
                self.assertTrue(turn.visible_result().endswith("Answer B"))
                self.assertEqual(len(turn.progress), count)
                self.assertNotIn("private", turn.visible_result())

    def test_progress_cap_never_interrupts_tools(self):
        turn = self.turn
        for n in range(45):
            turn.receive(chunk(f"Step {n}", str(n)))
            turn.receive(update("tool_call", rawInput="private"))
        turn.receive(chunk("Done", "last"))
        turn.receive(reply(10))
        self.assertEqual(len(turn.progress), 32)
        self.assertEqual(turn.visible_result(), "Done")

    def test_public_only(self):
        turn = self.turn
        turn.receive(update("agent_thought_chunk", content={"text": "private"}))
        turn.receive(chunk("pro"))
        turn.receive(chunk("gress"))
        turn.receive(update("tool_call", rawInput="private"))
        turn.receive(update("tool_call_update", content="private"))
        turn.receive(chunk("answer", "b"))
        turn.receive(reply(10))
        self.assertEqual((turn.progress, turn.final), (["progress"], "answer"))

    def test_answer_once(self):
        turn = self.turn
        turn.receive(question())
        self.assertEqual(turn.question, ("Pick", {"1": "A"}))
        self.assertIsNone(turn.answer("other", "q", choice="1"))
        self.assertIsNone(turn.answer("example", "old", choice="1"))
        self.assertIsNone(turn.answer("example", "q", choice="2"))
        self.assertIsNone(turn.answer("example", "q", text=" "))
        self.assertIsNone(turn.steer("correction"))
        result = turn.answer("example", "q", text="custom")
        assert result is not None
        self.assertEqual(result["result"], {"action": "accept", "content": {"q1_other": "custom"}})
        self.assertIsNone(turn.answer("example", "q", choice="1"))
        with self.assertRaises(ProtocolError):
            turn.receive(question())

    def test_cancel_after_early_end(self):
        turn = self.turn
        turn.steer("next")
        turn.receive(reply(10))
        turn.receive(question())
        self.assertEqual(turn.cancel()["method"], "session/cancel")
        self.assertIsNone(turn.answer("example", "q", choice="1"))
        turn.receive(chunk("late"))
        turn.receive(reply(11, "cancelled"))
        self.assertEqual(turn.state, "cancelled")
        self.assertIsNone(turn.final)

    def test_cancel_races(self):
        turn = self.turn
        turn.steer("next")
        turn.cancel()
        turn.receive(reply(11, "cancelled"))
        self.assertEqual(turn.state, "stopping")
        turn.receive(reply(10))
        self.assertEqual(turn.state, "cancelled")
        self.assertIsNone(turn.final)

    def test_no_false_cancel_when_completion_wins(self):
        turn = self.turn
        turn.receive(chunk("draft"))
        turn.cancel()
        with self.assertRaises(ProtocolError):
            turn.receive(reply(10))
        self.assertEqual(turn.state, "uncertain")
        self.assertIsNone(turn.final)

    def test_duplicate_early_result(self):
        turn = self.turn
        turn.steer("next")
        turn.receive(reply(10))
        with self.assertRaises(ProtocolError):
            turn.receive(reply(10))
        self.assertEqual(turn.state, "uncertain")

    def test_native_settings_must_stay_pinned_after_setup(self):
        target = Target("gemini-4-carbon", "medium", "gemini-4-carbon-medium")
        for field, value in (
            ("model", "gemini-3.8-flash"),
            ("thought_level", "low"),
            ("mode", "default"),
        ):
            turn = Dialogue("example", target)
            turn.start("first")
            values = {"model": "gemini-4-carbon", "thought_level": "medium", "mode": "accept-edits"}

            def packet():
                options = [{"id": k, "currentValue": v} for k, v in values.items()]
                return update("config_option_update", configOptions=options)

            turn.receive(packet())
            values[field] = value
            with self.assertRaises(ProtocolError):
                turn.receive(packet())
            self.assertEqual(turn.state, "uncertain")

    def test_invalid_evidence(self):
        foreign = chunk("foreign")
        foreign["params"]["sessionId"] = "foreign"
        permission = question()
        permission["method"] = "session/request_permission"
        for packet in (
            permission,
            foreign,
            reply(99),
            reply(True),
            reply(10, "refusal"),
            reply(10),
            update("current_mode_update", currentModeId="other"),
            update("config_option_update", configOptions=[]),
            {"jsonrpc": "2.0", "id": 10, "error": {"code": -1}},
        ):
            with self.subTest(packet=packet):
                turn = Dialogue("example", FLASH)
                turn.start("first")
                with self.assertRaises(ProtocolError):
                    turn.receive(packet)
                self.assertEqual(turn.state, "uncertain")

    def test_disconnect_is_terminal(self):
        turn = self.turn
        turn.steer("correction")
        turn.receive(reply(10))
        turn.receive(chunk("unfinished"))
        turn.disconnect()
        self.assertEqual(turn.state, "uncertain")
        self.assertIsNone(turn.steer("retry"))
        with self.assertRaises(ProtocolError):
            turn.start("replay")
        self.assertIsNone(turn.final)
