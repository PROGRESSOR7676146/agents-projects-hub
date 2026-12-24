"""Offline Controller, sender, immutable spool and SQLite. Telegram is fictional."""

import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from hermes_codex_router.artifacts import artifact_spool_root, spool_staged_artifacts
from hermes_codex_router.hub_config import HubTelegramBot
from hermes_codex_router.metadata import format_agent_response
from hermes_codex_router.outbox_sender import TelegramOutboxSender
from hermes_codex_router.telegram import TelegramError
from tests.hub_service_harness import CHAT_ID, CODEX, THREAD_ID, HubHarness
from tests.test_telegram_delivery_hold_ux import _callback_update


class RecoveryFixture(unittest.TestCase):
    handoff_case = False

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.hub = HubHarness(Path(tmp.name))
        self.addCleanup(self.hub.close)
        self.hub.with_config(
            session_handoff=True,
            hub_bot=HubTelegramBot("example_hub_bot", Path(tmp.name) / "bot", telegram_user_id=700),
            queue_runtime="external",
            outbox_runtime="external",
            external_worker_agent_ids=("codex",),
        )
        self.hub.service.ingress_identity = "hub"
        self.config = self.hub.service.config
        self.state = self.hub.service.state
        self.db = self.state._connection
        self.topic = self.hub.topic()
        self.session = self.hub.activate(CODEX)
        self.job = self.enqueue(41)
        leased = self.state.lease_provider_job("codex", "worker")
        assert leased is not None and leased.lease_token is not None
        self.state.mark_provider_job_executing(self.job.job_id, leased.lease_token)
        folder = self.hub.root / ".hub" / "staging" / self.job.job_id
        folder.mkdir(parents=True)
        source = folder / "example.jpg"
        source.write_bytes(b"fictional photograph")
        (self.file,) = spool_staged_artifacts(
            self.hub.root, self.job.job_id, artifact_spool_root(self.config.state_path)
        )
        source.write_bytes(b"different")
        from hermes_codex_router.session_handoff import project_setting

        project_setting(self.state, True)
        self.state.commit_provider_result(
            self.job.job_id,
            leased.lease_token,
            visible_response="Result\n[[handoff]]" if self.handoff_case else "Result",
            telegram_html=format_agent_response(
                "Result\n[[handoff]]" if self.handoff_case else "Result\n[[choices: Yes | No]]", {}
            ),
            sender_agent_id="codex",
            artifacts=(self.file,),
        )
        if not self.handoff_case:
            self.tail = self.enqueue(42)
        self.bot = Mock()
        self.bot.send_html.return_value = 701
        self.bot.send_document.return_value = 702
        self.control = Mock()
        self.control.send_html.side_effect = range(901, 950)
        self.control.call.return_value = {"message_id": 901, "chat": {"id": CHAT_ID}}
        self.now = datetime.now(timezone.utc) + timedelta(seconds=1)
        self.sender = self.start()
        self.assertTrue(self.sender._deliver_one("codex", now=self.now))

    def start(self):
        sender = TelegramOutboxSender(
            self.config, telegram_bots={"codex": self.bot, "hub": self.control}
        )
        self.addCleanup(sender.close)
        return sender

    def enqueue(self, i, *, notices=False):
        return self.state.enqueue_provider_job(
            idempotency_key=f"telegram:{CHAT_ID}:{i}",
            chat_id=CHAT_ID,
            message_id=i,
            topic_id=self.topic.topic_id,
            agent_id="codex",
            session_id=self.session.session_id,
            session_generation=self.session.generation,
            provider_session_id=self.session.provider_session_id,
            model=self.session.model,
            effort=self.session.effort,
            payload_text="Saved input",
            context_watermark=None,
            handoff_id=None,
            prepare_task_notices=notices,
        )[0]

    def cycle(self, count=5):
        self.now = max(self.now, datetime.now(timezone.utc))
        for _ in range(count):
            self.sender.run_cycle(now=self.now)

    def original(self):
        return self.state.get_telegram_outbox_for_job(self.job.job_id)

    def edits(self):
        return [
            call.kwargs
            for call in self.control.call.call_args_list
            if call.args[0] == "editMessageText"
        ]

    def park(self):
        self.bot.send_document.side_effect = TimeoutError()
        self.assertTrue(self.sender._deliver_one("codex", now=self.now))
        self.bot.send_document.side_effect = None
        self.assertEqual(self.original().status, "unknown")
        self.cycle()
        self.assertEqual(self.bot.send_document.call_count, 1)
        warning = self.control.send_html.call_args
        self.assertIn("дубл", warning.args[2])
        buttons = warning.kwargs["reply_markup"]["inline_keyboard"]
        self.assertEqual(
            [b["text"] for row in buttons for b in row],
            [
                "▶️ Продолжить без повтора",
                "📤 Дослать с возможным дублем",
                "Текст в личные сообщения",
            ],
        )
        self.buttons = [row[0]["callback_data"] for row in buttons]
        self.data = self.buttons[1]
        self.message = 901
        self.attempt = self.db.execute(
            "SELECT attempt_id FROM telegram_send_attempts WHERE part_index=2"
        ).fetchone()[0]

    def click(self, **kwargs):
        self.hub.service.handle_update(
            _callback_update(kwargs.pop("message_id", self.message), self.data, **kwargs)
        )
        # The Controller records acceptance using wall time. The next sender
        # cycle cannot predate it, even when setup was slow or time was advanced.
        self.now = max(self.now, datetime.now(timezone.utc))


