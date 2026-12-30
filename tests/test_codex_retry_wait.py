"""Codex retry observations cross the worker, queue, status and Telegram boundaries offline."""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from hermes_codex_router.codex_activity import CodexActivityEvent, normalize_codex_activity
from hermes_codex_router.codex_appserver import CodexAppServerClient
from hermes_codex_router.execution_journal import ExecutionJournal
from hermes_codex_router.hub_config import HubTelegramBot
from hermes_codex_router.outbox_sender import TelegramOutboxSender
from hermes_codex_router.task_activity_binding import current_retry_wait
from hermes_codex_router.task_notice_sender import deliver_task_notice
from hermes_codex_router.topic_panel_snapshot import read_panel_snapshot
from hermes_codex_router.topic_panel_view import render_panel_body
from hermes_codex_router.worker_activity import codex_activity_for_turn
from tests import test_task_activity
from tests.hub_service_harness import CHAT_ID, CODEX, THREAD_ID, HubHarness
from tests.test_codex_appserver import FakeTransport
from tests.test_outbox_sender import Bot


def retry(code: object = 429, **params):
    return {
        "method": "error",
        "params": {
            "threadId": "thread",
            "turnId": "turn",
            "willRetry": True,
            "error": {
                "message": "private 429 retry in 999 seconds",
                "codexErrorInfo": {"responseStreamDisconnected": {"httpStatusCode": code}},
            },
            **params,
        },
    }


def observed(message: object) -> CodexActivityEvent | None:
    return normalize_codex_activity(message, expected_thread_id="thread", expected_turn_id="turn")


def retry_event() -> CodexActivityEvent:
    event = observed(retry())
    assert event is not None
    return event


