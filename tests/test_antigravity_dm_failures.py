"""Synthetic print pipes, no provider process, account, network or Telegram."""

from __future__ import annotations

import dataclasses
import os
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any, BinaryIO, cast
from unittest.mock import Mock, patch

from hermes_codex_router import antigravity_stream, external_service
from hermes_codex_router.external_runtime import (
    ExternalCliAdapter,
    ExternalRuntimeError,
    ExternalTurnInterrupted,
    ProviderLimitError,
    ProviderUnavailableError,
)
from tests.fault_matrix_support import OWNER_ID, FaultMatrixHarness, RecordingBot


def pipe(data: bytes) -> BinaryIO:
    read, write = os.pipe()
    with os.fdopen(write, "wb") as src:
        src.write(data)
    return os.fdopen(read, "rb")


INIT = b'{"event":"init","conversation_id":"example"}\n'
ERROR = b'{"event":"result","result":{"conversation_id":"example","status":"ERROR"}}\n'


class DirectFailureTests(unittest.TestCase):
    def test_poller_advances_offset_only_after_inline_turn_returns(self) -> None:
        service = Mock()
        service._stop = threading.Event()
        service.agent.agent_id = "antigravity"
        service.state.get_bot_offset.return_value = 10
        service.telegram.updates.return_value = [{"update_id": 10}]
        observed = []

        def handle_update(update: dict[str, int]) -> None:
            observed.append(
                (service.telegram.updates.call_count, service.state.set_bot_offset.call_count)
            )
            service._stop.set()

        service.handle_update.side_effect = handle_update
        with patch.object(external_service, "wait_before_polling", return_value=True):
            external_service.ExternalAgentService.run_forever(service)
        self.assertEqual(observed, [(1, 0)])
        service.state.set_bot_offset.assert_called_once_with("antigravity", 11)

    def invoke(
        self,
        data: bytes,
        code: int,
        elapsed: float,
        *,
        interrupted: bool = False,
        stderr: bytes = b"PRIVATE",
    ) -> ExternalRuntimeError:
        process = Mock(stdout=pipe(data), stderr=pipe(stderr), returncode=code)
        process.poll.return_value = code
        adapter = ExternalCliAdapter("antigravity", executable="fixture")

        def launch(*args: object, **kwargs: object) -> Mock:
            if interrupted:
                adapter._interrupt_requested.set()
            return process

        clock = Mock()
        clock.monotonic.side_effect = [0.0] + [elapsed] * 10
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict(os.environ, INVOCATION_ID=""),
            patch.object(antigravity_stream, "time", clock),
            patch.object(antigravity_stream.subprocess, "Popen", side_effect=launch) as start,
            self.assertRaises(ExternalRuntimeError) as raised,
        ):
            adapter.run_turn(cwd=Path(directory), prompt="PRIVATE", session_id="example")
        start.assert_called_once()
        process.wait.assert_called_once()
        self.assertTrue(process.stdout.closed and process.stderr.closed)
        return raised.exception

    def test_other_errors_retain_the_existing_code(self) -> None:
        error = ExternalRuntimeError("PRIVATE")
        self.assertEqual(external_service.failure_code(error), "ExternalRuntimeError")
        self.assertNotIn("PRIVATE", external_service.direct_failure_html("Example", error))

    def test_failure_codes_depend_only_on_checked_stream_and_clock(self) -> None:
        for data, code, elapsed, expected in (
            (INIT, 0, 1, "antigravity_missing_result"),
            (INIT, 1, 228, "antigravity_cli_exit"),
            (INIT + ERROR, 1, 1, "antigravity_failed_result"),
            (INIT + b"PRIVATE", 0, 1, "antigravity_invalid_stream"),
            (INIT.replace(b"example", b"PRIVATE"), 0, 1, "antigravity_invalid_stream"),
            (INIT + ERROR.replace(b"example", b"PRIVATE"), 1, 1, "antigravity_invalid_stream"),
            (ERROR, 1, 1, "antigravity_invalid_stream"),
            (INIT, 1, 899.9, "antigravity_cli_exit"),
            (INIT, 0, 904.9, "antigravity_budget_elapsed"),
            (INIT, 1, 900, "antigravity_budget_elapsed"),
            (INIT, 0, 905, "antigravity_deadline"),
        ):
            with self.subTest(expected=expected):
                error = self.invoke(data, code, elapsed)
                message = external_service.direct_failure_html("<Agent>", error)
                self.assertNotIn("PRIVATE", message)
                self.assertNotIn("ExternalRuntimeError", message)
                self.assertIn("&lt;Agent&gt;", message)
                self.assertEqual(external_service.failure_code(error), expected)

    def test_stop_precedes_deadline_and_does_not_claim_user_intent(self) -> None:
        error = self.invoke(INIT, 1, 905, interrupted=True)
        self.assertIs(type(error), ExternalTurnInterrupted)
        self.assertEqual(external_service.failure_code(error), "antigravity_interrupted")
        message = external_service.direct_failure_html("Example", error)
        self.assertIn("прерван", message)
        self.assertNotIn("тайм-аут", message)
        self.assertNotIn("PRIVATE", message)

    def test_invalid_reason_cannot_enter_the_journal_or_public_message(self) -> None:
        error = ExternalRuntimeError("PRIVATE")
        cast(Any, error).print_failure = Mock(value="PRIVATE")
        self.assertEqual(external_service.failure_code(error), "ExternalRuntimeError")
        self.assertNotIn("PRIVATE", external_service.direct_failure_html("Example", error))

    def test_inline_groups_and_non_print_interrupts_keep_the_previous_notice(self) -> None:
        error = self.invoke(INIT, 1, 228)
        self.assertIs(type(error), ExternalRuntimeError)
        self.assertEqual(
            external_service.direct_failure_html("Example", error, print_diagnostics=False),
            "Example failed safely (ExternalRuntimeError).",
        )
        other = ExternalTurnInterrupted("PRIVATE")
        self.assertEqual(external_service.failure_code(other), "ExternalTurnInterrupted")
        self.assertNotIn("PRIVATE", external_service.direct_failure_html("Example", other))

    def test_quota_and_location_keep_precedence(self) -> None:
        limit = self.invoke(INIT, 1, 901, stderr=b"Individual quota reached. Resets in 2h. PRIVATE")
        self.assertIs(type(limit), ProviderLimitError)
        self.assertEqual(external_service.failure_code(limit), "ProviderLimitError")
        self.assertIn("/accounts", external_service.direct_failure_html("Example", limit))
        error = self.invoke(INIT, 1, 1)
        result = antigravity_stream.PrintResult([], 1, "", "PRIVATE")
        result.failure = error.print_failure
        adapter = ExternalCliAdapter("antigravity", executable="fixture")
        with self.assertRaises(ProviderUnavailableError) as raised:
            adapter._parse_result(
                result,
                session_id="example",
                new_session_id=None,
                model=None,
                antigravity_log="PRIVATE User location is not supported for the API use",
            )
        self.assertEqual(
            external_service.failure_code(raised.exception), "ProviderUnavailableError"
        )
        self.assertNotIn(
            "PRIVATE", external_service.direct_failure_html("Example", raised.exception)
        )

    def test_exit_during_grace_keeps_verified_success(self) -> None:
        result = b'{"event":"result","result":{"conversation_id":"example","status":"SUCCESS","response":"OK"}}\n'
        process = Mock(stdout=pipe(INIT + result), stderr=pipe(b"PRIVATE"), returncode=0)
        process.poll.return_value = 0
        clock = Mock()
        clock.monotonic.side_effect = [0.0] + [904.9] * 10
        with (
            tempfile.TemporaryDirectory() as d,
            patch.dict(os.environ, INVOCATION_ID=""),
            patch.object(antigravity_stream, "time", clock),
            patch.object(antigravity_stream.subprocess, "Popen", return_value=process),
        ):
            turn = ExternalCliAdapter("antigravity", executable="fixture").run_turn(
                cwd=Path(d), prompt="PRIVATE", session_id="example"
            )
        self.assertEqual(turn.text, "OK")

    def test_unrepresentable_print_prompt_fails_before_process_start(self) -> None:
        adapter = ExternalCliAdapter("antigravity", executable="fixture")
        with patch.object(adapter._agy, "run", side_effect=AssertionError("process launch")) as run:
            for prompt in ("Я" * 65_536, "text\x00data"):
                with self.assertRaises(ProviderUnavailableError) as caught:
                    adapter.run_turn(cwd=Path.cwd(), prompt=prompt)
                self.assertEqual(caught.exception.code, "antigravity_print_input")
            run.assert_not_called()

    def test_inline_dm_refuses_files_before_dispatch_even_with_caption_or_forward(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            harness = FaultMatrixHarness(base)
            agent = dataclasses.replace(
                harness.config.require_agent("antigravity"), token_file=base / "unused"
            )
            config = dataclasses.replace(
                harness.config, agents=(agent,), direct_message_project_id="example-project"
            )
            service = external_service.ExternalAgentService(
                config, agent.agent_id, direct_messages_only=True, response_transport=False
            )
            self.addCleanup(service.close)
            bot = RecordingBot()
            service.telegram = cast(Any, bot)
            document = {"file_id": "example", "file_name": "private.pdf"}
            cases = (
                {"document": document, "caption": "Summarize"},
                {"document": document},
                {"document": document, "caption": "/new", "forward_origin": {}},
                {"voice": {"file_id": "example"}},
            )
            with patch.object(
                service.adapter, "run_turn", side_effect=AssertionError("unexpected turn")
            ) as run:
                for index, fields in enumerate(cases, 1):
                    update: dict[str, object] = {
                        "update_id": index,
                        "message": {
                            "message_id": index,
                            "chat": {"id": OWNER_ID, "type": "private"},
                            "from": {"id": OWNER_ID, "is_bot": False},
                            **fields,
                        },
                    }
                    self.assertTrue(service.handle_update(update))
                    self.assertFalse(service.handle_update(update))
                    self.assertEqual(len(bot.sent), index)
                    self.assertIn("Вложение", bot.sent[-1][2])
                    self.assertNotIn("private.pdf", bot.sent[-1][2])
                run.assert_not_called()
            self.assertIsNone(
                service.state._connection.execute("SELECT 1 FROM turn_dispatches").fetchone()
            )

    def test_direct_dispatch_records_fixed_code_once_without_copying_provider_output(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            harness = FaultMatrixHarness(base)
            agent = dataclasses.replace(
                harness.config.require_agent("antigravity"), token_file=base / "unused"
            )
            config = dataclasses.replace(
                harness.config, agents=(agent,), direct_message_project_id="example-project"
            )
            service = external_service.ExternalAgentService(
                config, agent.agent_id, direct_messages_only=True, response_transport=False
            )
            self.addCleanup(service.close)
            bot = RecordingBot()
            service.telegram = cast(Any, bot)
            update: dict[str, object] = {
                "update_id": 1,
                "message": {
                    "message_id": 1,
                    "chat": {"id": OWNER_ID, "type": "private"},
                    "from": {"id": OWNER_ID, "is_bot": False},
                    "text": "Example",
                },
            }
            error = self.invoke(INIT + b"PRIVATE", 1, 2)
            with patch.object(service.adapter, "run_turn", side_effect=error) as run:
                self.assertTrue(service.handle_update(update))
                self.assertFalse(service.handle_update(update))
                run.assert_called_once()
            rows = service.state._connection.execute(
                "SELECT status,error_code FROM turn_dispatches"
            ).fetchall()
            self.assertEqual([tuple(r) for r in rows], [("failed", "antigravity_invalid_stream")])
            self.assertEqual(len(bot.sent), 1)
            message = bot.sent[0][2]
            self.assertNotIn("PRIVATE", message)
            self.assertIn("повтора не будет", message)