class ReminderTests(RecoveryFixture):
    handoff_case = True

    def test_continue_from_last_reminder(self):
        self.check_reminders(0)

    def test_resend_from_last_reminder(self):
        self.check_reminders(1)

    def check_reminders(self, action):
        from hermes_codex_router.session_handoff_callback import _resolve, _session_refusal

        self.park()
        self.enqueue(43, notices=True)
        last = self.enqueue(44, notices=True)
        self.cycle()
        warnings = self.control.send_html.call_args_list
        self.assertEqual(len(warnings), 3)
        for w in warnings:
            self.assertNotIn("компьютер", w.args[2])
            for fact in ("Текст", "вложени", "смен", "сессии", "дубл"):
                self.assertIn(fact, w.args[2])
        tokens = [
            [r[0]["callback_data"] for r in w.kwargs["reply_markup"]["inline_keyboard"]]
            for w in warnings
        ]
        self.assertEqual(len({r[action] for r in tokens}), 3)
        self.message = 903
        self.data = tokens[1][action]
        self.click()
        self.assertTrue(self.state.delivery.recovery.blocked(self.job.job_id))
        self.data = tokens[2][action]
        self.click(sender_id=123)
        self.assertTrue(self.state.delivery.recovery.blocked(self.job.job_id))
        self.click(callback_id="decide")
        self.data = tokens[0][1 - action]
        self.click(message_id=901, callback_id="competing")
        self.sender.close()
        self.sender = self.start()
        self.assertTrue(self.state.topic_has_pending_provider_job(self.topic.topic_id))
        self.bot.send_document.side_effect = TimeoutError()
        for i in (43, 44):
            leased = self.state.lease_provider_job("codex", "worker")
            assert leased is not None and leased.lease_token is not None
            self.assertEqual(leased.message_id, i)
            self.state.mark_provider_job_executing(leased.job_id, leased.lease_token)
            self.state.commit_provider_result(
                leased.job_id,
                leased.lease_token,
                visible_response="Next\n[[handoff]]",
                telegram_html=format_agent_response("Next\n[[handoff]]", {}),
                sender_agent_id="codex",
            )
            self.now = max(self.now, datetime.now(timezone.utc))
            self.bot.send_html.return_value += 1
            while self.sender._deliver_one("codex", now=self.now):
                pass
        self.assertIsNone(_session_refusal(self.state, self.topic.topic_id, last))
        active = self.state.active_session(self.topic.topic_id)
        assert active is not None
        self.assertEqual(active.session_id, self.session.session_id)
        self.cycle(12)
        self.assertEqual(self.bot.send_document.call_count, 1 + action)
        self.assertEqual(self.bot.send_html.call_count, 3)
        topic = self.state.get_topic(self.topic.topic_id)
        card, refusal = _resolve(
            self.state, CHAT_ID, THREAD_ID, 905, topic, topic.topic_id, topic.project_id, None
        )
        self.assertIsNone(refusal)
        assert card is not None
        self.assertEqual(card.job.job_id, last.job_id)
        self.assertEqual(self.original().status, "unknown")
        self.assertEqual(
            {
                e["message_id"]
                for e in self.edits()
                if not json.loads(e["reply_markup"])["inline_keyboard"]
            },
            {901, 902, 903},
        )
        self.assertIsNone(self.state.lease_provider_job("codex", "worker"))
        self.assertIsNone(_session_refusal(self.state, self.topic.topic_id, last))
        self.data = self.control.send_html.call_args_list[4].kwargs["reply_markup"][
            "inline_keyboard"
        ][0][0]["callback_data"]
        self.message = 905
        with patch.object(self.hub.service.telegram, "call", create=True):
            self.click(callback_id="handoff")
            self.click(callback_id="used")
        successor = self.state.active_session(self.topic.topic_id)
        assert successor is not None
        self.assertNotEqual(successor.session_id, self.session.session_id)
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM provider_jobs WHERE session_id=?", (successor.session_id,)
            ).fetchone()[0],
            1,
        )


