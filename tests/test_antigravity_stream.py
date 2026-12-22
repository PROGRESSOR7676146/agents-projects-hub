from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from hermes_codex_router.external_runtime import ExternalCliAdapter, ExternalRuntimeError


def step(index: int, kind: str, value: str, state: str = "DONE") -> dict[str, object]:
    return {
        "event": "step_update",
        "step_update": dict(
            conversation_id="session",
            step_index=index,
            step_type=kind,
            state=state,
            text_delta=value,
        ),
    }


INIT = {"event": "init", "conversation_id": "session", "init": {"model": "example"}}
END = {
    "event": "result",
    "result": {"conversation_id": "session", "status": "SUCCESS", "response": "Привет\nГотово"},
}


class AntigravityStreamTests(unittest.TestCase):
    def run_cli(self, events: list[dict[str, object]], progress: list[str]) -> str:
        with tempfile.TemporaryDirectory() as folder:
            exe = Path(folder) / "fixture"
            data = b"".join(
                (json.dumps(event, ensure_ascii=False) + "\n").encode() for event in events
            )
            exe.write_text(
                f"#!{sys.executable}\nimport sys,os\nassert '--sandbox' in sys.argv and '--no-server' in sys.argv and 'stream-json' in sys.argv\nassert sys.argv[sys.argv.index('--print-timeout')+1]=='1200s'\nfor b in {data!r}: os.write(1,bytes([b]))\n"
            )
            exe.chmod(0o700)
            adapter = ExternalCliAdapter("antigravity", executable=str(exe))
            result = adapter.run_turn(
                cwd=Path(folder),
                prompt="work",
                session_id="session",
                timeout=1200,
                on_antigravity_progress=lambda session, i, t: progress.append(t),
            )
            self.assertEqual(result.provider_session_id, "session")
            return result.text

    def test_only_completed_visible_step_before_tool_becomes_progress(self) -> None:
        progress: list[str] = []
        events = [
            INIT,
            step(0, "user_input", "private"),
            step(1, "agent_response", "При", "ACTIVE"),
            step(1, "agent_response", "вет"),
            step(2, "tool", "private", "ACTIVE"),
            step(2, "tool", "private"),
            step(3, "thought", "private"),
            step(4, "agent_response", "Готово"),
            END,
        ]
        self.assertEqual(self.run_cli(events, progress), "Готово")
        self.assertEqual(progress, ["Привет"])

    def test_silent_first_tool_gets_one_hub_status_without_its_payload(self) -> None:
        progress: list[str] = []
        events = [
            INIT,
            step(0, "user_input", "private"),
            step(1, "agent_response", ""),
            step(2, "tool", "private", "ACTIVE"),
            step(2, "tool", "private"),
            step(3, "agent_response", "Готово"),
            END,
        ]
        self.assertEqual(self.run_cli(events, progress), "Готово")
        self.assertEqual(len(progress), 1)
        self.assertNotIn("private", progress[0])

    def test_malformed_or_unfinished_turn_never_succeeds(self) -> None:
        for events in (
            [INIT],
            [INIT, END, END],
            [
                INIT,
                dict(
                    END, result=dict(status="ERROR", response="partial", conversation_id="session")
                ),
            ],
            [dict(INIT, conversation_id="other"), END],
            [
                INIT,
                dict(END, result=dict(status="SUCCESS", response="final", conversation_id="other")),
            ],
        ):
            with self.subTest(events=events), self.assertRaises(ExternalRuntimeError):
                self.run_cli(events, [])

    def test_real_worker_journals_progress_and_sender_delivers_it_before_final(self) -> None:
        from typing import Any, cast

        from tests.fault_matrix_support import FaultMatrixHarness, RecordingAdapter, RecordingBot

        with tempfile.TemporaryDirectory() as directory:
            h = FaultMatrixHarness(Path(directory))
            h.select_topic_agent(936, "antigravity")
            controller = h.controller()
            try:
                self.assertTrue(controller.handle_update(h.update(536, 936, "Inspect the project")))
                topic = controller.state.find_topic(h.chat_id, 936)
                assert topic
                controller.state.flush_message_batch(topic.topic_id)
            finally:
                controller.close()
            bot = RecordingBot()
            sender = h.sender(antigravity=bot, hub=bot)

            class Reporting(RecordingAdapter):
                def run_turn(self, **kwargs: object):
                    cast(Any, kwargs["on_antigravity_progress"])(
                        "antigravity-session-1", 4, "Progress marker"
                    )
                    sender.run_cycle()
                    return super().run_turn(**kwargs)

            worker = h.worker("antigravity", Reporting("antigravity"))
            try:
                self.assertTrue(worker.run_cycle())
                self.assertEqual(len(bot.sent), 1)
                self.assertIn("Progress marker", bot.sent[0][2])
                self.assertTrue(sender.run_cycle())
                self.assertNotIn("Progress marker", bot.sent[-1][2])
                self.assertIn("completed", bot.sent[-1][2])
            finally:
                worker.close()
                sender.close()
