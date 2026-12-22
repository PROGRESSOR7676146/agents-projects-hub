from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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
    # A CI runner's service belongs to the host manager, not the Hub user manager.
    @patch.dict(os.environ, INVOCATION_ID="")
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

    def test_managed_scope_binds_to_its_worker_and_demands_verified_cleanup(self) -> None:
        adapter = ExternalCliAdapter("antigravity", executable="fixture")
        scopes = adapter._agy.scopes
        with (
            patch.object(scopes, "_owner", return_value="example-worker@2.service"),
            patch.object(scopes, "_systemd_run", "/usr/bin/systemd-run"),
            patch.object(scopes, "_systemctl", "/usr/bin/systemctl"),
            scopes.turn({"INVOCATION_ID": "example"}) as wrap,
        ):
            argv = wrap(("fixture", "--print"))
            self.assertIn("--property=BindsTo=example-worker@2.service", argv)
            self.assertIn("--property=After=example-worker@2.service", argv)
            self.assertIn(f"--unit={scopes.last_unit}", argv)
            self.assertRegex(str(scopes.last_unit), r"^hub-antigravity-[0-9a-f]{12}\.scope$")
            self.assertFalse(adapter.confirm_owned_antigravity_exit())
            adapter._agy.reaped = True
            with patch.object(scopes, "_cleanup", side_effect=[False, True]):
                self.assertFalse(adapter.confirm_owned_antigravity_exit())
                self.assertTrue(adapter.confirm_owned_antigravity_exit())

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
        self.check_worker("antigravity")

    def test_progress_binds_to_configured_agent_id(self) -> None:
        self.check_worker("other-gemini")

    def test_busy_progress_transaction_does_not_abort_the_turn(self) -> None:
        self.check_worker("antigravity", busy=True)

    def check_worker(self, agent_id: str, *, busy: bool = False) -> None:
        import sqlite3
        from dataclasses import replace
        from typing import Any, cast

        from hermes_codex_router.progress_delivery import ProgressDeliveryQueue
        from tests.fault_matrix_support import FaultMatrixHarness, RecordingAdapter, RecordingBot

        with tempfile.TemporaryDirectory() as directory:
            h = FaultMatrixHarness(Path(directory))
            h.config = replace(
                h.config,
                agents=tuple(
                    replace(a, agent_id=agent_id) if a.runtime == "antigravity" else a
                    for a in h.config.agents
                ),
                external_worker_agent_ids=("codex", "opencode", agent_id),
            )
            h.select_topic_agent(936, agent_id)
            controller = h.controller()
            try:
                self.assertTrue(controller.handle_update(h.update(536, 936, "Inspect the project")))
                topic = controller.state.find_topic(h.chat_id, 936)
                assert topic
                controller.state.flush_message_batch(topic.topic_id)
            finally:
                controller.close()
            bot = RecordingBot()
            sender = h.sender(**{agent_id: bot, "hub": bot})

            class Reporting(RecordingAdapter):
                def run_turn(self, **kwargs: object):
                    report = cast(Any, kwargs["on_antigravity_progress"])
                    if busy:
                        error = sqlite3.OperationalError()
                        setattr(error, "sqlite_errorcode", sqlite3.SQLITE_BUSY)
                        with patch.object(
                            ProgressDeliveryQueue, "enqueue_in_transaction", side_effect=error
                        ) as enqueue:
                            report("antigravity-session-1", 4, "Progress marker")
                            report("antigravity-session-1", 6, "Later update")
                            enqueue.assert_called_once()
                    else:
                        report("antigravity-session-1", 4, "Progress marker")
                    sender.run_cycle()
                    return super().run_turn(**kwargs)

            worker = h.worker(agent_id, Reporting("antigravity"))
            try:
                self.assertTrue(worker.run_cycle())
                if busy:
                    self.assertFalse(bot.sent)
                    self.assertIsNone(
                        worker.state._connection.execute(
                            "SELECT 1 FROM provider_visible_items"
                        ).fetchone()
                    )
                else:
                    self.assertEqual(len(bot.sent), 1)
                    self.assertIn("Progress marker", bot.sent[0][2])
                self.assertTrue(sender.run_cycle())
                self.assertNotIn("Progress marker", bot.sent[-1][2])
                self.assertIn("completed", bot.sent[-1][2])
            finally:
                worker.close()
                sender.close()
