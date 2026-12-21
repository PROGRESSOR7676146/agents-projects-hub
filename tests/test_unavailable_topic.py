"""Real admission, sender, SQLite and private callbacks with synthetic Telegram replies."""

import io
import json
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from email.message import Message
from pathlib import Path
from typing import Any
from unittest.mock import Mock

from hermes_codex_router.artifact_recovery_inventory import inspect_artifact_recovery_inventory
from hermes_codex_router.artifacts import artifact_spool_root, spool_staged_artifacts
from hermes_codex_router.database_backup import backup_database
from hermes_codex_router.hub_config import HubTelegramBot
from hermes_codex_router.outbox_sender import TelegramOutboxSender
from hermes_codex_router.telegram import TelegramError, _api_result, _transport_error
from tests.hub_service_harness import OWNER_ID, THREAD_ID, HubHarness
from tests.test_telegram_delivery_hold_ux import _callback_update, _topic_update


def refused(description="Bad Request: message thread not found", method="sendMessage"):
    try:
        _api_result(method, {"ok": False, "error_code": 400, "description": description})
    except TelegramError as error:
        return error
    raise AssertionError("expected a rejection")


class UnavailableTopicTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.hub = HubHarness(Path(tmp.name))
        self.addCleanup(self.hub.close)
        self.hub.with_config(
            hub_bot=HubTelegramBot("example_hub_bot", Path(tmp.name) / "bot", telegram_user_id=700),
            owner_user_ids=(OWNER_ID + 1, OWNER_ID),
            queue_runtime="external",
            outbox_runtime="external",
            external_worker_agent_ids=("codex",),
            message_batch_quiet_ms=0,
        )
        self.svc = self.hub.service
        self.svc.ingress_identity = "hub"
        self.svc._publishes_controller_health = True
        self.state = self.svc.state
        self.bot = Mock()
        self.control = Mock()
        self.control.send_html.return_value = 912
        self.bot.send_html.side_effect = refused()
        self.sender = self.start()
        self.now = datetime.now(timezone.utc) + timedelta(seconds=5)

    def start(self):
        sender = TelegramOutboxSender(
            self.svc.config, telegram_bots={"codex": self.bot, "hub": self.control}
        )
        self.addCleanup(sender.close)
        return sender

    def commit(self, text="Saved <answer>", artifacts=()):
        self.assertTrue(self.svc.handle_update(_topic_update(41, "work")))
        job = self.state.lease_provider_job("codex", "worker", now=self.now)
        assert job is not None and job.lease_token is not None
        self.job = job
        self.state.mark_provider_job_executing(job.job_id, job.lease_token)
        self.state.commit_provider_result(
            self.job.job_id,
            job.lease_token,
            visible_response=text,
            telegram_html="answer",
            sender_agent_id="codex",
            artifacts=artifacts,
        )
        self.assertTrue(self.svc.handle_update(_topic_update(42, "later")))
        self.assertTrue(self.sender._deliver_one("codex", now=self.now))

    def card(self):
        self.assertTrue(self.sender._deliver_rescue_one(now=self.now))
        self.control.send_html.assert_called_once()
        call = self.control.send_html.call_args
        self.assertEqual(call.args[:2], (OWNER_ID, 1))
        self.assertIn("недоступна", call.args[2])
        self.assertNotIn("Saved", call.args[2])
        button = call.kwargs["reply_markup"]["inline_keyboard"][0][0]
        self.assertEqual(button["text"], "Получить результат")
        return button["callback_data"]

    def press(self, data, msg=912, owner=OWNER_ID, author=700, key="one"):
        update: Any = _callback_update(
            msg,
            data,
            callback_id=key,
            sender_id=owner,
            chat_id=owner,
            thread_id=1,
            message_sender_id=author,
        )
        update["callback_query"]["message"]["chat"]["type"] = "private"
        return self.svc.handle_update(update)

    def test_missing_topic_preserves_result_pauses_only_its_queue_and_offers_once(self):
        self.commit()
        health = self.state.reliability_snapshot(now=self.now + timedelta(hours=1))
        self.assertEqual(health["unavailable_topic_results"], 1)
        self.assertIsNone(health["oldest_delivery_age_seconds"])
        self.sender.close()
        self.sender = self.start()
        token = self.card()
        self.assertFalse(self.sender._deliver_rescue_one(now=self.now))
        self.assertFalse(self.sender._deliver_one("codex", now=self.now + timedelta(days=1)))
        self.assertTrue(self.svc.handle_update(_topic_update(43, "other", thread_id=THREAD_ID + 1)))
        other = self.state.lease_provider_job("codex", "another")
        assert other is not None
        self.assertNotEqual(other.topic_id, self.job.topic_id)
        self.svc.telegram = Mock()
        self.assertTrue(self.press(token))
        self.press(token)
        self.svc.telegram.send_html.assert_called_once()
        self.assertIn("Saved &lt;answer&gt;", self.svc.telegram.send_html.call_args.args[2])
        self.assertEqual(self.state.get_provider_job(self.job.job_id).status, "result_ready")
        self.assertEqual(self.state.get_telegram_outbox_for_job(self.job.job_id).status, "failed")
        self.assertEqual(self.bot.send_html.call_count, 1)

    def test_forged_or_stale_press_fails_closed(self):
        self.commit()
        token = self.card()
        self.svc.telegram = Mock()
        self.press(token, msg=911, key="wrong")
        self.press(token, owner=OWNER_ID + 1, key="other")
        self.press(token, author=701, key="bot")
        self.press(token + "x", key="bad")
        self.svc.ingress_identity = "codex"
        self.press(token, key="ingress")
        self.svc.ingress_identity = "hub"
        self.svc.handle_update(_callback_update(912, token, callback_id="group"))
        self.svc.telegram.send_html.assert_not_called()
        self.svc.telegram.send_document.assert_not_called()

    def test_ambiguous_notice_is_never_repeated_or_actionable(self):
        self.commit()
        self.control.send_html.side_effect = TelegramError(
            "timeout", failure_class="network_timeout"
        )
        self.assertTrue(self.sender._deliver_rescue_one(now=self.now))
        self.assertFalse(self.start()._deliver_rescue_one(now=self.now + timedelta(days=1)))
        self.control.send_html.assert_called_once()
        self.svc.telegram = Mock()
        self.press(
            self.control.send_html.call_args.kwargs["reply_markup"]["inline_keyboard"][0][0][
                "callback_data"
            ]
        )
        self.svc.telegram.send_html.assert_not_called()

    def test_unrelated_rejection_keeps_normal_retry(self):
        self.bot.send_html.side_effect = refused("Bad Request: chat not found")
        self.commit()
        self.assertFalse(self.sender._deliver_rescue_one(now=self.now))
        self.bot.send_html.side_effect = None
        self.bot.send_html.return_value = 809
        self.assertTrue(self.sender._deliver_one("codex", now=self.now + timedelta(minutes=2)))
        self.assertEqual(self.state.get_provider_job(self.job.job_id).status, "completed")

    def test_closed_and_deleted_native_http_only_trust_exact_send_rejections(self):
        for value in ["TOPIC_CLOSED", "TOPIC_DELETED", "message thread not found"]:
            doc = json.dumps(
                {"ok": False, "error_code": 400, "description": "Bad Request: " + value}
            ).encode()
            for status in (400, 500):
                err = urllib.error.HTTPError(
                    "https://example.com", status, "", Message(), io.BytesIO(doc)
                )
                self.assertEqual(
                    _transport_error("sendDocument", err).topic_unavailable, status == 400
                )
        self.assertFalse(refused(method="sendChatAction").topic_unavailable)
        self.assertFalse(refused("Bad Request: TOPIC_CLOSED extra").topic_unavailable)

    def reopen(self, msg=70, owner=OWNER_ID, thread=THREAD_ID):
        update = _topic_update(msg, "", sender_id=owner, thread_id=thread)
        m: Any = update["message"]
        del m["text"]
        m["chat"]["is_forum"] = True
        m["forum_topic_reopened"] = {}
        return self.svc.handle_update(update)

    def test_only_fresh_owner_reopen_resumes_and_copy_never_advances_fifo(self):
        self.bot.send_html.side_effect = refused("Bad Request: TOPIC_CLOSED")
        self.commit()
        self.press(self.card())
        self.assertIsNone(self.state.lease_provider_job("codex", "worker"))
        self.assertFalse(self.reopen(owner=999999))
        self.assertFalse(self.reopen(msg=69, thread=THREAD_ID + 1))
        self.assertFalse(self.sender._deliver_one("codex", now=self.now))
        self.assertTrue(self.reopen())
        self.assertTrue(self.sender._deliver_one("codex", now=self.now))
        self.assertFalse(self.reopen())
        self.assertFalse(self.sender._deliver_one("codex", now=self.now))
        self.assertFalse(self.sender._deliver_rescue_one(now=self.now))
        self.assertTrue(self.reopen(msg=71))
        self.bot.send_html.side_effect = None
        self.bot.send_html.return_value = 923
        self.assertTrue(self.sender._deliver_one("codex", now=self.now))
        tail = self.state.lease_provider_job("codex", "worker")
        assert tail is not None
        self.assertEqual(tail.message_id, 42)

    def test_no_implicit_recipient_for_legacy_or_nonowner_job(self):
        self.svc._publishes_controller_health = False
        self.commit()
        self.assertFalse(self.sender._deliver_rescue_one(now=self.now))
        self.assertIsNone(self.state.lease_provider_job("codex", "worker"))
        self.control.send_html.assert_not_called()

    def test_lost_or_changed_snapshot_is_not_released(self):
        self.commit()
        data = self.card()
        self.svc.telegram = Mock()
        with self.state._connection as db:
            db.execute("UPDATE provider_job_results SET visible_response='mutated'")
        self.press(data)
        self.svc.telegram.send_html.assert_not_called()

    def test_long_answer_private_document_and_duplicate_update(self):
        self.commit("Я" * 4200)
        data = self.card()
        self.svc.telegram = Mock()
        checked = []

        def read(owner, thread, path, **kwargs):
            self.assertEqual((owner, thread), (OWNER_ID, 1))
            self.assertEqual(path.read_text(), "Я" * 4200)
            checked.append(path)
            raise TelegramError("timeout", failure_class="network_timeout")

        self.svc.telegram.send_document.side_effect = read
        self.press(data)
        self.press(data)
        self.assertEqual(len(checked), 1)
        self.assertFalse(checked[0].exists())

    def test_no_cross_owner_burst(self):
        self.hub.with_config(message_batch_quiet_ms=2000, message_batch_max_ms=6000)
        for i, actor in enumerate([OWNER_ID, OWNER_ID, OWNER_ID + 1]):
            self.assertTrue(self.svc.handle_update(_topic_update(i + 11, "work", sender_id=actor)))
        self.assertEqual(
            [
                r[0]
                for r in self.state._connection.execute(
                    "SELECT owner FROM telegram_request_owners ORDER BY owner"
                )
            ],
            [OWNER_ID, OWNER_ID + 1],
        )

    def test_sender_cycle_dispatches_card_and_expired_card_is_inert(self):
        self.commit()
        for _ in range(8):
            self.sender.run_cycle(now=self.now)
            if any(c.args[0] == OWNER_ID for c in self.control.send_html.call_args_list):
                break
        (call,) = [c for c in self.control.send_html.call_args_list if c.args[0] == OWNER_ID]
        with self.state._connection as db:
            db.execute("UPDATE telegram_private_rescues SET expires='2000-01-01T00:00:00+00:00'")
        self.svc.telegram = Mock()
        self.press(call.kwargs["reply_markup"]["inline_keyboard"][0][0]["callback_data"])
        self.svc.telegram.send_html.assert_not_called()

    def test_timeout_stays_unknown_without_a_private_offer(self):
        self.bot.send_html.side_effect = TimeoutError()
        self.commit()
        self.assertEqual(self.state.get_telegram_outbox_for_job(self.job.job_id).status, "unknown")
        self.assertFalse(self.sender._deliver_rescue_one(now=self.now))
        self.assertFalse(self.reopen())

    def test_owner_removal_or_unregistered_project_prevents_copy(self):
        self.commit()
        data = self.card()
        self.svc.telegram = Mock()
        self.hub.with_config(owner_user_ids=(OWNER_ID + 1,))
        self.press(data)
        self.hub.with_config(owner_user_ids=(OWNER_ID,), projects=())
        self.press(data, key="removed")
        self.svc.telegram.send_html.assert_not_called()

    def test_reopen_preserves_prefix_and_resumes_spooled_document(self):
        self.svc.handle_update(_topic_update(213, "prepare a test document"))
        j = self.state.lease_provider_job("codex", "worker", now=self.now)
        assert j is not None and j.lease_token is not None
        self.state.mark_provider_job_executing(j.job_id, j.lease_token)
        folder = self.hub.root / ".hub" / "staging" / j.job_id
        folder.mkdir(parents=True)
        (folder / "report.md").write_text("retained document")
        attachments = spool_staged_artifacts(
            self.hub.root, j.job_id, artifact_spool_root(self.svc.config.state_path)
        )
        assert j is not None and j.lease_token is not None
        assert len(attachments) == 1
        self.state.commit_provider_result(
            j.job_id,
            j.lease_token,
            visible_response="document ready",
            telegram_html="document ready",
            sender_agent_id="codex",
            artifacts=attachments,
        )
        self.bot.send_html.side_effect = None
        self.bot.send_html.return_value = 99
        self.bot.send_document.side_effect = refused(method="sendDocument")
        assert self.sender._deliver_one("codex", now=self.now)
        assert self.sender._deliver_one("codex", now=self.now)
        token = self.card()
        self.svc.telegram = Mock()
        self.press(token)
        assert "не включены" in self.svc.telegram.send_html.call_args.args[2]
        row = self.state.get_telegram_outbox_for_job(j.job_id)
        parts = self.state.get_telegram_outbox_parts(row.outbox_id)
        assert (
            len(parts) == 2
            and parts[0].telegram_message_id == 99
            and parts[1].telegram_message_id is None
        )
        assert parts[1].file_path is not None
        assert Path(parts[1].file_path).read_text() == "retained document"
        snapshot = backup_database(self.svc.config.state_path, self.hub.root.parent / "parked.db")
        inventory = inspect_artifact_recovery_inventory(
            snapshot, artifact_spool_root(self.svc.config.state_path)
        )
        self.assertEqual(inventory.entries[0].availability, "present_required")
        assert self.reopen()
        self.bot.send_document.side_effect = None
        self.bot.send_document.return_value = 110
        assert self.sender._deliver_one("codex", now=self.now)
        assert self.state.get_provider_job(j.job_id).status == "completed"
        assert self.bot.send_html.call_count == 1 and self.bot.send_document.call_count == 2

    def test_busy_followups_stay_with_the_same_private_recipient(self):
        self.assertTrue(self.svc.handle_update(_topic_update(10, "first")))
        parent = self.state.lease_provider_job("codex", "worker", now=self.now)
        assert parent and parent.lease_token
        self.state.mark_provider_job_executing(parent.job_id, parent.lease_token)
        self.hub.with_config(message_batch_quiet_ms=1200, message_batch_max_ms=5000)
        self.assertTrue(self.svc.handle_update(_topic_update(11, "question")))
        expired = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        with self.state._connection as db:
            db.execute(
                "UPDATE provider_jobs SET created_at=?,next_attempt_at=? WHERE message_id=11",
                (expired, expired),
            )
        for i, actor in [(12, OWNER_ID), (13, OWNER_ID + 1)]:
            self.assertTrue(self.svc.handle_update(_topic_update(i, "detail", sender_id=actor)))
        rows = self.state._connection.execute(
            """SELECT j.message_id,r.owner,COUNT(*) FROM provider_job_inputs i
               JOIN provider_jobs j ON j.job_id=i.job_id
               JOIN telegram_request_owners r ON r.job_id=i.job_id
               GROUP BY j.job_id ORDER BY j.message_id"""
        )
        self.assertEqual(
            [tuple(r) for r in rows], [(10, OWNER_ID, 1), (11, OWNER_ID, 2), (13, OWNER_ID + 1, 1)]
        )

    def test_permanent_loss_requires_separate_tail_resolution_and_exact_local_consent(self):
        from contextlib import closing

        from hermes_codex_router.state import HubState, StateError

        self.commit()
        self.card()
        outbox = self.state.get_telegram_outbox_for_job(self.job.job_id)

        def preview():
            with closing(HubState.open_read_only(self.svc.config.state_path)) as reader:
                return reader.preview_delivery_control("final_outbox", outbox.outbox_id)

        def apply(snapshot):
            return self.state.reconcile_delivery_control(
                "final_outbox",
                outbox.outbox_id,
                expected_snapshot=snapshot,
                accept_unconfirmed_delivery=True,
            )

        self.assertEqual(
            self.state.effective_nonterminal_provider_job_counts(("codex",)), {"codex": 2}
        )
        blocked = preview()
        self.assertFalse(blocked.apply_available)
        with self.assertRaises(StateError):
            apply(blocked.snapshot)
        tail = self.state.provider_jobs_for_topic(self.job.topic_id)[-1]
        self.assertEqual(tail.status, "queued")
        self.state.cancel_provider_job(tail.job_id)
        with self.assertRaises(StateError):
            apply(blocked.snapshot)
        ready = preview()
        self.assertTrue(ready.apply_available)
        self.assertEqual(ready.delivery_status, "failed")
        disposition = apply(ready.snapshot)
        self.assertEqual(apply(ready.snapshot), disposition)
        self.assertEqual(preview().control_effect, "delivery_wait_reconciled")
        self.assertEqual(self.state.effective_nonterminal_provider_job_counts(("codex",)), {})
        self.assertEqual(self.state.reliability_snapshot()["unavailable_topic_results"], 0)
        self.assertFalse(self.reopen())
        self.assertFalse(self.sender._deliver_one("codex", now=self.now))
        kept = self.state.get_telegram_outbox_for_job(self.job.job_id)
        self.assertEqual(kept.attempt_count, 1)
        self.assertEqual(kept.status, "failed")
        self.assertIsNone(kept.telegram_message_id)
        self.assertEqual(self.state.get_provider_job(tail.job_id).status, "cancelled")
        self.assertEqual(self.state.get_provider_job(self.job.job_id).status, "result_ready")

    def test_reopen_invalidates_local_preview(self):
        from hermes_codex_router.state import StateError

        self.commit()
        self.state.cancel_provider_job(
            self.state.provider_jobs_for_topic(self.job.topic_id)[-1].job_id
        )
        target = self.state.get_telegram_outbox_for_job(self.job.job_id).outbox_id
        pending = self.state.preview_delivery_control("final_outbox", target)
        self.assertTrue(self.reopen())
        with self.assertRaises(StateError):
            self.state.reconcile_delivery_control(
                "final_outbox",
                target,
                expected_snapshot=pending.snapshot,
                accept_unconfirmed_delivery=True,
            )
