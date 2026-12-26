"""An inline input that lost its empty topic keeps a recoverable refusal.

Inline execution claims the message before it selects a session, so the refusal
must be stored beside a receipt that already exists. Only public Hub behaviour and
long-standing tables are used: this module also runs on older revisions, where the
recovery tests fail by assertion.
"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from hermes_codex_router.service import ProjectHubService
from hermes_codex_router.state import HubState
from hermes_codex_router.telegram import TelegramError
from tests.fault_matrix_support import CHAT_ID, FaultMatrixHarness
from tests.test_connect_first_message import CHANGED, PollingTelegram
from tests.test_ingress_acceptance import ControlledStop

TOPIC, LOST, NEXT = 878, 250, 300
PAST = "2000-01-01T00:00:00+00:00"
FUTURE = "2999-01-01T00:00:00+00:00"
REJECTED = TelegramError(
    "fictional rejection", operation="send_message", failure_class="api_rejection", status_code=400
)
TIMED_OUT = TelegramError(
    "fictional timeout", operation="send_message", failure_class="network_timeout"
)


class ProcessLost(BaseException):
    """The Controller disappears before it can record anything."""


class FaultyTelegram(PollingTelegram):
    """Fails the first sends. Only ``REJECTED`` proves that nothing was shown."""

    faults: list[BaseException]
    attempts = 0

    def send_html(self, chat_id: int, thread_id: int, html: str, **kwargs: object) -> int:
        self.attempts += 1
        fault = self.faults.pop(0) if self.faults else None
        if fault is not None and fault is REJECTED:
            raise fault
        number = super().send_html(chat_id, thread_id, html, **kwargs)
        if fault is not None:
            raise fault
        return number


class InlineRefusalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.reset()

    def reset(self) -> None:
        """A fresh fictional inline installation, also between subtests."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.harness = FaultMatrixHarness(Path(directory.name))
        self.harness.config = replace(
            self.harness.config,
            hub_bot=None,
            dispatch_mode="inline",
            queue_runtime="embedded",
            outbox_runtime="controller",
            external_worker_agent_ids=(),
        )
        self.sent: list[str] = []
        self.executed: list[tuple[int, str]] = []

    def controller(self, ingress_identity: str = "codex") -> ProjectHubService:
        """A Controller process: its own connection and no memory of another one."""
        service = self.harness.controller(ingress_identity=ingress_identity)
        self.addCleanup(service.close)

        def execute(**kwargs: Any) -> object:
            self.executed.append((kwargs["message"].message_id, kwargs["session"].session_id))
            raise RuntimeError("fictional provider stop")

        cast(Any, service)._run_codex_turn = execute
        return service

    def poll(
        self, service: ProjectHubService, *message_ids: int, faults: tuple[BaseException, ...] = ()
    ) -> FaultyTelegram:
        """Run the real loop until Telegram has no more updates."""
        service._stop = cast(Any, ControlledStop())
        updates = [self.harness.update(number, TOPIC, "do task") for number in message_ids]
        telegram = FaultyTelegram(service, updates, 3)
        telegram.faults = list(faults)
        service.telegram = cast(Any, telegram)
        try:
            service.run_forever()
        finally:
            self.sent += [html for _, _, html in telegram.sent]
        return telegram

    def lose(
        self, service: ProjectHubService, *message_ids: int, faults: tuple[BaseException, ...] = ()
    ) -> FaultyTelegram:
        """Another writer takes the empty topic between the claim and the selection."""
        opened = service.state._sessions_state.open_empty_topic

        def lost(*args: Any) -> object:
            self.harness.select_topic_agent(TOPIC, "codex")
            return opened(*args)

        with patch.object(service.state._sessions_state, "open_empty_topic", lost):
            return self.poll(service, *message_ids, faults=faults)

    def sql(self, statement: str, *values: object) -> list[tuple[Any, ...]]:
        db = sqlite3.connect(self.harness.config.state_path, timeout=5)
        try:
            with db:
                return db.execute(statement, values).fetchall()
        finally:
            db.close()

    def make_due(self) -> None:
        """Let the retry delay and any abandoned send lease pass."""
        self.sql("UPDATE hub_blocker_outbox SET available_at=? WHERE status='pending'", PAST)
        self.sql("UPDATE hub_blocker_outbox SET lease_expires_at=? WHERE status='sending'", PAST)

    def notices(self) -> list[tuple[Any, ...]]:
        """Status and whether Telegram confirmed a message."""
        return self.sql("SELECT status, telegram_message_id IS NOT NULL FROM hub_blocker_outbox")

    def refusals(self) -> int:
        return sum(html.startswith(CHANGED) for html in self.sent)

    def offset(self) -> int | None:
        rows = self.sql("SELECT next_update_id FROM bot_offsets WHERE agent_id='codex'")
        return rows[0][0] if rows else None

    def active_session(self) -> str:
        ((session,),) = self.sql("SELECT session_id FROM agent_sessions WHERE status='active'")
        return session

    def assert_never_executed(self) -> None:
        self.assertEqual(self.executed, [])
        self.assertEqual(self.sql("SELECT 1 FROM turn_dispatches"), [])
        self.assertEqual(self.sql("SELECT 1 FROM provider_jobs"), [])
        self.assertEqual(self.sql("SELECT message_id FROM observed_messages"), [(LOST,)])

    def test_failed_direct_send_is_recovered_once(self) -> None:
        for restarted in (False, True):
            with self.subTest(restarted=restarted):
                self.reset()
                service = self.controller()
                self.lose(service, LOST, faults=(REJECTED,))
                self.assertEqual((self.offset(), self.refusals()), (LOST + 1, 0))
                self.assert_never_executed()
                if restarted:
                    service = self.controller()

                self.make_due()
                self.poll(service)
                self.assertEqual(self.refusals(), 1)
                self.assertEqual(self.notices(), [("delivered", 1)])

                # Neither time nor a Telegram redelivery repeats or executes it.
                self.make_due()
                self.poll(service)
                service.state.set_bot_offset("codex", LOST)
                self.poll(service, LOST)
                self.assertEqual(self.refusals(), 1)
                self.assert_never_executed()

    def test_retry_waits_for_its_delay(self) -> None:
        service = self.controller()
        self.lose(service, LOST, faults=(REJECTED,))
        self.assertEqual(self.notices(), [("pending", 0)])
        self.sql("UPDATE hub_blocker_outbox SET available_at=?", FUTURE)
        self.assertEqual(self.poll(service).attempts, 0)

    def test_redelivery_before_the_retry_adds_no_second_notice(self) -> None:
        service = self.controller()
        self.lose(service, LOST, faults=(REJECTED,))
        self.sql("UPDATE hub_blocker_outbox SET available_at=?", FUTURE)
        service.state.set_bot_offset("codex", LOST)
        self.poll(service, LOST)
        self.assertEqual((self.refusals(), self.notices()), (0, [("pending", 0)]))
        for _ in range(2):
            self.make_due()
            self.poll(service)
        self.assertEqual((self.refusals(), self.notices()), (1, [("delivered", 1)]))
        self.assert_never_executed()

    def test_unknown_send_outcome_is_not_recorded_as_delivery(self) -> None:
        """At-least-once: the notice may appear twice, the input is never executed."""
        service = self.controller()
        self.lose(service, LOST, faults=(TIMED_OUT,))
        self.assertEqual((self.refusals(), self.notices()), (1, [("pending", 0)]))
        for _ in range(3):
            self.make_due()
            self.poll(service)
        self.assertEqual((self.refusals(), self.notices()), (2, [("delivered", 1)]))
        self.assert_never_executed()

    def test_process_loss_during_the_send_keeps_the_notice(self) -> None:
        with self.assertRaises(ProcessLost):
            self.lose(self.controller(), LOST, faults=(ProcessLost(),))
        self.assertEqual(self.notices(), [("sending", 0)])
        service = self.controller()
        self.assertEqual(self.poll(service).attempts, 0)  # The old lease is still valid.
        self.make_due()
        self.poll(service)
        self.assertEqual(self.notices(), [("delivered", 1)])
        self.assert_never_executed()

    def test_failed_notice_write_keeps_the_input_and_its_decision(self) -> None:
        service = self.controller()
        db = service.state._connection
        db.execute(
            "CREATE TEMP TRIGGER fault BEFORE INSERT ON main.hub_blocker_outbox "
            "BEGIN SELECT RAISE(ABORT, 'fictional write fault'); END"
        )
        self.lose(service, LOST, NEXT)
        self.assertEqual((self.offset(), self.refusals(), self.notices()), (None, 0, []))
        self.assert_never_executed()

        db.execute("DROP TRIGGER fault")
        self.poll(service, LOST, NEXT)
        self.assertEqual((self.offset(), self.refusals()), (NEXT + 1, 1))
        self.assertEqual(self.executed, [(NEXT, self.active_session())])

    def test_successful_send_is_not_repeated_and_the_next_message_is_ordinary(self) -> None:
        service = self.controller()
        self.lose(service, LOST)
        self.make_due()
        self.poll(service, NEXT)
        self.assertEqual(self.refusals(), 1)
        self.assertEqual(self.executed, [(NEXT, self.active_session())])

    def test_disposition_of_another_observer_gets_no_refusal(self) -> None:
        service = self.controller()
        service.state.claim_message(CHAT_ID, LOST, observer_agent_id="opencode")
        self.poll(service, LOST)
        self.assertEqual((self.sent, self.notices()), ([], []))
        self.assert_never_executed()

    def test_inline_retry_sends_only_its_own_refusals(self) -> None:
        """Leftover queue notices and another bot's private chat are not touched."""
        HubState.open(self.harness.config.state_path, codex_permission_profile=None).close()
        for key, chat in (("held:example-job", CHAT_ID), ("input_refused:42:7", 42)):
            self.sql(
                "INSERT INTO hub_blocker_outbox (outbox_id,event_key,kind,chat_id,thread_id,"
                "telegram_html,status,available_at,created_at,updated_at) "
                "VALUES (?,?,'rejected',?,1,'foreign','pending',?,?,?)",
                *(key, key, chat, PAST, PAST, PAST),
            )
        self.assertEqual(self.poll(self.controller("hub")).attempts, 0)
        self.assertEqual(self.notices(), [("pending", 0), ("pending", 0)])

    def test_unavailable_outbox_does_not_stop_polling(self) -> None:
        self.harness.select_topic_agent(TOPIC, "codex")
        service = self.controller()
        busy = sqlite3.OperationalError("database is locked")
        with patch.object(service.state, "lease_root_blocker_notice", side_effect=busy):
            self.poll(service, NEXT)
        self.assertEqual([number for number, _ in self.executed], [NEXT])
        self.assertEqual(self.offset(), NEXT + 1)


if __name__ == "__main__":
    unittest.main()