class CodexRetryWaitTests(unittest.TestCase):
    def test_only_exact_typed_http_429_has_the_rate_limit_label(self):
        self.assertEqual(
            observed(retry()), CodexActivityEvent("retrying", "http_429", "thread", "turn")
        )
        for message in (
            retry("429"),
            retry(429.0),
            retry(None),
            retry(503),
            retry(True),
            retry(threadId="other"),
            retry(turnId="other"),
            retry(willRetry=1),
            retry(willRetry=False),
            retry(error={"message": "HTTP 429"}),
            retry(
                error={"codexErrorInfo": {"responseStreamDisconnected": {"httpStatusCode": 429}}}
            ),
            retry(
                error={
                    "message": "Example",
                    "codexErrorInfo": {"responseStreamDisconnected": "429"},
                }
            ),
            retry(
                error={
                    "message": "Example",
                    "codexErrorInfo": {
                        "responseStreamDisconnected": {"httpStatusCode": 429},
                        "other": {},
                    },
                }
            ),
        ):
            with self.subTest(message=message):
                self.assertNotEqual(getattr(observed(message), "category", None), "http_429")

    def scenario(self):
        f = test_task_activity.TaskActivityTests()
        f.setUp()
        self.addCleanup(f.tearDown)
        f.bind()
        return f

    def test_late_429_replaces_only_unattempted_warning_and_keeps_receipts(self):
        for sent in (False, True):
            with self.subTest(sent=sent):
                f = self.scenario()
                (ordinary,) = f.evaluate(300)
                bot = Bot()
                if sent:
                    deliver_task_notice(
                        f.notices, bot, "sender", now=f.now + timedelta(seconds=300)
                    )
                for seconds in (301, 400):
                    f.state.record_activity(
                        "job", "lease", retry_event(), now=f.now + timedelta(seconds=seconds)
                    )
                self.assertEqual(f.evaluate(700), ())
                for seconds in (601, 702):
                    deliver_task_notice(
                        f.notices, bot, "sender", now=f.now + timedelta(seconds=seconds)
                    )
                self.assertEqual(len(bot.sent), 1)
                self.assertEqual("429" in bot.sent[0][2], not sent)
                prior = f.notices.get_notice(ordinary.notice_id)
                self.assertEqual(prior.telegram_message_id, 1 if sent else None)
                self.assertEqual(prior.status, "delivered" if sent else "superseded")
                self.assertEqual(f.row()["episode"], 0)
                self.assertEqual(f.row()["last_meaningful_at"], f.now.isoformat())

    def test_approval_and_stop_take_precedence_over_wait(self):
        for reason in ("approval", "stop", "changed_turn", "progress"):
            with self.subTest(reason=reason):
                f = self.scenario()
                f.state.record_activity("job", "lease", retry_event(), now=f.now)
                if reason == "approval":
                    f.event("approval_requested", request=1)
                    f.state.record_activity(
                        "job", "lease", retry_event(), now=f.now + timedelta(seconds=2)
                    )
                elif reason == "stop":
                    with f.transaction():
                        f.db.execute(
                            "INSERT INTO provider_stop_requests VALUES('stop',1,-1001234567890,?,'pending')",
                            (f.now.isoformat(),),
                        )
                elif reason == "progress":
                    f.event(seconds=1)
                else:
                    with f.transaction():
                        f.db.execute(
                            "UPDATE provider_execution_checkpoints SET provider_turn_id='other'"
                        )
                bot = Bot()
                for _ in range(2):
                    deliver_task_notice(
                        f.notices, bot, "sender", now=f.now + timedelta(seconds=300)
                    )
                self.assertEqual(len(bot.sent), int(reason == "approval"))
                if bot.sent:
                    self.assertIn("Codex/tlive", bot.sent[0][2])
                if reason == "progress":
                    self.assertEqual(len(f.evaluate(301)), 1)

    def test_unknown_telegram_receipt_never_resends_after_another_429(self):
        f = self.scenario()
        bot = Bot(fail=True)
        for seconds in (0, 500):
            f.state.record_activity(
                "job", "lease", retry_event(), now=f.now + timedelta(seconds=seconds)
            )
            deliver_task_notice(
                f.notices, bot, "sender", now=f.now + timedelta(seconds=seconds + 300)
            )
        self.assertEqual(len(bot.sent), 1)
        self.assertEqual(
            tuple(
                f.db.execute("SELECT status,attempt_count FROM task_lifecycle_notices").fetchone()
            ),
            ("unknown", 1),
        )

    def test_telegram_rejection_rechecks_before_resending(self):
        f = self.scenario()
        f.state.record_activity("job", "lease", retry_event(), now=f.now)
        due = f.now + timedelta(seconds=300)
        row = f.notices.lease_notice("sender", now=due)
        assert row and row.lease_token
        f.notices.begin_send(row.notice_id, row.lease_token, now=due)
        f.notices.retry_rejected(
            row.notice_id, row.lease_token, error_code="rejected", available_at=due, now=due
        )
        f.event(seconds=301)
        bot = Bot()
        deliver_task_notice(f.notices, bot, "sender", now=due + timedelta(seconds=2))
        self.assertFalse(bot.sent)
        self.assertEqual(f.notices.get_notice(row.notice_id).attempt_count, 1)

    def test_wait_is_quiet_after_one_second_or_when_lease_or_generation_changes(self):
        for mutation in (
            "UPDATE provider_jobs SET lease_token='replacement'",
            "UPDATE provider_jobs SET lease_expires_at='2025-01-01T00:00:00+00:00'",
            "UPDATE agent_sessions SET generation=2",
            "UPDATE agent_sessions SET writer_mode='local'",
            "UPDATE provider_execution_checkpoints SET completed_text='Done'",
            "UPDATE topics SET thread_id=8",
        ):
            with self.subTest(mutation=mutation):
                f = self.scenario()
                f.state.record_activity("job", "lease", retry_event(), now=f.now)
                self.assertTrue(current_retry_wait(f.db, "job", f.now.isoformat()))
                with f.transaction():
                    f.db.execute(mutation)
                self.assertFalse(
                    current_retry_wait(f.db, "job", (f.now + timedelta(seconds=1)).isoformat())
                )
                bot = Bot()
                deliver_task_notice(f.notices, bot, "sender", now=f.now + timedelta(seconds=300))
                self.assertFalse(bot.sent)

    def test_bounded_metadata_cannot_leave_unobservable_wait(self):
        f = self.scenario()
        with patch("hermes_codex_router.task_activity.MAX_ACTIVITY_ENTRIES", 1):
            f.event(seconds=1)
            f.state.record_activity("job", "lease", retry_event(), now=f.now + timedelta(seconds=2))
            self.assertFalse(
                current_retry_wait(f.db, "job", (f.now + timedelta(seconds=3)).isoformat())
            )
            self.assertEqual(len(f.evaluate(301)), 1)

    def test_short_retry_is_quiet_and_observation_fault_does_not_drop_result(self):
        for scenario in ("short", "fault"):
            with self.subTest(scenario=scenario):
                self.check_transport(scenario)

    def test_real_status_command_and_one_delayed_warning_survive_sender_restart(self):
        for scenario in ("long", "tool"):
            with self.subTest(scenario=scenario):
                self.check_transport(scenario)

    def check_transport(self, scenario):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        hub = HubHarness(Path(directory))
        self.addCleanup(hub.close)
        session = hub.activate(CODEX, provider_session_id="thread")
        state = hub.service.state
        job, _ = state.enqueue_provider_job(
            idempotency_key="example:retry",
            chat_id=CHAT_ID,
            message_id=99,
            topic_id=hub.topic().topic_id,
            agent_id="codex",
            session_id=session.session_id,
            session_generation=session.generation,
            model=session.model,
            effort=session.effort,
            payload_text="Example",
        )
        lease = state.lease_provider_job("codex", "example-worker", lease_seconds=3600)
        assert lease is not None and lease.lease_token
        token = lease.lease_token
        state.mark_provider_job_executing(job.job_id, token)
        journal = ExecutionJournal(state)
        journal.record_thread(job.job_id, token, "thread", hub.root)
        config = replace(
            hub.config,
            hub_bot=HubTelegramBot("example_hub_bot", hub.root / "unused"),
            queue_runtime="external",
            outbox_runtime="external",
            external_worker_agent_ids=("codex",),
            task_no_progress_seconds=17,
            task_tool_no_progress_seconds=71,
        )
        transport = FakeTransport(
            [
                {"id": 1, "result": {"turn": {"id": "turn"}}},
                retry(),
                retry(),
                {
                    "method": "item/completed",
                    "params": {
                        "threadId": "thread",
                        "turnId": "turn",
                        "item": {
                            "type": "agentMessage",
                            "id": "item",
                            "phase": "final_answer",
                            "text": "Done",
                        },
                    },
                },
                {
                    "method": "turn/completed",
                    "params": {
                        "threadId": "thread",
                        "turn": {"id": "turn", "status": "completed"},
                    },
                },
            ]
        )
        if scenario == "tool":
            transport.incoming.insert(
                1,
                {
                    "method": "item/started",
                    "params": {
                        "threadId": "thread",
                        "turnId": "turn",
                        "item": {
                            "id": "command",
                            "type": "commandExecution",
                            "status": "inProgress",
                        },
                    },
                },
            )
        client = CodexAppServerClient(transport, initialized=True)
        now = datetime.now(UTC)
        bot = Bot()

        def send_at(seconds, expected):
            sender = TelegramOutboxSender(config, telegram_bots={"codex": Bot(), "hub": bot})
            try:
                sender.run_cycle(now=now + timedelta(seconds=seconds))
                self.assertEqual(len(bot.sent), expected)
            finally:
                sender.close()

        def check_wait(*, timeout):
            message = original_receive(timeout=timeout)
            if message.get("method") == "item/completed":
                self.assertTrue(hub.send("/status"))
                if scenario == "fault":
                    self.assertNotIn("429", hub.last_reply)
                    return message
                self.assertIn("429", hub.last_reply)
                self.assertLessEqual(len(hub.last_reply), 220)
                self.assertIn("срок неизвестен", hub.last_reply.lower())
                self.assertNotIn("private", hub.last_reply)
                self.assertNotIn("квот", hub.last_reply.lower())
                if scenario == "short":
                    send_at(1, 0)
                    return message
                panel = render_panel_body(
                    read_panel_snapshot(
                        state._connection,
                        topic_id=hub.topic().topic_id,
                        now=now + timedelta(seconds=610),
                        agent_names={},
                    )
                )
                self.assertIn("429", panel)
                self.assertNotIn("Новых наблюдаемых событий нет", panel)
                delay = 71 if scenario == "tool" else 17
                for seconds, expected in ((delay - 1, 0), (delay, 1), (700, 1)):
                    send_at(seconds, expected)
                self.assertEqual(bot.sent[0][:2], (CHAT_ID, THREAD_ID))
                self.assertIn("429", bot.sent[0][2])
                self.assertIn("/stop", bot.sent[0][2])
                self.assertIn("сообщил", bot.sent[0][2])
                self.assertIn("срок неизвестен", bot.sent[0][2].lower())
                self.assertLessEqual(len(bot.sent[0][2]), 400)
                self.assertNotIn("private", bot.sent[0][2])
            return message

        original_receive = transport.receive
        with codex_activity_for_turn(
            client, state, config, job.job_id, token, hub.root, clock=lambda: now
        ) as accepted:
            turn = client.start_turn(
                thread_id="thread",
                cwd=hub.root,
                text="Example",
                model="gpt-example",
                effort="high",
            )
            journal.record_turn(job.job_id, token, turn)
            accepted("thread", turn)
            if scenario == "fault":
                self.enterContext(
                    patch(
                        "hermes_codex_router.task_lifecycle.TaskLifecycleState.prepare_notice_in_transaction",
                        side_effect=RuntimeError("injected observer fault"),
                    )
                )
            with patch.object(transport, "receive", side_effect=check_wait):
                result = client.wait_for_turn(turn)
            self.assertEqual(result.text, "Done")
            journal.record_completion(job.job_id, token, result.text)
        send_at(720, int(scenario in ("long", "tool")))
        self.assertTrue(hub.send("/status"))
        self.assertNotIn("429", hub.last_reply)
        self.assertEqual(hub.client.turns, 0)
        self.assertEqual([m["method"] for m in transport.sent], ["turn/start"])