class TopicRecoveryTests(RecoveryFixture):
    def test_late_confirmation_does_not_restart_a_skipped_tail(self):
        self.park()
        self.data = self.buttons[0]
        self.click()
        self.late()
        self.cycle()
        self.assertEqual(self.control.send_html.call_count, 1)
        self.assertEqual(self.original().status, "unknown")
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM telegram_send_receipts").fetchone()[0], 2
        )
        self.assertIsNotNone(self.state.lease_provider_job("codex", "worker"))

    def test_lost_primary_warning_does_not_disable_new_reminder(self):
        self.bot.send_document.side_effect = TimeoutError()
        self.sender._deliver_one("codex", now=self.now)
        self.control.send_html.side_effect = TimeoutError()
        self.cycle()
        self.enqueue(43, notices=True)
        self.control.send_html.side_effect = range(904, 910)
        self.bot.send_document.side_effect = None
        self.cycle()
        self.message = 904
        self.data = self.control.send_html.call_args.kwargs["reply_markup"]["inline_keyboard"][1][
            0
        ]["callback_data"]
        self.click()
        self.cycle()
        self.assertEqual(self.bot.send_document.call_count, 2)
        self.assertEqual(self.edits()[-1]["message_id"], 904)
        self.assertIsNotNone(self.state.lease_provider_job("codex", "worker"))

    def test_stale_reminder_suppressed_before_send(self):
        self.park()
        self.enqueue(43, notices=True)
        self.data = self.buttons[0]
        self.click()
        self.cycle()
        self.assertEqual(self.control.send_html.call_count, 1)

    def test_queue_reminder_can_precede_first_warning(self):
        self.reminder_first("pending")

    def test_rejected_warning_not_retried_after_decision(self):
        self.reminder_first("rejected")

    def test_inflight_warning_retires_after_early_decision(self):
        self.reminder_first("inflight")

    def test_rejected_reminder_not_retried_after_decision(self):
        self.park()
        self.enqueue(43, notices=True)
        self.control.send_html.side_effect = TelegramError(
            "pause", failure_class="api_http", status_code=429, retry_after=15
        )
        self.cycle()
        self.data = self.buttons[0]
        self.click()
        self.now += timedelta(minutes=1)
        self.cycle()
        self.assertEqual(self.control.send_html.call_count, 2)
        self.assertEqual(
            self.db.execute(
                "SELECT status FROM task_lifecycle_notices WHERE kind='queued' AND attempt_count=1"
            ).fetchone()[0],
            "superseded",
        )

    def test_retried_reminder_for_new_gap_owns_its_receipt(self):
        self.park()
        self.enqueue(43, notices=True)
        self.control.send_html.side_effect = TelegramError(
            "pause", failure_class="api_http", status_code=429, retry_after=15
        )
        self.cycle()
        self.late()
        self.control.send_html.side_effect = TimeoutError()
        self.assertTrue(self.sender._deliver_one("codex", now=self.now))
        self.control.send_html.side_effect = range(910, 920)
        self.now += timedelta(minutes=1)
        self.assertTrue(self.sender._deliver_task_notice_one(now=self.now))
        self.data = self.control.send_html.call_args.kwargs["reply_markup"]["inline_keyboard"][0][
            0
        ]["callback_data"]
        self.message = 910
        self.cycle()
        self.assertNotIn(self.message, [e["message_id"] for e in self.edits()])
        self.click()
        self.cycle()
        self.assertFalse(self.state.delivery.recovery.blocked(self.job.job_id))
        self.assertEqual([e["message_id"] for e in self.edits()].count(self.message), 1)

    def test_rejected_primary_then_new_gap_keeps_its_keyboard(self):
        self.primary_retry_with_late_receipt(delay_tail=False)

    def test_rejected_primary_can_serve_a_later_gap_after_suppression(self):
        self.primary_retry_with_late_receipt(delay_tail=True)

    def primary_retry_with_late_receipt(self, *, delay_tail):
        self.bot.send_document.side_effect = TimeoutError()
        self.assertTrue(self.sender._deliver_one("codex", now=self.now))
        self.control.send_html.side_effect = TelegramError(
            "pause", failure_class="api_http", status_code=429, retry_after=15
        )
        self.cycle(1)
        self.attempt = self.db.execute("SELECT source FROM telegram_topic_recoveries").fetchone()[0]
        self.late()
        if delay_tail:
            self.control.send_html.side_effect = TelegramError(
                "pause", failure_class="api_http", status_code=429, retry_after=120
            )
            self.assertTrue(self.sender._deliver_one("codex", now=self.now))
            self.now += timedelta(seconds=45)
            self.assertTrue(self.sender._deliver_task_notice_one(now=self.now))
            self.assertEqual(
                self.db.execute(
                    "SELECT status FROM task_lifecycle_notices WHERE kind='delivery_wait'"
                ).fetchone()[0],
                "superseded",
            )
        self.now += timedelta(minutes=3)
        self.control.send_html.side_effect = TimeoutError()
        self.assertTrue(self.sender._deliver_one("codex", now=self.now))
        self.assertEqual(self.original().status, "unknown")
        self.control.send_html.side_effect = range(917, 930)
        self.sender.close()
        self.sender = self.start()
        self.cycle()
        self.assertEqual(
            self.db.execute(
                "SELECT attempt_count,telegram_message_id FROM task_lifecycle_notices WHERE kind='delivery_wait'"
            ).fetchone()[:],
            (2, 917),
        )
        self.assertNotIn(917, [e["message_id"] for e in self.edits()])
        self.message = 917
        self.data = self.control.send_html.call_args.kwargs["reply_markup"]["inline_keyboard"][0][
            0
        ]["callback_data"]
        self.click()
        self.cycle()
        self.assertFalse(self.state.delivery.recovery.blocked(self.job.job_id))
        self.assertEqual(self.bot.send_document.call_count, 1)
        self.assertEqual([e["message_id"] for e in self.edits()], [917])

    def reminder_first(self, phase):
        self.bot.send_document.side_effect = TimeoutError()
        self.sender._deliver_one("codex", now=self.now)
        self.enqueue(43, notices=True)
        self.cycle(1)
        first = self.control.send_html.call_args_list[0]
        self.assertEqual(first.kwargs["reply_to_message_id"], 43)
        self.message = 901
        self.data = first.kwargs["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        if phase == "rejected":
            self.control.send_html.side_effect = TelegramError(
                "pause", failure_class="api_http", status_code=429, retry_after=15
            )
            self.assertTrue(self.sender._deliver_task_notice_one(now=self.now))
        if phase == "inflight":

            def during_send(*args, **kwargs):
                self.click()
                self.sender._deliver_recovery_one(now=self.now)
                return 902

            self.control.send_html.side_effect = during_send
            self.assertTrue(self.sender._deliver_task_notice_one(now=self.now))
        else:
            self.click()
        self.control.send_html.side_effect = range(903, 913)
        self.now += timedelta(minutes=1)
        self.cycle()
        self.assertEqual(self.control.send_html.call_count, 1 if phase == "pending" else 2)
        if phase == "inflight":
            self.assertEqual({e["message_id"] for e in self.edits()}, {901, 902})
        else:
            self.assertEqual(
                self.db.execute(
                    "SELECT status FROM task_lifecycle_notices WHERE kind='delivery_wait'"
                ).fetchone()[0],
                "superseded",
            )
        self.assertFalse(self.state.delivery.recovery.blocked(self.job.job_id))
        self.assertEqual(self.bot.send_document.call_count, 1)

    def test_old_consent_and_old_copy_permission_never_gain_session_authority(self):
        self.park()
        self.release()
        self.state.request_emergency_stop(
            topic_id=self.topic.topic_id, chat_id=CHAT_ID, message_id=43, target_agent_id="codex"
        )
        self.assertTrue(self.state.topic_has_pending_provider_job(self.topic.topic_id))
        self.data = (
            "repair:" + self.db.execute("SELECT token FROM telegram_topic_recoveries").fetchone()[0]
        )
        self.click()
        self.assertTrue(self.state.topic_has_pending_provider_job(self.topic.topic_id))
        self.assertIsNone(
            self.db.execute(
                "SELECT decision FROM telegram_recovery_cards WHERE decision IS NOT NULL"
            ).fetchone()
        )

    def test_private_text_is_not_a_decision(self):
        self.park()
        self.data = self.buttons[2]
        with patch.object(self.hub.service.telegram, "send_html", return_value=987) as send:
            self.click()
            self.assertIn("Result", send.call_args.args[2])
            self.assertIn("Вложения", send.call_args.args[2])
        self.assertTrue(self.state.delivery.recovery.blocked(self.job.job_id))
        self.assertEqual(self.bot.send_document.call_count, 1)

    def test_click_restart_and_queue(self):
        self.park()
        for bad in (
            {"message_sender_id": 701},
            {"sender_id": 123},
            {"thread_id": THREAD_ID + 1},
            {"message_id": 999},
        ):
            self.click(**bad)
        self.cycle()
        self.assertEqual(self.bot.send_document.call_count, 1)
        self.click()
        self.click(callback_id="again")
        self.sender.close()
        self.sender = self.start()
        self.assertFalse(self.state.delivery.recovery.blocked(self.job.job_id))
        self.cycle(1)
        self.cycle()
        self.assertEqual(self.bot.send_document.call_count, 2)
        self.assertEqual(self.bot.send_html.call_count, 1)
        call = self.bot.send_document.call_args
        self.assertEqual(call.args, (CHAT_ID, THREAD_ID, self.file.path))
        self.assertEqual(self.file.path.read_bytes(), b"fictional photograph")
        self.assertIn("Копия", call.kwargs["caption"])
        self.assertEqual(self.control.send_html.call_count, 2)
        self.assertEqual(self.control.send_html.call_args.args[:2], (CHAT_ID, THREAD_ID))
        self.assertTrue(self.control.send_html.call_args.kwargs["reply_markup"])
        self.assertEqual(self.original().status, "unknown")
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM telegram_send_receipts").fetchone()[0], 1
        )
        resumed = self.state.lease_provider_job("codex", "worker")
        assert resumed is not None
        self.assertEqual(resumed.job_id, self.tail.job_id)
        self.assertEqual(json.loads(self.edits()[-1]["reply_markup"])["inline_keyboard"], [])
        self.click()
        self.cycle()
        self.assertEqual(self.bot.send_document.call_count, 2)

    def test_copy_timeout_does_not_authorize_a_second_copy(self):
        self.park()
        self.click()
        self.bot.send_document.side_effect = TimeoutError()
        self.cycle()
        self.click()
        self.sender.close()
        self.sender = self.start()
        self.now += timedelta(hours=1)
        self.cycle()
        self.assertEqual(self.bot.send_document.call_count, 2)
        self.assertIsNotNone(self.state.lease_provider_job("codex", "worker"))
        self.assertIn("не подтверждена", self.edits()[-1]["text"])
        self.assertEqual(self.control.send_html.call_count, 1)

    def late(self):
        self.state.delivery.mark_outbox_delivered(
            self.original().outbox_id,
            self.attempt,
            part_index=2,
            telegram_message_id=777,
            now=self.now,
        )

    def test_late_receipt_wins_even_after_click(self):
        self.park()
        self.click()
        self.late()
        self.cycle()
        self.assertEqual(self.bot.send_document.call_count, 1)
        self.assertEqual(self.original().status, "unknown")
        self.assertEqual(self.control.send_html.call_count, 2)
        self.assertEqual(json.loads(self.edits()[-1]["reply_markup"])["inline_keyboard"], [])

    def test_retry_and_cooldown_survive_restart(self):
        self.bot.send_document.side_effect = TelegramError(
            "wait", failure_class="api_http", status_code=429, retry_after=40
        )
        self.sender._deliver_one("codex", now=self.now)
        self.sender.close()
        self.sender = self.start()
        self.bot.send_document.side_effect = None
        self.cycle()
        self.assertEqual(self.bot.send_document.call_count, 1)
        self.now += timedelta(seconds=41)
        self.cycle()
        self.assertEqual(self.original().status, "delivered")
        self.assertEqual(self.bot.send_html.call_count, 1)
        self.assertEqual(self.bot.send_document.call_count, 2)
        self.assertNotIn("Копия", self.bot.send_document.call_args.kwargs["caption"])
        self.assertEqual(self.control.send_html.call_count, 1)

    def release(self):
        box = self.original().outbox_id
        preview = self.state.preview_delivery_hold(box)
        self.state.release_delivery_hold(
            box, expected_snapshot=preview.snapshot, continue_without_confirmed_delivery=True
        )

    def test_permission_to_continue_does_not_discard_the_file(self):
        self.park()
        self.release()
        self.click()
        self.cycle()
        self.assertEqual(self.bot.send_document.call_count, 2)
        self.assertEqual(self.original().status, "unknown")
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM telegram_delivery_hold_dispositions").fetchone()[
                0
            ],
            1,
        )
        self.late()
        self.cycle()
        self.assertEqual(self.original().status, "unknown")
        self.assertEqual(self.control.send_html.call_count, 2)

    def test_late_receipt_after_queue_consent_recovers_only_tail_without_click(self):
        self.park()
        self.release()
        self.late()
        self.cycle()
        self.assertEqual(self.bot.send_document.call_count, 1)
        self.assertEqual(self.original().status, "unknown")
        self.assertEqual(self.control.send_html.call_count, 2)
        self.assertTrue(self.control.send_html.call_args.kwargs["reply_markup"])
        self.click()
        self.cycle()
        self.assertEqual(self.bot.send_document.call_count, 1)

    def test_policy_can_continue_but_a_stop_still_cancels_and_old_controls_stay_dead(self):
        self.state.set_topic_delivery_policy(self.topic.topic_id, enabled=True)
        self.park()
        self.state.request_emergency_stop(
            topic_id=self.topic.topic_id, chat_id=CHAT_ID, message_id=43, target_agent_id="codex"
        )
        self.assertEqual(self.state.get_provider_job(self.tail.job_id).status, "cancelled")
        self.state.new_active_session(
            self.topic.topic_id, expected_session_id=self.session.session_id
        )
        self.click()
        self.cycle()
        self.assertEqual(self.bot.send_document.call_count, 2)
        self.assertIsNone(self.control.send_html.call_args.kwargs["reply_markup"])
        self.assertIsNone(self.state.lease_provider_job("codex", "worker"))
        self.assertEqual(self.state.get_provider_job(self.tail.job_id).status, "cancelled")

    def test_changed_file_does_not_fall_back_to_staging(self):
        self.park()
        self.file.path.write_bytes(b"wrong file")
        self.click()
        self.cycle()
        self.assertEqual(self.bot.send_document.call_count, 1)
        self.assertIsNotNone(self.state.lease_provider_job("codex", "worker"))
        self.assertIn("Не удалось", self.edits()[-1]["text"])

    def test_expired_callback_and_snapshot_drift(self):
        self.park()
        self.now += timedelta(days=8)
        self.cycle()
        self.click()
        self.cycle()
        self.assertEqual(self.bot.send_document.call_count, 1)
        self.data = json.loads(self.edits()[-1]["reply_markup"])["inline_keyboard"][1][0][
            "callback_data"
        ]
        with self.db:
            self.db.execute(
                "UPDATE telegram_outbox_parts SET telegram_html='changed' WHERE part_index=3"
            )
        self.click()
        self.cycle()
        self.assertEqual(self.bot.send_document.call_count, 1)
        self.assertIsNone(self.state.lease_provider_job("codex", "worker"))

    def test_crash_after_copy_fence_no_replay_then_late_original(self):
        self.park()
        self.click()
        self.bot.send_document.side_effect = SystemExit
        with self.assertRaises(SystemExit):
            self.cycle()
        self.bot.send_document.side_effect = None
        self.sender.close()
        self.sender = self.start()
        self.cycle()
        self.assertEqual(self.bot.send_document.call_count, 2)
        self.assertIn("не подтверждена", self.edits()[-1]["text"])
        self.late()
        self.cycle()
        self.assertEqual(self.bot.send_document.call_count, 2)
        self.assertEqual(self.original().status, "unknown")
        self.assertEqual(self.control.send_html.call_count, 2)
        self.assertIsNotNone(self.state.lease_provider_job("codex", "worker"))

    def test_safe_suffix_rejection_and_restart_respect_telegram_delay(self):
        self.park()
        self.click()
        self.control.send_html.side_effect = TelegramError(
            "pause", failure_class="api_http", status_code=429, retry_after=34
        )
        self.cycle()
        self.assertEqual(self.control.send_html.call_count, 2)
        self.sender.close()
        self.sender = self.start()
        self.control.send_html.side_effect = None
        self.control.send_html.return_value = 903
        self.cycle()
        self.assertEqual(self.control.send_html.call_count, 2)
        self.now += timedelta(seconds=35)
        self.cycle()
        self.assertEqual(self.control.send_html.call_count, 3)
        self.assertEqual(self.bot.send_document.call_count, 2)
        self.assertIsNotNone(self.state.lease_provider_job("codex", "worker"))

    def test_lost_warning_edit_retries_only_same_message(self):
        self.park()
        self.click()
        self.bot.send_document.side_effect = TimeoutError()
        self.control.call.side_effect = TimeoutError()
        self.cycle(7)
        self.assertEqual(len(self.edits()), 1)
        self.control.call.side_effect = None
        self.sender.close()
        self.sender = self.start()
        self.now += timedelta(seconds=3)
        self.cycle()
        self.assertEqual(len(self.edits()), 2)
        self.assertEqual(self.edits()[0], self.edits()[1])
        self.assertEqual(self.bot.send_document.call_count, 2)
        self.assertEqual(self.control.send_html.call_count, 1)

    def test_no_warning_or_copy_for_verified_preconnect_failure(self):
        import os
        import socket
        from unittest.mock import patch

        from hermes_codex_router.telegram import TelegramBotApi

        client = TelegramBotApi("123456:example")
        self.bot.send_document.side_effect = client.send_document
        with (
            patch.dict(os.environ, {}, clear=True),
            patch(
                "socket.create_connection",
                side_effect=socket.gaierror(socket.EAI_AGAIN, "fictional"),
            ),
        ):
            self.sender._deliver_one("codex", now=self.now)
        self.assertEqual(self.original().status, "pending")
        self.sender.close()
        self.sender = self.start()
        self.bot.send_document.side_effect = None
        self.now += timedelta(seconds=15)
        self.cycle()
        self.assertEqual(self.original().status, "delivered")
        self.assertEqual(self.bot.send_document.call_count, 2)
        self.assertNotIn("Копия", self.bot.send_document.call_args.kwargs["caption"])
        self.assertEqual(self.control.send_html.call_count, 1)
        self.assertFalse(self.edits())

    def test_first_warning_has_action_even_if_all_edits_fail(self):
        self.bot.send_document.side_effect = TimeoutError()
        self.sender._deliver_one("codex", now=self.now)
        self.control.call.side_effect = TimeoutError()
        for _ in range(7):
            self.cycle()
            self.now += timedelta(minutes=3)
        self.assertEqual(self.control.send_html.call_count, 1)
        warning = self.control.send_html.call_args
        self.assertIn("дубл", warning.args[2])
        self.data = warning.kwargs["reply_markup"]["inline_keyboard"][1][0]["callback_data"]
        self.message = 901
        self.bot.send_document.side_effect = None
        self.control.call.side_effect = None
        self.click()
        self.cycle()
        self.assertEqual(self.bot.send_document.call_count, 2)
        self.assertIsNotNone(self.state.lease_provider_job("codex", "worker"))

    def test_newer_gap_owns_the_warning_after_late_receipt(self):
        self.park()
        old = self.data
        self.late()
        self.control.send_html.side_effect = TimeoutError()
        self.assertTrue(self.sender._deliver_one("codex", now=self.now))
        self.assertEqual(self.original().status, "unknown")
        self.sender._discover_recovery(self.now)
        self.cycle()
        latest = json.loads(self.edits()[-1]["reply_markup"])["inline_keyboard"]
        self.assertTrue(latest)
        self.data = latest[1][0]["callback_data"]
        self.assertNotEqual(old, self.data)
        self.hub.service.handle_update(_callback_update(self.message, old))
        self.cycle()
        self.assertEqual(self.control.send_html.call_count, 2)
        self.control.send_html.side_effect = None
        self.control.send_html.return_value = 911
        self.click()
        self.cycle()
        self.assertEqual(self.bot.send_document.call_count, 1)
        self.assertEqual(self.control.send_html.call_count, 3)
        self.assertIsNone(self.control.send_html.call_args.kwargs["reply_markup"])
        self.assertIsNotNone(self.state.lease_provider_job("codex", "worker"))

    def test_owner_copy_never_auto_repeats_even_after_rejection(self):
        self.park()
        self.click()
        self.bot.send_document.side_effect = TelegramError(
            "pause", failure_class="api_http", status_code=429, retry_after=5
        )
        self.cycle()
        self.now += timedelta(minutes=10)
        self.sender.close()
        self.sender = self.start()
        self.cycle()
        self.assertEqual(self.bot.send_document.call_count, 2)
        self.assertIn("Не удалось", self.edits()[-1]["text"])
        self.assertIsNotNone(self.state.lease_provider_job("codex", "worker"))

    def test_lost_warning_then_delivered_rollback_warning_can_restore_once(self):
        self.bot.send_document.side_effect = TimeoutError()
        self.sender._deliver_one("codex", now=self.now)
        self.control.send_html.side_effect = TimeoutError()
        self.cycle()
        self.assertEqual(self.control.send_html.call_count, 1)
        original = self.control.send_html.call_args.kwargs["reply_markup"]["inline_keyboard"][1][0][
            "callback_data"
        ]
        read = "SELECT * FROM telegram_topic_recoveries"
        provisional = self.db.execute(read).fetchone()
        self.assertIsNone(provisional["message_id"])
        self.assertEqual(
            self.state.task_notices.get_notice(provisional["notice_id"]).status, "unknown"
        )
        # The maintenance release can deliver a conventional warning for
        # this exact answer. Preserve the original ambiguous send as evidence.
        with self.state._immediate_transaction():
            notice, _ = self.state.task_notices.prepare_notice_in_transaction(
                event_key="delivery-wait:" + self.original().outbox_id,
                kind="delivery_wait",
                job_id=self.job.job_id,
                chat_id=CHAT_ID,
                thread_id=THREAD_ID,
                reply_to_message_id=41,
                telegram_html="Example",
                now=self.now,
            )
            self.db.execute(
                "UPDATE task_lifecycle_notices SET status='delivered',telegram_message_id=909 "
                "WHERE notice_id=?",
                (notice.notice_id,),
            )
        # No receipt substitution, token reuse, or transfer to another bot or owner.
        for token, message in ((provisional["token"], 909), ("fresh", 908)):
            with self.assertRaises(sqlite3.IntegrityError), self.db:
                self.db.execute(
                    "UPDATE telegram_topic_recoveries SET notice_id=?,message_id=?,token=?",
                    (notice.notice_id, message, token),
                )
        self.state.delivery.recovery.discover(701, self.config.owner_user_ids, self.now)
        self.state.delivery.recovery.discover(700, (123,), self.now)
        self.assertIsNone(self.db.execute(read).fetchone()["message_id"])
        self.control.send_html.side_effect = range(910, 920)
        self.bot.send_document.side_effect = None
        self.sender.close()
        self.sender = self.start()
        self.cycle()
        bound = self.db.execute(read).fetchone()
        self.assertEqual((bound["notice_id"], bound["message_id"]), (notice.notice_id, 909))
        self.assertNotEqual(bound["token"], provisional["token"])
        self.assertEqual(
            self.state.task_notices.get_notice(provisional["notice_id"]).status, "unknown"
        )
        self.assertEqual(self.edits()[-1]["message_id"], 909)
        self.message = 909
        self.data = original
        self.click()
        self.cycle()
        self.assertEqual(self.bot.send_document.call_count, 1)
        self.data = json.loads(self.edits()[-1]["reply_markup"])["inline_keyboard"][1][0][
            "callback_data"
        ]
        self.click(callback_id="current")
        self.click(callback_id="double")
        self.cycle()
        self.assertEqual(self.original().status, "unknown")
        self.assertEqual(self.bot.send_document.call_count, 2)
        self.assertEqual(self.db.execute(read).fetchone()["state"], "complete")
        self.state.set_topic_delivery_policy(self.topic.topic_id, enabled=True)
        self.assertEqual(
            self.state.delivery.prepare_delivery_wait_notices(
                self.state.task_notices,
                sender_agent_ids=("codex",),
                now=self.now,
                hub_owner_recovery_enabled=False,
            ),
            0,
        )
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute(
                "UPDATE telegram_topic_recoveries SET notice_id=?", (provisional["notice_id"],)
            )

    def test_late_receipt_during_warning_send_retires_inline_button_after_restart(self):
        self.bot.send_document.side_effect = TimeoutError()
        self.sender._deliver_one("codex", now=self.now)
        self.attempt = self.db.execute(
            "SELECT attempt_id FROM telegram_send_attempts WHERE part_index=2"
        ).fetchone()[0]

        def on_wire(*args, **kwargs):
            if kwargs.get("reply_to_message_id") is not None:
                self.data = kwargs["reply_markup"]["inline_keyboard"][1][0]["callback_data"]
                self.message = 901
                self.click()
                self.late()
                return 901
            return 902

        self.control.send_html.side_effect = on_wire
        self.cycle(1)
        self.sender.close()
        self.sender = self.start()
        self.cycle()
        self.assertEqual(self.original().status, "delivered")
        self.assertEqual(self.bot.send_document.call_count, 1)
        self.assertEqual(json.loads(self.edits()[-1]["reply_markup"])["inline_keyboard"], [])
        self.assertIsNone(
            self.db.execute("SELECT actor FROM telegram_topic_recoveries").fetchone()[0]
        )
